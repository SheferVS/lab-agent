"""Версии Recovery Lab на станции: приём архива от сервера, проверка, переключение, откат.

Задача 4688. Решение Виктора 02.12.2026 ~01:15–01:25: «репозиторий отдельно… станции и отдельно
Recovery Lab»; «обновляет только сервер, сама себя не трогает, держит прошлую версию Recovery Lab
для отката». Отсюда разделение: этот модуль — то, что обновляет (код станции), а Recovery Lab —
то, что обновляется. Себя станция не обновляет: её код применяет отдельный процесс
(`station_update.py`), агент только складывает присланное в `incoming`.

Почему версию везёт сервер, а не станция сама: `SheferVS/recovery-lab` закрытый, ключей GitHub на
станции нет и быть не должно. Сервер делает `git archive <ref>` и кладёт архив ручкой агента
(`POST /rlab/release`), дальше всё решается здесь.

Папки (корень — `rlab_root` в agent.ini):

    <root>/releases/<ref>/     распакованная версия Recovery Lab (ref = sha или метка выкатки)
    <root>/releases/<ref>/release.json   паспорт: откуда, когда, отчёт проверки
    <root>/incoming/           архивы кода САМОЙ станции (их применяет station_update.py)
    <root>/current.json        какая версия текущая и какая была прошлой
    <root>/deploy.jsonl        журнал: приём, проверка, переключение, откат, уборка

Проверка перед переключением (ТЗ 4688 п.1): нужные файлы на месте, все .py компилируются,
построитель листинга запускается (`listing.py --help` — это поднимает core.image и core.source,
то есть ровно те импорты, на которых версия и ломается). Непроверенная версия текущей не
становится.

Только стандартная библиотека: на станции нет pip и виртуальных окружений.
"""
from __future__ import annotations

import compileall
import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("lab_agent")

#: Метка версии: sha коммита, тег или `<номер задачи>-<дата>`. Всё, что не подходит, — отказ:
#: из метки получается имя папки, и `..` в ней означала бы запись куда угодно.
REF_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z._-]{0,63}$")

MAX_ARCHIVE = 64 * 1024 * 1024          # архив Recovery Lab — около 0,6 МБ; запас на вырост
MAX_UNPACKED = 512 * 1024 * 1024        # защита от архива-бомбы
MAX_ENTRIES = 50_000

#: Без этих файлов архив — не Recovery Lab, и раскладывать его незачем.
REQUIRED = ("rlab.py", "diag.py", "rlab_config.py",
            "modules/listing/listing.py", "station/runner.py", "modules/btc/core/image.py")

#: Построитель листинга внутри версии — его запускает агент (`listings.py`) и проверка версии.
LISTING_TOOL = "modules/listing/listing.py"

