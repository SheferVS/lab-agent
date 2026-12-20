"""Занятость станции для переключения версий Recovery Lab — только живая работа (задача 4879).

Было: любая папка дела с отметкой `running` держала переключение навсегда. На LAB-VLAD 03–05.12.2026
K46691 (последняя запись 20.11 12:18:33Z) и K46749 (30.11 16:59:00Z) держали каждую выкатку при живом
исполнителе с `jobs_running: []`. Граница ТЗ 4688 при этом остаётся: дело, которое исполнитель реально
ведёт, держит переключение даже тогда, когда его пульс «погас» на долгом чтении.
"""
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agent  # noqa: E402
import rlab  # noqa: E402
from test_rlab import make_zip, release_files  # noqa: E402

TOKEN = "b" * 40
HOUR = 3600


def ts(iso: str) -> float:
    return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture()
def station(tmp_path, monkeypatch):
    """Папка дел станции + чистые глобальные агента (CONFIG, LISTINGS, RLAB)."""
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    was = dict(agent.CONFIG)
    agent.CONFIG.clear()
    agent.CONFIG.update(token=TOKEN, jobs_dir=str(jobs), data_roots=str(tmp_path),
                        hands_dir=str(tmp_path / "hands"))
    monkeypatch.setattr(agent, "LISTINGS", None)
    monkeypatch.setattr(agent, "RLAB", None)
    yield jobs
    agent.CONFIG.clear()
    agent.CONFIG.update(was)


def job(jobs: Path, job_id: str, state: str | None, wrote_at: float | None = None, cancel=False):
    """Папка дела, как её оставляет исполнитель: job.json (агент), state.json и events.jsonl (исполнитель)."""
    d = jobs / job_id
    d.mkdir()
    (d / "job.json").write_text(json.dumps({"job_id": job_id, "order_ref": job_id[1:]}), encoding="utf-8")
    if state is not None:
        (d / "state.json").write_text(json.dumps({"state": state}), encoding="utf-8")
        (d / "events.jsonl").write_text(json.dumps({"seq": 1, "kind": "step", "text": "читаю"}) + "\n",
                                        encoding="utf-8")
        for name in ("state.json", "events.jsonl"):
            os.utime(d / name, (wrote_at, wrote_at))
    if cancel:
        (d / "cancel").write_text("", encoding="utf-8")
    return d


def pulse(jobs: Path, at: float, running=(), poll=15.0, pid=2556):
    (jobs / "_runner.json").write_text(json.dumps({
        "version": "1.3", "pid": pid, "at": iso(at), "started_at": "2026-12-03T17:31:00Z",
        "poll_seconds": poll, "jobs_total": 6, "jobs_active": len(running), "jobs_running": list(running)}),
        encoding="utf-8")


# ── как было на LAB-VLAD ──

NOW_LAB_VLAD = ts("2026-12-05T05:56:58Z")


def lab_vlad(jobs: Path):
    """Папка дел LAB-VLAD по GET /jobs и /jobs/<id>/files 05.12.2026 05:56:58Z (снимок сессии 4879)."""
    job(jobs, "K46691", "running", ts("2026-11-20T12:18:33Z"))
    job(jobs, "K46749", "running", ts("2026-11-30T16:59:00Z"))
    for n in ("K46651", "K46700", "K46711", "K46768"):
        job(jobs, n, "waiting_selection", ts("2026-12-01T10:00:00Z"))
    pulse(jobs, NOW_LAB_VLAD - 10)          # alive: true, age_sec: 10, jobs_running: []


def test_зависшие_отметки_lab_vlad_переключение_не_держат(station, monkeypatch):
    lab_vlad(station)
    monkeypatch.setattr(agent, "runner_pid_alive", lambda *a, **k: pytest.fail("пульс свежий — pid не нужен"))
    load = agent.station_load(now=NOW_LAB_VLAD)
    assert load["busy"] == []
    assert len(load["stale"]) == 2
    assert load["stale"][0].startswith("задание K46691: застряло с 2026-11-20T12:18:33Z")
    assert load["stale"][1].startswith("задание K46749: застряло с 2026-11-30T16:59:00Z")
    assert all("переключение не держит" in s for s in load["stale"])
    assert "14 сут без записей исполнителя, в пульсе исполнителя его нет" in load["stale"][0]
    assert "4 сут без записей" in load["stale"][1]


def test_мёртвый_пульс_без_дел_pid_не_проверяется(station, monkeypatch):
    lab_vlad(station)
    pulse(station, NOW_LAB_VLAD - 3 * HOUR)
    monkeypatch.setattr(agent, "runner_pid_alive", lambda *a, **k: pytest.fail("в пульсе нет дел — pid не нужен"))
    assert agent.station_load(now=NOW_LAB_VLAD)["busy"] == []


