"""Листинги по файл-образам задач PC-3000 (агент 1.5): запуск построителя и отдача результата.

Агент только запускает построитель отдельным процессом с пониженным приоритетом и отдаёт его status.json и
готовые .acerep. Построитель — `modules/listing/listing.py` из ТЕКУЩЕЙ версии Recovery Lab, которую привёз
сервер (`rlab.Releases`, задача 4688): до этого на LAB-VLAD он брался из `listing_tool` в agent.ini, и
исправления Recovery Lab на станцию не попадали вовсе (К46310, 02.12.2026). `listing_tool` остался запасным
путём: текущей версии нет — работаем как раньше. Чем строили, видно в `request.json` (`tool`, `rlab_ref`).
Источник построитель только читает; пишет он только в свою папку `listing_dir\\<id>`.

Разрешены только папки из индекса дисков (GET /disks), у которых есть файл-образ (`pc3000-chunks` / `file-image`):
так бэк не может попросить прочитать произвольный путь, а задачи «напрямую с пациентом» не трогаются вовсе.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

log = logging.getLogger("lab_agent")

IMAGE_KINDS = ("pc3000-chunks", "file-image")
DE_KINDS = ("de-storage", "deff", "de-versions")      # хранилище PC-3000 DE: построитель открывает папку задачи
ID_RE = re.compile(r"^[0-9A-Za-z_-]{1,80}$")
MAX_PARALLEL = 2
KILL_WAIT_SEC = 15        # отмена: столько ждём taskkill и столько же — конца построителя
BELOW_NORMAL = 0x00004000
NO_WINDOW = 0x08000000


def _open_in_pc3000(path: str) -> str | None:
    """Задача открыта сейчас в PC-3000 (по заголовкам окон) → «порт · утилита · папка», иначе None."""
    try:
        import pc3000mon
        ks = pc3000mon.kernels()
    except Exception:          # noqa: BLE001 — монитора нет: остаётся проверка построителя по времени файлов
        return None
    p = os.path.normcase(os.path.normpath(path or ""))
    for k in ks:
        t = k.get("task")
        if not t:
            continue
        tn = os.path.normcase(os.path.normpath(t))
        if p == tn or p.startswith(tn.rstrip("\\") + "\\"):
            return " · ".join(x for x in (k.get("port"), k.get("utility"), t) if x)
    return None


class Listings:
    def __init__(self, root: Path, tool: str, python: str | None = None, pool=None, releases=None):
        self.root = Path(root)
        self.tool = tool                  # запасной построитель из agent.ini (listing_tool)
        self.python = python or _console_python()
        self.pool = pool
        self.releases = releases          # rlab.Releases — версии Recovery Lab от сервера
        self.lock = threading.Lock()
        self.procs: dict[str, subprocess.Popen] = {}
        self.root.mkdir(parents=True, exist_ok=True)

    # ── чем строить ──
    def resolve_tool(self) -> tuple[str | None, str | None]:
        """(построитель, версия Recovery Lab). Сначала текущая версия от сервера, потом `listing_tool`."""
        if self.releases is not None:
            tool = self.releases.listing_tool()
            if tool:
                return str(tool), self.releases.current_ref()
        if self.tool and Path(self.tool).is_file():
            return self.tool, None
        return None, None

    # ── что можно строить ──
    def image_source(self, path: str) -> tuple[str | None, str | None]:
        """Папка задачи из индекса → (путь к образу, ошибка)."""
        if self.pool is None:
            return None, "индекс дисков выключен — строить листинг не из чего"
        want = os.path.normcase(os.path.normpath(path or ""))
        for f in self.pool.snapshot().get("folders", []):
            if os.path.normcase(os.path.normpath(f.get("path", ""))) != want:
                continue
            imgs = [i for i in f.get("images") or [] if i.get("kind") in IMAGE_KINDS]
            if not imgs:
                if any(i.get("kind") in DE_KINDS for i in f.get("images") or []):
                    return f["path"], None
                kinds = ", ".join(sorted({i.get("kind", "?") for i in f.get("images") or []})) or "образа нет"
                return None, f"у задачи нет ни файл-образа, ни хранилища DE ({kinds}) — строить не из чего"
            best = max(imgs, key=lambda i: i.get("bytes") or 0)
            src = os.path.join(f["path"], best["where"]) if best.get("where") else f["path"]
            if best.get("kind") == "file-image" and best.get("name"):
                src = os.path.join(src, best["name"])
            return src, None
        return None, "папки нет в индексе дисков (GET /disks?refresh=1 и повторить)"

    # ── запуск ──
    def start(self, path: str, order: str, volumes=None, pbr_base=None) -> tuple[dict | None, str | None]:
        order = "".join(ch for ch in str(order or "") if ch.isdigit())
        if not 3 <= len(order) <= 8:
            return None, "order: номер заказа цифрами"
        if pbr_base not in (None, "") and not (str(pbr_base).isdigit() and 900001 <= int(pbr_base) <= 999000):
            return None, "pbr_base: целое 900001…999000"
        tool, ref = self.resolve_tool()
        if not tool:
            return None, ("построителя нет: версию Recovery Lab на станцию не выкатывали "
                          "(POST /rlab/release) и listing_tool в agent.ini не задан")
        src, err = self.image_source(path)
        if err:
            return None, err
        # Открытая в PC-3000 задача — не запрет: читаем с общим доступом, PC-3000 ничего не блокируем.
        # Листинг — снимок на момент запуска; если задача пишется прямо сейчас, построитель сам откажет
        # (файлы образа менялись за последние 10 минут).
        busy = _open_in_pc3000(path) or _open_in_pc3000(src)
        with self.lock:
            self._reap()
            for bid, p in self.procs.items():
                st = self.status(bid) or {}
                if os.path.normcase(st.get("source", "")) == os.path.normcase(src):
                    return dict(st, id=bid, existed=True), None
            if len(self.procs) >= MAX_PARALLEL:
                return None, f"уже строятся {len(self.procs)} листинга — дождитесь"
            bid = f"{order}-{datetime.now():%Y%m%d-%H%M%S}"
            out = self.root / bid
            out.mkdir(parents=True)
            vols = [int(v) for v in (volumes or []) if str(v).isdigit()]
            meta = {"id": bid, "order": order, "path": path, "source": src, "state": "starting",
                    "started": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "pbr_base": int(pbr_base) if pbr_base not in (None, "") else 900001, "volumes": vols,
                    "open_in_pc3000": busy, "tool": tool, "rlab_ref": ref}
            (out / "request.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
            cmd = [self.python, "-I", tool, "--task", src, "--order", order, "--out", str(out),
                   "--pbr-base", str(meta["pbr_base"])]
            if vols:
                cmd += ["--volumes", ",".join(map(str, vols))]
            errf = open(out / "stderr.txt", "wb")
            self.procs[bid] = subprocess.Popen(cmd, stdout=errf, stderr=errf, stdin=subprocess.DEVNULL,
                                               cwd=str(Path(tool).parent),
                                               creationflags=BELOW_NORMAL | NO_WINDOW)
            errf.close()
        log.info("листинг %s: строю по %s (заказ %s) версией %s", bid, src, order, ref or "listing_tool")
        return meta, None

    def cancel(self, bid: str) -> bool:
        with self.lock:
            p = self.procs.get(bid)
            if not p:
                return False
            # Каждое ожидание — с пределом (10419): замок держит все листинги, а построитель, застрявший на чтении
            # сбойного диска, может не сняться. Тогда он остаётся в списке идущих — станция занята, и это правда.
            try:
                subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=KILL_WAIT_SEC,
                               creationflags=NO_WINDOW)
                p.wait(timeout=KILL_WAIT_SEC)
            except (OSError, subprocess.TimeoutExpired) as e:
                log.warning("листинг %s: построитель %s не снялся: %s", bid, p.pid, e)
            if p.poll() is not None:
                self.procs.pop(bid, None)
        d = self._dir(bid)
        if d:
            try:
                st = json.loads((d / "status.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                st = {}
            st.update(state="cancelled", stage="остановлено")
            (d / "status.json").write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
        log.info("листинг %s: остановлен по запросу", bid)
        return True

    def _reap(self):
        for bid, p in list(self.procs.items()):
            rc = p.poll()
            if rc is None:
                continue
            self.procs.pop(bid, None)
            d = self._dir(bid)
            st = self.status(bid) or {}
            if rc != 0 and st.get("state") in (None, "starting", "running") and d:
                err = (d / "stderr.txt").read_bytes()[-2000:].decode("utf-8", "replace") if (d / "stderr.txt").exists() else ""
                st.update(state="error", stage="построитель упал", errors=(st.get("errors") or []) + [f"код {rc}: {err}"])
                (d / "status.json").write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")

    # ── чтение ──
    def _dir(self, bid: str) -> Path | None:
        if not ID_RE.match(bid or ""):
            return None
        d = self.root / bid
        return d if d.is_dir() else None

    def status(self, bid: str) -> dict | None:
        d = self._dir(bid)
        if not d:
            return None
        st = {}
        for name in ("request.json", "status.json"):
            try:
                st.update(json.loads((d / name).read_text(encoding="utf-8")))
            except (OSError, ValueError):
                pass
        st["id"] = bid
        st["running"] = bid in self.procs and self.procs[bid].poll() is None
        st["files"] = [{"name": f.name, "bytes": f.stat().st_size} for f in sorted(d.glob("*.acerep"))]
        return st

    def list(self) -> list[dict]:
        with self.lock:
            self._reap()
        out = []
        for d in sorted(self.root.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True)[:200]:
            st = self.status(d.name) if d.is_dir() else None
            if st:
                st.pop("log", None); st.pop("traceback", None)
                out.append(st)
        return out

    def file(self, bid: str, name: str) -> Path | None:
        d = self._dir(bid)
        if not d or not name or "/" in name or "\\" in name or not name.lower().endswith(".acerep"):
            return None
        f = d / name
        return f if f.is_file() else None


def _console_python() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").exists():
        return str(exe.parent / "python.exe")
    return str(exe)
