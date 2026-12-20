"""«Занята» для выкатки — только наша работа (задача 7070, агент 1.18).

Правило Виктора 17.12.2026 ~17:58: работа чужого софта (PC-3000, DE, HDS, R-Studio/DMDE) станцию занятой не
делает; занята — когда работает наш Recovery Lab, и то не всегда: обновление, нужное самому делу, — закрыть,
обновить, открыть заново. Дела сессии станции (`op=claude`) смотрят, как читает PC-3000/DE, — выкатку не держат.
Руки посреди заявки — держат. После включения агент ждёт прохода сторожа из новой версии, иначе откат.
"""
import json
import os
import sys
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agent  # noqa: E402
import rlab  # noqa: E402
from test_busy import TOKEN, iso, pulse, station  # noqa: E402,F401 — фикстура station
from test_rlab import make_zip, release_files  # noqa: E402


def job(jobs: Path, job_id: str, state: str, op: str, wrote_at: float | None = None) -> Path:
    d = jobs / job_id
    d.mkdir()
    (d / "job.json").write_text(json.dumps({"job_id": job_id, "op": op}), encoding="utf-8")
    (d / "state.json").write_text(json.dumps({"state": state}), encoding="utf-8")
    (d / "events.jsonl").write_text(json.dumps({"seq": 1, "kind": "step", "text": "x"}) + "\n", encoding="utf-8")
    t = time.time() - 60 if wrote_at is None else wrote_at
    for name in ("state.json", "events.jsonl"):
        os.utime(d / name, (t, t))
    return d


def hands_doing(tmp_path: Path, started_ago_sec: float | None):
    """Отметка помощника рук, как её пишет `modules/pc3000/hands.py` (поля русскими именами)."""
    folder = tmp_path / "hands"
    folder.mkdir(exist_ok=True)
    now = datetime.now(timezone.utc)
    doing = None if started_ago_sec is None else {
        "id": "a156", "действие": "windisk.mount",
        "с": (now - timedelta(seconds=started_ago_sec)).isoformat(timespec="seconds")}
    (folder / "state.json").write_text(json.dumps({"время": now.isoformat(timespec="seconds"), "pid": 1,
                                                   "сейчас": doing}, ensure_ascii=False), encoding="utf-8")


def releases(tmp_path: Path, *refs) -> rlab.Releases:
    rel = rlab.Releases(tmp_path / "rlab", busy_fn=agent.station_busy)
    for ref in refs:
        _, err = rel.receive(ref, make_zip(release_files()))
        assert err is None, err
    return rel


# ── что держит выкатку ──

def test_сессия_станции_наблюдает_и_не_держит(station):
    job(station, "task-7235-r3394", "running", "claude")
    load = agent.station_load()
    assert load["busy"] == []
    assert load["watching"] and load["watching"][0].startswith("задание task-7235-r3394 (claude, running")


def test_дело_исполнителя_держит_как_раньше(station):
    """Наш код сам листит — это работа Recovery Lab, держит."""
    job(station, "K46768", "running", "listing")
    assert agent.station_load()["busy"] == ["задание K46768 в работе (running, исполнитель писал 1 мин назад)"]


def test_зависшее_наблюдение_остаётся_зависшим(station):
    job(station, "task-1-r1", "running", "claude", wrote_at=time.time() - 3 * 3600)
    load = agent.station_load()
    assert load["busy"] == [] and load["watching"] == []
    assert load["stale"][0].startswith("задание task-1-r1: застряло")


def test_руки_посреди_заявки_держат(station, tmp_path):
    hands_doing(tmp_path, 20)
    load = agent.station_load()
    assert load["busy"] == ["руки выполняют заявка рукам a156 (windisk.mount) 20 с"]


def test_руки_без_заявки_не_держат(station, tmp_path):
    hands_doing(tmp_path, None)
    assert agent.station_load()["busy"] == []


def test_заявка_рукам_зависла_и_не_держит(station, tmp_path):
    hands_doing(tmp_path, 45 * 60)
    load = agent.station_load()
    assert load["busy"] == []
    assert load["stale"] == ["заявка рукам a156 (windisk.mount): начата 45 мин назад и не закончена — помощник "
                             "завис или умер посреди неё, переключение не держит"]


# ── обновление для самого дела ──

def test_обновление_для_дела_не_ждёт_его(station, tmp_path):
    job(station, "K46768", "running", "listing")
    job(station, "K46790", "running", "lost")
    load = agent.station_load(for_jobs=["K46768"])
    assert load["restart"] == ["K46768"]
    assert load["busy"] == ["задание K46790 в работе (running, исполнитель писал 1 мин назад)"], \
        "чужое дело по-прежнему держит"