def test_ожидание_выбора_клиента_не_занятость_и_не_зависание(station):
    job(station, "K1", "waiting_selection", time.time() - 30 * 24 * HOUR)
    job(station, "K2", "waiting_answer", time.time() - 60)
    assert agent.station_load() == {"busy": [], "watching": [], "stale": [], "restart": []}


# ── граница ТЗ 4688: живая работа держит ──

def test_свежая_отметка_держит(station):
    job(station, "K1", "running", time.time() - 10 * 60)
    pulse(station, time.time() - 5)
    load = agent.station_load()
    assert load["stale"] == []
    assert load["busy"] == ["задание K1 в работе (running, исполнитель писал 10 мин назад)"]


@pytest.mark.parametrize("state", ["extracting", "cancel_requested"])
def test_извлечение_и_отмена_в_ходу_держат(station, state):
    job(station, "K1", state, time.time() - 60)
    assert agent.station_load()["busy"] == [f"задание K1 в работе ({state}, исполнитель писал 1 мин назад)"]


def test_дело_из_пульса_держит_когда_пульс_погас_а_процесс_жив(station, monkeypatch):
    """Долгое чтение: station/runner.py пульс во время дела не обновляет (spawn_and_watch), событий по
    делу нет часами — держит процесс исполнителя."""
    now = time.time()
    job(station, "K1", "running", now - 5 * HOUR)
    pulse(station, now - 5 * HOUR, running=["K1"], poll=30)
    seen = []
    monkeypatch.setattr(agent, "runner_pid_alive", lambda pid, born: seen.append((pid, born)) or True)
    load = agent.station_load(now=now)
    assert seen == [(2556, pytest.approx(now - 5 * HOUR, abs=1))], "время пульса — защита от чужого pid"
    assert load["stale"] == []
    assert load["busy"] == [f"исполнитель ведёт задание K1 (пульс {5 * HOUR} с назад, но процесс 2556 жив)"]


def test_дело_из_пульса_держит_при_свежем_пульсе(station):
    pulse(station, time.time() - 3, running=[{"job_id": "K9"}])
    assert agent.station_load()["busy"] == ["исполнитель ведёт задание K9 (пульс 3 с назад)"]


def test_исполнитель_1_3_число_дел_без_имён_держит(station):
    pulse(station, time.time() - 3)
    data = json.loads((station / "_runner.json").read_text(encoding="utf-8"))
    data.update(jobs_active=1, jobs_running=[])
    (station / "_runner.json").write_text(json.dumps(data), encoding="utf-8")
    assert agent.station_load()["busy"] == ["исполнитель 1.3 ведёт дел: 1 (jobs_active, пульс 3 с назад)"]


def test_jobs_running_не_список_не_разбирается_по_буквам(station):
    pulse(station, time.time() - 3)
    data = json.loads((station / "_runner.json").read_text(encoding="utf-8"))
    data.update(jobs_running="K1")
    (station / "_runner.json").write_text(json.dumps(data), encoding="utf-8")
    assert agent.station_load() == {"busy": [], "watching": [], "stale": [], "restart": []}


def test_файл_исполнителя_занят_записью_значит_пишут_сейчас(station, monkeypatch):
    """stat() подменяемого файла не прошёл — не 500 в GET /rlab, а «пишут прямо сейчас»."""
    job(station, "K1", "running", time.time() - 5 * HOUR)
    real = Path.stat

    def stat(self, *a, **k):
        if self.name == "events.jsonl":
            raise PermissionError(13, "файл занят")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "stat", stat)
    assert agent.station_load()["busy"] == ["задание K1 в работе (running, исполнитель писал 0 мин назад)"]


def test_дело_из_пульса_мёртвого_исполнителя_по_отметке(station, monkeypatch):
    """Исполнитель убит посреди дела: в пульсе навсегда `jobs_running: [K1]` — это не работа."""
    now = time.time()
    job(station, "K1", "running", now - 5 * HOUR)
    pulse(station, now - 5 * HOUR, running=["K1"])
    monkeypatch.setattr(agent, "runner_pid_alive", lambda pid, born: False)
    load = agent.station_load(now=now)
    assert load["busy"] == []
    assert load["stale"] and load["stale"][0].startswith("задание K1: застряло с ")
    assert "5 ч без записей исполнителя, исполнитель, который его вёл (pid 2556), не работает" in load["stale"][0]


def test_без_исполнителя_свежая_отметка_всё_равно_держит(station):
    """Пульса нет вовсе, а по делу пишут (дело ведёт кто-то другой) — работа."""
    job(station, "K1", "running", time.time() - 5)
    assert agent.station_load()["busy"][0].startswith("задание K1 в работе")


def test_отмена_невзятого_дела_не_держит(station):
    job(station, "K1", None, cancel=True)          # queued + cancel = cancel_requested, исполнитель не трогал
    load = agent.station_load()
    assert load["busy"] == []
    assert load["stale"] == ["задание K1: отметка cancel_requested, а исполнитель по нему ничего не писал — "
                             "переключение не держит"]