SMOKE_TIMEOUT = 120                     # сек на `listing.py --help`
PRUNE_MIN_AGE = 3600                    # моложе часа не удаляем: по версии может идти листинг
JOURNAL_TAIL = 50


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def console_python() -> str:
    """Консольный python станции: агент живёт под pythonw, а дочерний процесс должен уметь в stdout.
    Тот же приём, что в `listings._console_python` — файлы станции обновляются порознь (белый список
    обновлятора), поэтому зависимости между ними не делаем."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        return str(exe.parent / "python.exe")
    return str(exe)


#: Консольный процесс без окна (Windows). Где флага нет — 0, и Popen его примет.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def has_console() -> bool:
    """Есть ли у этого процесса своя консоль. Под pythonw (задача планировщика «Recovery Lab watch», агент)
    её нет, и консольный python.exe, которого зовёт `console_python`, открывал на рабочем столе станции
    своё окно на всё время работы. Так было раз в 2 мин на LAB-VLAD 18.12.2026 19:20–19:25: сессия станции
    поймала окно python.exe с родителем pythonw `rlab.py --runner --watch` (задача 7642)."""
    if os.name != "nt":
        return True
    try:
        import ctypes
        return bool(ctypes.windll.kernel32.GetConsoleWindow())
    except Exception:       # без ctypes судим по имени интерпретатора
        return Path(sys.executable).name.lower() != "pythonw.exe"


def child_flags() -> int:
    """creationflags для дочернего процесса, вывод которого идёт в нашу консоль: из консоли
    (`station_runner.bat` руками) — 0, и вывод исполнителя виден там же; без консоли — NO_WINDOW,
    и окна на рабочем столе нет."""
    return 0 if has_console() else NO_WINDOW


#: Запуск модуля версии Recovery Lab — то же, что `python -m <модуль>`, но папка версии кладётся в
#: sys.path явно. Встраиваемый Python станции (python312._pth) при `-m` текущую папку в sys.path не
#: кладёт и PYTHONPATH не читает, поэтому `python -m station.runner` с cwd = папка версии падал
#: «No module named 'station'» (LAB-VLAD 03.12.2026, заявки ворот 12 и 13, задача 4872) — и исполнитель
#: из выкаченной версии не поднимался вовсе. Тот же случай, что у agent.py 18.11: там его лечит
#: строка sys.path.insert в самом файле.
RUN_MODULE = ("import runpy, sys; sys.path.insert(0, sys.argv[1]); m = sys.argv[2]; "
              "sys.argv = [m] + sys.argv[3:]; runpy.run_module(m, run_name='__main__', alter_sys=True)")


def module_cmd(release: Path, module: str, *args: str, python: str | None = None) -> list[str]:
    """Командная строка «модуль из папки версии»: `python -c RUN_MODULE <папка> <модуль> <аргументы>`.
    Работает одинаково на обычном и на встраиваемом Python и не зависит от текущей папки."""
    return [python or console_python(), "-c", RUN_MODULE, str(release), module, *args]


def safe_members(z: zipfile.ZipFile) -> tuple[list[tuple[zipfile.ZipInfo, str]], str | None]:
    """Файлы архива как (запись, путь внутри версии). Отказ — всё, что умеет писать мимо папки:
    `..`, абсолютный путь, буква диска, ссылка. `git archive --prefix=` и архивы GitHub кладут всё
    в одну верхнюю папку — её снимаем."""
    infos = [i for i in z.infolist() if not i.is_dir()]
    if not infos:
        return [], "архив пуст"
    if len(infos) > MAX_ENTRIES:
        return [], f"в архиве {len(infos)} файлов — больше {MAX_ENTRIES}"
    total = sum(i.file_size for i in infos)
    if total > MAX_UNPACKED:
        return [], f"распакованный размер {total} Б — больше {MAX_UNPACKED}"
    tops = {i.filename.split("/", 1)[0] for i in infos}
    strip = len(tops) == 1 and all("/" in i.filename for i in infos)
    out = []
    for i in infos:
        name = i.filename.split("/", 1)[1] if strip else i.filename
        if (i.external_attr >> 16) & 0o120000 == 0o120000:
            return [], f"в архиве ссылка: {i.filename}"
        parts = name.replace("\\", "/").split("/")
        if not name or any(p in ("", ".", "..") for p in parts) or ":" in name or name.startswith("/"):
            return [], f"недопустимое имя в архиве: {i.filename}"
        out.append((i, name))
    return out, None


class Releases:
    """Версии Recovery Lab на станции. Потокобезопасно: ручки агента приходят из разных потоков."""

    def __init__(self, root, keep: int = 3, python: str | None = None, busy_fn=None):
        self.root = Path(root)
        self.keep = max(2, int(keep))              # меньше двух нельзя: прошлая нужна для отката
        self.python = python or console_python()
        self.busy_fn = busy_fn                     # () -> list[str] чем станция занята (идёт листинг)
        self.releases_dir = self.root / "releases"
        self.incoming_dir = self.root / "incoming"
        self.pointer = self.root / "current.json"
        self.journal = self.root / "deploy.jsonl"
        self.lock = threading.Lock()
        for d in (self.releases_dir, self.incoming_dir):
            d.mkdir(parents=True, exist_ok=True)

    # ── журнал ──

    def say(self, action: str, ok: bool, ref: str = "", detail: str = "", by: str = "", **extra) -> dict:
        rec = {"at": now_iso(), "action": action, "ref": ref, "ok": bool(ok), "detail": detail[:500], "by": by}
        rec.update(extra)
        try:
            with open(self.journal, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError as e:
            log.warning("журнал выкаток не пишется (%s)", e)
        log.info("Recovery Lab: %s %s%s%s", action, ref or "—", " — ок" if ok else " — ОТКАЗ",
                 f": {detail}" if detail else "")
        return rec

    def tail(self, lines: int = JOURNAL_TAIL) -> list[dict]:
        try:
            raw = self.journal.read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for line in raw[-max(0, lines):]:
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
        return out

    # ── чтение ──

    def pointer_read(self) -> dict:
        try:
            data = json.loads(self.pointer.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def path_of(self, ref: str) -> Path | None:
        if not REF_RE.match(ref or ""):
            return None
        d = self.releases_dir / ref
        return d if d.is_dir() else None

    def current_ref(self) -> str:
        return str(self.pointer_read().get("ref") or "")

    def prev_ref(self) -> str:
        return str(self.pointer_read().get("prev") or "")

    def current_path(self) -> Path | None:
        """Папка текущей версии — то, из чего станция обязана запускать код Recovery Lab."""
        return self.path_of(self.current_ref())

    def listing_tool(self) -> Path | None:
        cur = self.current_path()
        if cur is None:
            return None
        tool = cur / Path(LISTING_TOOL)
        return tool if tool.is_file() else None

    def passport(self, ref: str) -> dict:
        d = self.path_of(ref)
        if d is None:
            return {}
        try:
            data = json.loads((d / "release.json").read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def list(self) -> list[dict]:
        out = []
        cur, prev = self.current_ref(), self.prev_ref()
        for d in sorted(self.releases_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if not d.is_dir() or d.name.startswith("."):
                continue
            p = self.passport(d.name)
            out.append({"ref": d.name, "at": p.get("at"), "from": p.get("from"),
                        "verified": bool((p.get("verify") or {}).get("ok")),
                        "files": p.get("files"), "bytes": p.get("bytes"),
                        "current": d.name == cur, "prev": d.name == prev})
        return out

    def status(self) -> dict:
        cur, prev = self.current_ref(), self.prev_ref()
        pt = self.pointer_read()
        return {"root": str(self.root), "current": cur or None, "prev": prev or None,
                "current_path": str(self.current_path() or ""), "activated_at": pt.get("at"),
                "activated_by": pt.get("by"), "listing_tool": str(self.listing_tool() or ""),
                "releases": self.list(), "busy": list(self.busy_fn() if self.busy_fn else []),
                "journal": self.tail()}

    # ── приём версии ──

    def receive(self, ref: str, data: bytes, sha256: str = "", by: str = "", force: bool = False
                ) -> tuple[dict | None, str | None]:
        """Архив версии от сервера → `releases/<ref>` + проверка. Текущую версию не меняет:
        переключение — отдельным шагом (`activate`), чтобы непроверенная версия не стала рабочей."""
        if not REF_RE.match(ref or ""):
            return None, "ref: sha, тег или метка из букв, цифр, точки, дефиса, подчёркивания (до 64)"
        if not data:
            return None, "пустое тело запроса"
        if len(data) > MAX_ARCHIVE:
            return None, f"архив {len(data)} Б — больше {MAX_ARCHIVE}"
        got = hashlib.sha256(data).hexdigest()
        if sha256 and got != str(sha256).strip().lower():
            self.say("receive", False, ref, "sha256 архива не совпал", by)
            return None, f"sha256 не совпал: пришло {got[:12]}, ждали {str(sha256)[:12]}"
        with self.lock:
            exists = self.path_of(ref)
            if exists is not None:
                if ref == self.current_ref():
                    # Текущую версию из-под себя не перекладываем даже по force: по ней может идти
                    # листинг, а «половина файлов новая, половина старая» хуже любой старой версии.
                    # Нужно переложить ту же метку — сначала откат (`POST /rlab/rollback`).
                    return dict(self.passport(ref), ref=ref, existed=True), None
                shutil.rmtree(exists, ignore_errors=True)
            tmp = self.releases_dir / f".tmp-{ref}"
            shutil.rmtree(tmp, ignore_errors=True)
            try:
                count, nbytes = self._unpack(data, tmp)
            except (OSError, ValueError, zipfile.BadZipFile, RuntimeError) as e:
                shutil.rmtree(tmp, ignore_errors=True)
                self.say("receive", False, ref, f"архив не разложен: {e}", by)
                return None, f"архив не разложен: {e}"
            report = self.verify(tmp)
            passport = {"ref": ref, "at": now_iso(), "from": by, "sha256": got, "archive_bytes": len(data),
                        "files": count, "bytes": nbytes, "verify": report}
            (tmp / "release.json").write_text(json.dumps(passport, ensure_ascii=False, indent=1),
                                              encoding="utf-8")
            if not report["ok"]:
                # Негодную версию держим как есть (не затирая рабочую) — по release.json видно, что не так.
                bad = self.releases_dir / f".bad-{ref}"
                shutil.rmtree(bad, ignore_errors=True)
                tmp.rename(bad)
                self.say("receive", False, ref, "проверка не прошла: " + report["why"], by)
                return None, "проверка версии не прошла: " + report["why"]
            tmp.rename(self.releases_dir / ref)
            self.say("receive", True, ref, f"{count} файлов, {nbytes} Б", by)
            return passport, None

    def _unpack(self, data: bytes, dest: Path) -> tuple[int, int]:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            members, err = safe_members(z)
            if err:
                raise RuntimeError(err)
            names = {name for _, name in members}
            missing = [r for r in REQUIRED if r not in names]
            if missing:
                raise RuntimeError("это не Recovery Lab — нет " + ", ".join(missing))
            dest.mkdir(parents=True)
            nbytes = 0
            for info, name in members:
                target = dest / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(info) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
                nbytes += target.stat().st_size
            return len(members), nbytes

    # ── проверка ──

    def verify(self, path: Path) -> dict:
        """Три проверки по ТЗ 4688: файлы на месте, всё компилируется, построитель листинга живой."""
        started = time.time()
        checks = []
        missing = [r for r in REQUIRED if not (path / Path(r)).is_file()]
        checks.append({"name": "файлы", "ok": not missing,
                       "detail": "все на месте" if not missing else "нет: " + ", ".join(missing)})
        if not missing:
            # workers=1 — строго в этом процессе: агент живёт под pythonw задачей планировщика, и
            # процессный пул compileall там не поднимается (BrokenProcessPool, проверено 02.12).
            ok_compile = compileall.compile_dir(str(path), quiet=2, force=True, workers=1)
            checks.append({"name": "компиляция", "ok": bool(ok_compile),
                           "detail": "все .py компилируются" if ok_compile else "есть файлы с ошибкой синтаксиса"})
            if ok_compile:
                checks.append(self._smoke(path))
        report = {"ok": all(c["ok"] for c in checks), "checks": checks,
                  "seconds": round(time.time() - started, 1)}
        report["why"] = "; ".join(f"{c['name']}: {c['detail']}" for c in checks if not c["ok"])
        return report

    def _smoke(self, path: Path) -> dict:
        """`listing.py --help` в отдельном процессе: поднимаются core.image и core.source — те импорты,
        на которых версия и ломается. Данных не читает, диск не трогает."""
        cmd = [self.python, "-I", str(path / Path(LISTING_TOOL)), "--help"]
        try:
            # Вывод забираем трубами, консоль ему не нужна: без флага под агентом (pythonw) каждая
            # проверка версии мигала окном python.exe (7642).
            r = subprocess.run(cmd, capture_output=True, timeout=SMOKE_TIMEOUT,
                               stdin=subprocess.DEVNULL, cwd=str(path), creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError) as e:
            return {"name": "построитель", "ok": False, "detail": f"не запустился: {e}"}
        if r.returncode != 0:
            err = (r.stderr or r.stdout or b"").decode("utf-8", "replace").strip()[-400:]
            return {"name": "построитель", "ok": False, "detail": f"код {r.returncode}: {err}"}
        return {"name": "построитель", "ok": True, "detail": "listing.py --help отвечает"}

    # ── переключение и откат ──

    def _busy(self, for_jobs=()) -> list:
        """Чем станция занята. `for_jobs` — дела, ради которых обновляемся (7070): их работа переключение не
        держит, если её можно закрыть и открыть заново (решает `busy_fn` агента)."""
        if not self.busy_fn:
            return []
        return list(self.busy_fn(for_jobs=tuple(for_jobs)) if for_jobs else self.busy_fn())

    def activate(self, ref: str, by: str = "", force: bool = False,
                 for_jobs=()) -> tuple[dict | None, str | None]:
        """Сделать версию текущей. Прошлая остаётся рядом — ею и откатываются."""
        d = self.path_of(ref)
        if d is None:
            return None, f"версии {ref} на станции нет"
        if not force and not (self.passport(ref).get("verify") or {}).get("ok"):
            return None, f"версия {ref} не прошла проверку — переключаться на неё нельзя"
        busy = self._busy(for_jobs)
        if busy and not force:
            # Граница из ТЗ: пока станция читает носитель клиента, версию под ней не меняем.
            return None, "станция занята (" + "; ".join(busy)[:200] + ") — переключение после окончания"
        with self.lock:
            cur = self.current_ref()
            if cur == ref:
                return dict(self.status(), existed=True), None
            pt = {"ref": ref, "at": now_iso(), "by": by, "prev": cur or self.prev_ref()}
            self._write_pointer(pt)
            self.say("activate", True, ref, f"прошлая: {pt['prev'] or '—'}", by)
            self.prune()
            return self.status(), None

    def rollback(self, by: str = "", force: bool = False) -> tuple[dict | None, str | None]:
        """Вернуться на прошлую версию. Текущая становится прошлой — повторный откат возвращает назад."""
        prev = self.prev_ref()
        if not prev:
            return None, "прошлой версии нет — откатываться не на что"
        if self.path_of(prev) is None:
            return None, f"папки прошлой версии {prev} на станции нет"
        busy = self._busy()
        if busy and not force:
            return None, "станция занята (" + "; ".join(busy)[:200] + ") — откат после окончания"
        with self.lock:
            cur = self.current_ref()
            self._write_pointer({"ref": prev, "at": now_iso(), "by": by, "prev": cur})
            self.say("rollback", True, prev, f"было: {cur or '—'}", by)
            return self.status(), None

    def _write_pointer(self, data: dict) -> None:
        tmp = self.pointer.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.pointer)

    def prune(self) -> list[str]:
        """Старые версии: держим текущую, прошлую и `keep` самых свежих. Моложе часа не трогаем —
        по такой версии может идти листинг."""
        keepset = {self.current_ref(), self.prev_ref()}
        dirs = [d for d in self.releases_dir.iterdir() if d.is_dir() and not d.name.startswith(".")]
        dirs.sort(key=lambda x: x.stat().st_mtime, reverse=True)
        gone = []
        for d in dirs[self.keep:]:
            if d.name in keepset or time.time() - d.stat().st_mtime < PRUNE_MIN_AGE:
                continue
            try:
                shutil.rmtree(d)
                gone.append(d.name)
            except OSError as e:                 # версия занята работающим построителем — оставляем
                log.info("версия %s не удалена (%s)", d.name, e)
        for d in list(self.releases_dir.glob(".bad-*")) + list(self.releases_dir.glob(".tmp-*")):
            if time.time() - d.stat().st_mtime > PRUNE_MIN_AGE:
                shutil.rmtree(d, ignore_errors=True)
        if gone:
            self.say("prune", True, "", "удалены: " + ", ".join(gone))
        return gone


class Incoming:
    """Архивы кода САМОЙ станции, присланные сервером. Агент их только кладёт: применяет и
    перезапускает отдельный процесс `station_update.py` — то, что обновляет, само себя не обновляет
    (решение Виктора 02.12.2026)."""

    NAME_RE = re.compile(r"^station-(?P<ref>[0-9A-Za-z][0-9A-Za-z._-]{0,63})\.zip$")

    def __init__(self, directory):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)

    def put(self, ref: str, data: bytes, sha256: str = "", by: str = "") -> tuple[dict | None, str | None]:
        if not REF_RE.match(ref or ""):
            return None, "ref: sha, тег или метка из букв, цифр, точки, дефиса, подчёркивания (до 64)"
        if not data:
            return None, "пустое тело запроса"
        if len(data) > MAX_ARCHIVE:
            return None, f"архив {len(data)} Б — больше {MAX_ARCHIVE}"
        got = hashlib.sha256(data).hexdigest()
        if sha256 and got != str(sha256).strip().lower():
            return None, f"sha256 не совпал: пришло {got[:12]}, ждали {str(sha256)[:12]}"
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                members, err = safe_members(z)
                if err:
                    return None, err
                names = {name for _, name in members}
        except (zipfile.BadZipFile, OSError, ValueError) as e:
            return None, f"архив не читается: {e}"
        if "agent.py" not in names:
            return None, "это не код станции — в архиве нет agent.py"
        zip_path = self.dir / f"station-{ref}.zip"
        tmp = zip_path.with_suffix(".zip.part")
        tmp.write_bytes(data)
        tmp.replace(zip_path)
        meta = {"ref": ref, "at": now_iso(), "sha256": got, "bytes": len(data), "by": by,
                "state": "pending", "files": len(members)}
        self._write_meta(ref, meta)
        log.info("код станции %s принят (%d Б) — применит station_update.py", ref, len(data))
        return meta, None

    def _meta_path(self, ref: str) -> Path:
        return self.dir / f"station-{ref}.json"

    def _write_meta(self, ref: str, meta: dict) -> None:
        tmp = self._meta_path(ref).with_suffix(".json.tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self._meta_path(ref))

    def items(self) -> list[dict]:
        out = []
        for f in sorted(self.dir.glob("station-*.zip"), key=lambda x: x.stat().st_mtime, reverse=True):
            m = self.NAME_RE.match(f.name)
            if not m:
                continue
            ref = m.group("ref")
            try:
                meta = json.loads(self._meta_path(ref).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {"ref": ref, "state": "pending"}
            meta["zip"] = str(f)
            out.append(meta)
        return out

    def pending(self) -> list[dict]:
        return [m for m in self.items() if m.get("state") == "pending"]

    def mark(self, ref: str, state: str, detail: str = "") -> None:
        try:
            meta = json.loads(self._meta_path(ref).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            meta = {"ref": ref}
        meta.update(state=state, detail=detail[:500], done_at=now_iso())
        self._write_meta(ref, meta)


# ── командная строка станции ──
# Нужна там, где агента нет: задача планировщика исполнителя заданий и разбор руками. Белый список
# обновлятора возит только файлы из корня, поэтому отдельного помощника не делаем — он здесь.
#
#     python rlab.py --current                   путь текущей версии Recovery Lab
#     python rlab.py --status                    то же подробно, в JSON
#     python rlab.py --runner --once             исполнитель заданий ИЗ ТЕКУЩЕЙ версии
#     python rlab.py --config agent.ini --current

def root_from_config(path: str) -> Path:
    """Корень версий: `rlab_root` из agent.ini, иначе `<state_dir|папка агента>\\rlab` — как у агента."""
    import configparser
    cfg = {}
    parser = configparser.ConfigParser()
    if path and parser.read(path, encoding="utf-8") and "agent" in parser:
        cfg = dict(parser["agent"])
    root = str(cfg.get("rlab_root", "")).strip()
    return Path(root) if root else Path(cfg.get("state_dir") or Path(__file__).resolve().parent) / "rlab"


def main(argv: list[str] | None = None) -> int:
    import argparse
    argv = list(sys.argv[1:] if argv is None else argv)
    rest: list[str] = []
    if "--runner" in argv:
        # Всё после --runner отдаём исполнителю как есть: у него свои --status и --once, и разбирать
        # их здесь означало бы молча съесть чужие аргументы.
        i = argv.index("--runner")
        rest, argv = argv[i + 1:], argv[:i + 1]
    ap = argparse.ArgumentParser(description="Версии Recovery Lab на станции (задача 4688)")
    ap.add_argument("--config", default=str(Path(__file__).resolve().with_name("agent.ini")))
    ap.add_argument("--current", action="store_true", help="путь текущей версии")
    ap.add_argument("--status", action="store_true", help="что стоит и что лежит рядом (JSON)")
    ap.add_argument("--runner", action="store_true",
                    help="запустить исполнителя заданий из текущей версии; аргументы после --runner — ему")
    args = ap.parse_args(argv)
    rel = Releases(root_from_config(args.config))
    cur = rel.current_path()
    if args.status:
        print(json.dumps(rel.status(), ensure_ascii=False, indent=1))
        return 0
    if args.runner:
        if cur is None:
            print("версии Recovery Lab на станции нет — выкатите её с сервера "
                  "(scripts/station_deploy.py --ref …)", file=sys.stderr)
            return 3
        return subprocess.call(module_cmd(cur, "station.runner", *rest), cwd=str(cur),
                               creationflags=child_flags())
    if cur is None:
        print("нет", file=sys.stderr)
        return 3
    print(cur)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