def test_образ_и_запись_клиенту_держат_даже_для_себя(station):
    job(station, "K1", "running", "image")
    job(station, "K2", "extracting", "deliver")
    load = agent.station_load(for_jobs=["K1", "K2"])
    assert load["restart"] == []
    assert len(load["busy"]) == 2 and "образ носителя" in load["busy"][0] and "запись выгрузки" in load["busy"][1]


def test_дело_из_пульса_для_обновления(station):
    job(station, "K46768", "running", "listing")
    pulse(station, time.time() - 5, running=["K46768"])
    load = agent.station_load(for_jobs=["K46768"])
    assert load["busy"] == [] and load["restart"] == ["K46768"]


def test_включение_для_дела_кладёт_отметку_перезапуска(station, tmp_path, monkeypatch):
    d = job(station, "K46768", "running", "listing")
    rel = releases(tmp_path, "1111aaaa")
    monkeypatch.setattr(agent, "RLAB", rel)
    st, err, _ = agent.activate_rlab("1111aaaa", by="тест", check=False)
    assert st is None and "станция занята (задание K46768" in err, "без for_jobs дело держит"
    st, err, extra = agent.activate_rlab("1111aaaa", by="тест", for_jobs=["K46768"], check=False)
    assert err is None and st["current"] == "1111aaaa" and extra["restarted"] == ["K46768"]
    mark = json.loads((d / agent.RESTART_MARK).read_text(encoding="utf-8"))
    assert mark["to"] == "1111aaaa"


def test_включение_при_наблюдателе_идёт_без_ожидания(station, tmp_path, monkeypatch):
    job(station, "task-7235-r3394", "running", "claude")
    rel = releases(tmp_path, "1111aaaa")
    monkeypatch.setattr(agent, "RLAB", rel)
    st, err, extra = agent.activate_rlab("1111aaaa", by="тест", check=False)
    assert err is None and st["current"] == "1111aaaa" and extra["watching"] == ["task-7235-r3394"]


# ── проверка после включения ──

def watch_pass_file(tmp_path: Path, at: float, ref: str):
    log_dir = tmp_path / "logs"
    log_dir.mkdir(exist_ok=True)
    agent.CONFIG["logfile"] = str(log_dir / "agent.log")
    (log_dir / agent.WATCH_PASS_FILE).write_text(json.dumps({"at": iso(at), "ref": ref}), encoding="utf-8")


class Clock:
    """Часы проверки: каждый `sleep` двигает время, а `on_sleep` даёт подложить проход сторожа."""
    def __init__(self, t, on_sleep=None):
        self.t, self.on_sleep, self.slept = t, on_sleep, 0

    def __call__(self):
        return self.t

    def sleep(self, sec):
        self.t += sec
        self.slept += 1
        if self.on_sleep:
            self.on_sleep(self)


def test_сторож_поднялся_из_новой_версии(station, tmp_path, monkeypatch):
    rel = releases(tmp_path, "1111aaaa", "2222bbbb")
    rel.activate("1111aaaa")
    rel.activate("2222bbbb")
    monkeypatch.setattr(agent, "RLAB", rel)
    at = time.time()
    watch_pass_file(tmp_path, at - 100, "1111aaaa")
    before = agent.watch_pass()
    w = job(station, "task-1-r1", "running", "claude", wrote_at=at + 30)
    clock = Clock(at, on_sleep=lambda c: c.slept == 3 and watch_pass_file(tmp_path, c.t, "2222bbbb"))
    res = agent.after_activate("2222bbbb", at, before, ["task-1-r1"], prev="1111aaaa", sleep=clock.sleep,
                               clock=clock, poll=15)
    assert res["state"] == "ok" and not res["rolled_back"] and rel.current_ref() == "2222bbbb"
    assert res["jobs"] == {"task-1-r1": "пишет после включения"}
    assert w.is_dir()
    assert rel.tail()[-1]["action"] == "check" and rel.tail()[-1]["ok"] is True