def test_граница_зависания_настраивается(station):
    job(station, "K1", "running", time.time() - 5 * HOUR)
    assert agent.station_load()["busy"] == []
    agent.CONFIG["busy_stale_min"] = "600"
    assert agent.station_load()["busy"][0].startswith("задание K1 в работе")
    agent.CONFIG["busy_stale_min"] = "ерунда"
    assert agent.station_load()["busy"] == [], "кривое значение — граница по умолчанию (2 ч)"


def test_идущий_листинг_держит(station, monkeypatch):
    class Listings:
        def list(self):
            return [{"id": "45559-20261202", "running": True}, {"id": "old", "running": False}]
    monkeypatch.setattr(agent, "LISTINGS", Listings())
    assert agent.station_busy() == ["идёт листинг 45559-20261202"]


def test_без_папки_дел_только_листинги(station):
    agent.CONFIG["jobs_dir"] = ""
    assert agent.station_load() == {"busy": [], "watching": [], "stale": [], "restart": []}


# ── проверка процесса исполнителя — по-настоящему, через Windows ──

def test_pid_свой_процесс_жив():
    assert agent.runner_pid_alive(os.getpid()) is True
    assert agent.runner_pid_alive(str(os.getpid()), born_before=time.time()) is True


def test_pid_создан_после_пульса_это_не_исполнитель():
    """Номер умершего исполнителя достался другой программе: она создана позже записи пульса."""
    assert agent.runner_pid_alive(os.getpid(), born_before=time.time() - 30 * 24 * HOUR) is False


def test_pid_завершившегося_процесса_мёртв():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    assert agent.runner_pid_alive(p.pid) is False


@pytest.mark.parametrize("pid", [None, "", "abc", 0, -4])
def test_pid_кривой(pid):
    assert agent.runner_pid_alive(pid) is False


# ── связка с переключением версий ──

def test_зависшие_отметки_не_держат_activate_а_живое_дело_держит(station, tmp_path):
    lab_vlad(station)
    pulse(station, time.time() - 5)
    rel = rlab.Releases(tmp_path / "rlab", busy_fn=agent.station_busy)
    for ref in ("1111aaaa", "2222bbbb"):
        _, err = rel.receive(ref, make_zip(release_files()))
        assert err is None, err
    for ref in ("1111aaaa", "2222bbbb"):
        st, err = rel.activate(ref)
        assert err is None and st["current"] == ref, "зависшие K46691/K46749 больше не держат без force"

    job(station, "K46800", "running", time.time() - 60)
    st, err = rel.rollback()
    assert st is None and "станция занята (задание K46800 в работе" in err and "откат после окончания" in err
    st, err = rel.activate("1111aaaa")
    assert st is None and "переключение после окончания" in err
    assert rel.current_ref() == "2222bbbb"


def test_get_rlab_отдаёт_занятость_и_зависшее_отдельно(station, tmp_path, monkeypatch):
    lab_vlad(station)
    pulse(station, time.time() - 5)
    job(station, "K46800", "running", time.time() - 60)
    monkeypatch.setattr(agent, "RLAB", rlab.Releases(tmp_path / "rlab", busy_fn=agent.station_busy))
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
    assert data["busy"] == ["задание K46800 в работе (running, исполнитель писал 1 мин назад)"]
    assert [s.split(":")[0] for s in data["stale"]] == ["задание K46691", "задание K46749"]


def test_post_activate_при_зависших_переключает_и_оставляет_след(station, tmp_path, monkeypatch, caplog):
    """Живой путь сервера: POST /rlab/activate без force при зависших K46691/K46749 — 200, в ответе
    `stale`, в журнале агента — чем были зависшие отметки (раньше здесь был 409 «станция занята»)."""
    lab_vlad(station)
    pulse(station, time.time() - 5)
    rel = rlab.Releases(tmp_path / "rlab", busy_fn=agent.station_busy)
    _, err = rel.receive("1111aaaa", make_zip(release_files()))
    assert err is None, err
    monkeypatch.setattr(agent, "RLAB", rel)
    server = ThreadingHTTPServer(("127.0.0.1", 0), agent.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}/rlab/activate", method="POST",
                                     data=json.dumps({"ref": "1111aaaa"}).encode("utf-8"))
        req.add_header("Authorization", f"Bearer {TOKEN}")
        req.add_header("Content-Type", "application/json")
        with caplog.at_level("WARNING", logger="lab_agent"):
            with urllib.request.urlopen(req, timeout=10) as r:
                code, data = r.status, json.loads(r.read())
    finally:
        server.shutdown()
        server.server_close()
    assert code == 200 and data["rlab"]["current"] == "1111aaaa"
    assert [s.split(":")[0] for s in data["stale"]] == ["задание K46691", "задание K46749"]
    assert any("переключение на 1111aaaa при зависших отметках" in r.getMessage() and "K46691" in r.getMessage()
               for r in caplog.records)
