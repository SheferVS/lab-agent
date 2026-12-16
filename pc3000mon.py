"""Монитор PC-3000 и опись оборудования станции (агент 1.5). ТОЛЬКО ЧТЕНИЕ.

PC-3000 не даёт ни сети, ни каналов — всё, что видно оператору в «мониторе», каждый её процесс пишет
в заголовок своего окна:
  PCKernelPortable3: «Port0 # 7.10.3(7.10.3.15377) # PC-3000 Portable PRO (x64) /USB 3.0/ - Kyrgyzstan -
                      [Data Extractor : Задача - "X:\\12345"]»
  PCKernelExpress:   «PC-3000 EXPRESS (x64) - … - [Утилита подключения/отключения PC-3000 диска … * SATA1]»
Заголовки читаются без прав администратора (EnumWindows/GetWindowTextW), «отвечает» — IsHungAppWindow.
Окнам PC-3000 ничего не посылаем: никаких сообщений, нажатий, автоматизации — процессы работают с
клиентскими дисками.

Служба не видит окон пользователя. Агент работает «вне входа» — в служебной сессии Windows (0), а
`EnumWindows` перечисляет только окна своего рабочего стола: на LAB-VLAD и LAB-2 04.12.2026 `GET /pc3000`
отдавал `kernels: []` при открытом Data Extractor (`/health`: who.session = 0, у помощника рук session = 1).
Поэтому окна снимает помощник Recovery Lab в сессии пользователя — общий снимок «что открыто»
(`modules/pc3000/opened.py` → `monitor.window_rows`) — и кладёт его файлом `<opened_dir>\\opened_now.json`
(тот же файл отдаёт `/opened`); здесь он читается, когда свои окна пусты (агент 1.15, задача 5044).
Снимок старше HELPER_MAX_AGE секунд не берётся: устаревший ответ хуже честного «не вижу» — по нему
листинг решил бы, что задача закрыта. Это только чтение файла: окнам по-прежнему ничего не посылается.

Опись: устройства PnP производителя ACE (VEN/VID ACE1, Manufacturer «ACE…») — платы PCI-E, Portable,
виртуальный SCSI-адаптер; установки PC-3000 из реестра — в datapool.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as W
import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime, timezone

_u32 = ctypes.WinDLL("user32", use_last_error=True)
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_EnumProc = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
_u32.EnumWindows.argtypes = [_EnumProc, W.LPARAM]
_u32.GetWindowTextLengthW.argtypes = [W.HWND]
_u32.GetWindowTextW.argtypes = [W.HWND, W.LPWSTR, ctypes.c_int]
_u32.GetWindowThreadProcessId.argtypes = [W.HWND, ctypes.POINTER(W.DWORD)]
_u32.IsWindowVisible.argtypes = [W.HWND]
_u32.IsHungAppWindow.argtypes = [W.HWND]
_k32.OpenProcess.restype = W.HANDLE
_k32.QueryFullProcessImageNameW.argtypes = [W.HANDLE, W.DWORD, W.LPWSTR, ctypes.POINTER(W.DWORD)]

TITLE_RE = re.compile(r"PC-3000", re.I)
TASK_RE = re.compile(r'Задача\s*-\s*"([^"]+)"')
PORT_HEAD_RE = re.compile(r"^(\S+)\s+#")                 # «Port0 # 7.10.3…»
PORT_TAIL_RE = re.compile(r"\*\s*([^\]\s]+)\s*\]\s*$")    # «… * SATA1]»
VER_RE = re.compile(r"#\s*([\d.]+\([\d.]+\))\s*#")
PRODUCT_RE = re.compile(r"(PC-3000[^-\[#]*?)\s*-\s")
UTIL_RE = re.compile(r"\[([^\]]+)\]\s*$")
HW_TTL = 600
HELPER_FILE = "opened_now.json"   # снимок «что открыто» (4873): окна комплекса — его ключ "pc3000", порты — "порты"
HELPER_MAX_AGE = 150         # помощник снимает раз в минуту; 150 с — запас на паузу и разъехавшиеся часы
helper_dir = None            # агент подставляет opened_dir(); пусто — папка по умолчанию, как у помощника
PROC_TTL = 10


def _proc_name(pid: int) -> str | None:
    h = _k32.OpenProcess(0x1000, False, pid)              # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        buf = ctypes.create_unicode_buffer(1024)
        n = W.DWORD(len(buf))
        if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return os.path.basename(buf.value)
        return None
    finally:
        _k32.CloseHandle(h)


def parse_title(title: str) -> dict:
    """Заголовок окна PC-3000 → порт, версия, комплекс, утилита, папка задачи."""
    util_full = (UTIL_RE.search(title) or [None, ""])[1]
    utility = util_full.partition(":")[0]
    task = TASK_RE.search(title)
    port = PORT_HEAD_RE.match(title) or PORT_TAIL_RE.search(title)
    prod = PRODUCT_RE.search(title)
    ver = VER_RE.search(title)
    return {"port": port.group(1) if port else None,
            "version": ver.group(1) if ver else None,
            "product": prod.group(1).strip() if prod else None,
            "utility": (utility.split("*")[0].strip() or None) if util_full else None,
            "task": task.group(1) if task else None}


def _helper_path() -> str:
    folder = helper_dir() if callable(helper_dir) else helper_dir
    if not folder:
        folder = os.path.join(os.environ.get("ProgramData") or r"C:\ProgramData", "rlab", "pc3000", "opened")
    return os.path.join(str(folder), HELPER_FILE)


def helper_snapshot() -> dict | None:
    """Снимок «что открыто» от помощника из сессии пользователя: {data, age_sec, fresh} или None, если файла нет/он не читается."""
    path = _helper_path()
    try:
        age = max(0, int(time.time() - os.path.getmtime(path)))
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return {"data": data, "age_sec": age, "fresh": age <= HELPER_MAX_AGE}


def _agent_session() -> int | None:
    """Номер сессии Windows, в которой работает агент (0 — служебная, окон пользователя не видит)."""
    try:
        sid = W.DWORD()
        if _k32.ProcessIdToSessionId(_k32.GetCurrentProcessId(), ctypes.byref(sid)):
            return int(sid.value)
    except Exception:                                      # noqa: BLE001 — не Windows: сессии нет
        pass
    return None


def _kernel_from_helper(row: dict) -> dict:
    """Окно из снимка помощника → тот же вид, что у собственных окон агента (его читают листинги)."""
    kind = row.get("вид") or ""
    return dict(pid=row.get("pid"), process=None, title=row.get("заголовок") or "",
                port=row.get("порт") or None, version=None, product=row.get("комплекс") or None,
                utility="Data Extractor" if kind == "de" else (kind or None),
                task=row.get("задача") or None, responding=bool(row.get("отвечает")), source="helper")


def _port_from_helper(row: dict) -> dict:
    """Порт из снимка помощника → ответ агента (ключи английские, как у остальных ручек)."""
    ren = {"комплекс": "complex", "порт": "port", "виды": "kinds", "отвечает": "responding",
           "задача": "task", "заказ": "order", "запись-пишет": "writing", "последняя-запись": "last_write",
           "секунд-назад": "write_age_sec", "где": "write_file", "паспорт": "passport"}
    out = {en: row[ru] for ru, en in ren.items() if ru in row}
    out["pids"] = row.get("pid") or []
    return out


_proc_cache: dict = {"at": 0.0, "data": []}
PORT_ARG_RE = re.compile(r"[-/]A:\s*(\d+)", re.I)


def kernel_processes(force: bool = False) -> list[dict]:
    """Процессы ядер PC-3000 (`PCKernel*.exe`) и порт из их ключа `-A:N` — без окон, из любой сессии.

    Агент под SYSTEM видит процессы всей машины, окна — только своего рабочего стола. Поэтому, когда снимка
    помощника нет, «какие ядра на каких портах» всё равно можно сказать; какая задача открыта — нельзя.
    Кэш PROC_TTL секунд: PowerShell — это десятки миллисекунд, а /pc3000 дёргают чаще.
    """
    if not force and time.time() - _proc_cache["at"] < PROC_TTL:
        return _proc_cache["data"]
    ps = ("Get-CimInstance Win32_Process -Filter \"Name like 'PCKernel%'\" | "
          "Select-Object ProcessId,Name,CommandLine,CreationDate | ConvertTo-Json -Compress")
    rows: list[dict] = []
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, timeout=30, creationflags=0x08000000)
        raw = r.stdout.decode("utf-8", "replace").strip()
        data = json.loads(raw) if raw else []
        for d in (data if isinstance(data, list) else [data]):
            m = PORT_ARG_RE.search(d.get("CommandLine") or "")
            rows.append({"pid": d.get("ProcessId"), "process": d.get("Name"),
                         "port_arg": int(m.group(1)) if m else None, "started": str(d.get("CreationDate") or "")})
    except Exception:                                      # noqa: BLE001 — нет PowerShell/прав: просто без процессов
        rows = []
    _proc_cache.update(at=time.time(), data=rows)
    return rows


def own_kernels() -> list[dict]:
    """Окна PC-3000 своего рабочего стола агента: [{pid, process, title, port, version, product, utility, task, responding}]."""
    found: list[dict] = []

    def cb(hwnd, _):
        if not _u32.IsWindowVisible(hwnd):
            return True
        n = _u32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        _u32.GetWindowTextW(hwnd, buf, n + 1)
        title = buf.value
        if not TITLE_RE.search(title):
            return True
        pid = W.DWORD()
        _u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        found.append(dict(pid=int(pid.value), process=_proc_name(pid.value), title=title,
                          responding=not bool(_u32.IsHungAppWindow(hwnd)), **parse_title(title)))
        return True

    _u32.EnumWindows(_EnumProc(cb), 0)
    # одно окно на процесс (главное — с задачей/утилитой), порядок — по порту
    best: dict[int, dict] = {}
    for k in found:
        cur = best.get(k["pid"])
        if cur is None or (k["task"] and not cur["task"]) or (k["utility"] and not cur["utility"]):
            best[k["pid"]] = k
        elif not k["responding"]:
            cur["responding"] = False
    return sorted(best.values(), key=lambda k: (k["port"] or "~", k["pid"]))


def kernels() -> list[dict]:
    """Окна PC-3000: свои, а когда агент их не видит (служебная сессия) — окна из свежего снимка помощника."""
    own = own_kernels()
    if own:
        return own
    helper = helper_snapshot()
    if helper and helper["fresh"]:
        return [_kernel_from_helper(r) for r in helper["data"].get("pc3000") or []]
    return []


def active_tasks() -> set[str]:
    """Папки задач, открытых сейчас в PC-3000 (нормализованные): по ним ничего не строим."""
    return {os.path.normcase(os.path.normpath(k["task"])) for k in kernels() if k.get("task")}


def is_active(path: str) -> str | None:
    """Путь лежит внутри задачи, открытой в PC-3000 → эта задача, иначе None."""
    p = os.path.normcase(os.path.normpath(path or ""))
    for t in active_tasks():
        if p == t or p.startswith(t.rstrip("\\") + "\\"):
            return t
    return None


_hw_lock = threading.Lock()
_hw_cache: dict = {"at": 0.0, "data": None}


def hardware(force: bool = False) -> dict:
    """Опись: устройства ACE (PnP) — платы, адаптеры; кэш 10 минут (PowerShell Get-PnpDevice)."""
    with _hw_lock:
        if not force and _hw_cache["data"] is not None and time.time() - _hw_cache["at"] < HW_TTL:
            return _hw_cache["data"]
    ps = ("Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object { "
          "$_.InstanceId -match 'VEN_ACE1|VID_ACE1' -or $_.Manufacturer -match '^ACE' } | "
          "Select-Object Status,Class,FriendlyName,Manufacturer,InstanceId | ConvertTo-Json -Compress")
    devices, err = [], None
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, timeout=60, creationflags=0x08000000)
        raw = r.stdout.decode("utf-8", "replace").strip()
        if raw:
            d = json.loads(raw)
            devices = d if isinstance(d, list) else [d]
    except Exception as e:                                 # опись — не повод ронять агента
        err = str(e)[:200]
    out = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
           "devices": [{"status": d.get("Status"), "class": d.get("Class"), "name": d.get("FriendlyName"),
                        "manufacturer": d.get("Manufacturer"),
                        "bus": (d.get("InstanceId") or "").split("\\")[0]} for d in devices],
           "error": err}
    with _hw_lock:
        _hw_cache.update(at=time.time(), data=out)
    return out


def snapshot() -> dict:
    """Ответ `GET /pc3000`: ядра, открытые задачи, зависшие — и порт → задача → заказ от помощника.

    `source` — откуда окна: agent (видит сам), helper (снимок помощника), none (никто не видит).
    `blind` — агент в служебной сессии, а помощник молчит или его снимок устарел: пустой `kernels`
    в этом случае значит «не вижу», а не «ничего не открыто» (так было до 1.15, задача 5044).
    `procs` — при `source = none` процессы ядер и порт из `-A:N`: какие ядра запущены, но не какая задача.
    """
    own = own_kernels()
    helper = helper_snapshot()
    use_helper = not own and helper is not None and helper["fresh"]
    ks = own or ([_kernel_from_helper(r) for r in helper["data"].get("pc3000") or []] if use_helper else [])
    session = _agent_session()
    procs = [] if (own or use_helper) else kernel_processes()
    return {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "kernels": ks,
            "active_tasks": sorted({k["task"] for k in ks if k.get("task")}),
            "hung": [k["pid"] for k in ks if not k["responding"]],
            "source": "agent" if own else ("helper" if use_helper else "none"),
            "blind": bool(not own and session == 0 and not use_helper),
            "agent_session": session,
            "helper": {"seen": helper is not None,
                       "fresh": bool(helper and helper["fresh"]),
                       "age_sec": helper["age_sec"] if helper else None,
                       "at": helper["data"].get("время") if helper else None},
            "ports": [_port_from_helper(r) for r in helper["data"].get("порты") or []] if use_helper else [],
            "procs": procs}


if __name__ == "__main__":
    print(json.dumps({"pc3000": snapshot(), "hardware": hardware()}, ensure_ascii=False, indent=1))