def test_сторож_не_поднялся_откат(station, tmp_path, monkeypatch):
    rel = releases(tmp_path, "1111aaaa", "2222bbbb")
    rel.activate("1111aaaa")
    rel.activate("2222bbbb")
    monkeypatch.setattr(agent, "RLAB", rel)
    at = time.time()
    watch_pass_file(tmp_path, at - 100, "1111aaaa")
    clock = Clock(at)
    res = agent.after_activate("2222bbbb", at, agent.watch_pass(), [], prev="1111aaaa", sleep=clock.sleep, clock=clock,
                               poll=15)
    assert res["state"] == "failed" and res["rolled_back"] is True
    assert rel.current_ref() == "1111aaaa"
    acts = [(j["action"], j["ok"]) for j in rel.tail()[-2:]]
    assert acts == [("check", False), ("rollback", True)]
    assert agent.AFTER["state"] == "failed"


def test_сторож_до_выкатки_не_шёл_не_откатываю(station, tmp_path, monkeypatch):
    rel = releases(tmp_path, "1111aaaa", "2222bbbb")
    rel.activate("1111aaaa")
    rel.activate("2222bbbb")
    monkeypatch.setattr(agent, "RLAB", rel)
    at = time.time()
    watch_pass_file(tmp_path, at - 3600, "1111aaaa")
    clock = Clock(at)
    res = agent.after_activate("2222bbbb", at, agent.watch_pass(), [], sleep=clock.sleep, clock=clock)
    assert res["state"] == "no_watch" and clock.slept == 0 and rel.current_ref() == "2222bbbb"


def test_сторож_не_из_текущей_версии_не_повод_откатывать(station, tmp_path, monkeypatch):
    """Сторож из клона (ref пуст) новую версию не возьмёт никогда — ждать его и откатывать было бы ложью."""
    rel = releases(tmp_path, "1111aaaa", "2222bbbb")
    rel.activate("1111aaaa")
    rel.activate("2222bbbb")
    monkeypatch.setattr(agent, "RLAB", rel)
    at = time.time()
    watch_pass_file(tmp_path, at - 100, "")
    clock = Clock(at)
    res = agent.after_activate("2222bbbb", at, agent.watch_pass(), [], prev="1111aaaa",
                               sleep=clock.sleep, clock=clock)
    assert res["state"] == "no_watch" and "не из текущей" in res["watch"] and clock.slept == 0
    assert rel.current_ref() == "2222bbbb"


def test_пока_ждали_включили_другую(station, tmp_path, monkeypatch):
    rel = releases(tmp_path, "1111aaaa", "2222bbbb", "3333cccc")
    rel.activate("1111aaaa")
    rel.activate("2222bbbb")
    monkeypatch.setattr(agent, "RLAB", rel)
    at = time.time()
    watch_pass_file(tmp_path, at - 100, "1111aaaa")
    clock = Clock(at, on_sleep=lambda c: rel.activate("3333cccc"))
    res = agent.after_activate("2222bbbb", at, agent.watch_pass(), [], sleep=clock.sleep, clock=clock)
    assert res["state"] == "superseded" and rel.current_ref() == "3333cccc"


def test_get_rlab_отдаёт_наблюдателей_и_проход_сторожа(station, tmp_path, monkeypatch):
    job(station, "task-7235-r3394", "running", "claude")
    watch_pass_file(tmp_path, time.time() - 30, "1111aaaa")
    monkeypatch.setattr(agent, "RLAB", releases(tmp_path))
    server = ThreadingHTTPServer(("127.0.0.1", 0), agent.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/rlab")
        req.add_header("Authorization", f"Bearer {TOKEN}")
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.loads(r.read())
    finally:
        server.shutdown()
        server.server_close()
    assert data["busy"] == [] and len(data["watching"]) == 1
    assert data["watch_pass"]["ref"] == "1111aaaa" and "_t" not in data["watch_pass"]


@pytest.mark.parametrize("q, body, want", [
    ("?for_jobs=K46768", {"ref": "1111aaaa"}, ["K46768"]),
    ("", {"ref": "1111aaaa", "for_jobs": ["K46768"]}, ["K46768"]),
])
def test_post_activate_for_jobs(station, tmp_path, monkeypatch, q, body, want):
    job(station, "K46768", "running", "listing")
    monkeypatch.setattr(agent, "RLAB", releases(tmp_path, "1111aaaa"))
    server = ThreadingHTTPServer(("127.0.0.1", 0), agent.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/rlab/activate{q}",
                                     method="POST", data=json.dumps(body).encode("utf-8"))
        req.add_header("Authorization", f"Bearer {TOKEN}")
        req.add_header("Content-Type", "application/json")
        with urllib.request.urlopen(req, timeout=10) as r:
            code, data = r.status, json.loads(r.read())
    finally:
        server.shutdown()
        server.server_close()
    assert code == 200 and data["restarted"] == want
