"""/health, /rlab и корни данных — с пределом времени (9340, 9333): LAB-VLAD 26.12 и 31.12, LAB-2 31.12.2026.

Сервер — тот, что поднимает main() (`agent.make_server`), TLS настоящий; клиенты — обычные сокеты, а прохождение
обновлятора — настоящий `updater.health` по настоящему адресу (его предел — 5 с на попытку). Зависший корень
изображается блокировкой `Path.exists` / `Path.resolve` на имени `viset`: `test_control_the_hang_is_real` обязан
показать, что без обёртки вызов не возвращается, — иначе остальные зелёные ничего не доказывают.
"""
import json
import logging
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest

import agent
import updater as U
from test_accept_11466 import TOKEN, ask, cert, data, health, port, wait_for  # noqa: F401 — фикстуры и помощники

REAL_HEALTH = U.health
FROM_UPDATER = 5.0                     # столько ждёт обновлятор на одну попытку (updater.health)


@pytest.fixture(autouse=True)
def clean_caches():
    for d in (agent._CHECKS, agent._CHECK_LAST_GOOD, agent._CHECK_LOGGED, agent._ROOT_RESOLVED):
        d.clear()
    yield


@pytest.fixture
def hang(monkeypatch):
    """Корень `viset` отвечает через 120 с — пока тест не отпустит."""
    release = threading.Event()
    calls = {"exists": 0, "resolve": 0}
    real_exists, real_resolve = Path.exists, Path.resolve

    def exists(self, *a, **kw):
        if self.name == "viset" and hang_on["exists"]:
            calls["exists"] += 1
            release.wait(120)
        return real_exists(self, *a, **kw)

    def resolve(self, *a, **kw):
        if self.name == "viset" and hang_on["resolve"]:
            calls["resolve"] += 1
            release.wait(120)
        return real_resolve(self, *a, **kw)
    hang_on = {"exists": True, "resolve": False}
    monkeypatch.setattr(Path, "exists", exists)
    monkeypatch.setattr(Path, "resolve", resolve)
    yield SimpleNamespace(release=release, calls=calls, on=hang_on)
    release.set()


def two_roots(data):
    agent.CONFIG["data_roots"] = f"{data};{data.parent / 'viset'}"
    return str(data.parent / "viset")


def test_control_the_hang_is_real(data, hang):
    """Без обёртки проверка корня стоит (так и висел /health)."""
    two_roots(data)
    t = threading.Thread(target=agent.root_state, args=(data.parent / "viset",), daemon=True)
    t.start()
    t.join(1.0)
    assert t.is_alive() and hang.calls["exists"] == 1


def test_health_answers_in_time_when_a_root_hangs(port, data, hang, caplog):
    """LAB-2: M: не отвечает — /health отвечает за срок обновлятора, исправный корень виден, висящий — «не знаем»."""
    viset = two_roots(data)
    caplog.set_level(logging.INFO, logger="lab_agent")
    body, sec = health(port)
    assert sec < FROM_UPDATER and body["health_ms"] < FROM_UPDATER * 1000
    good, bad = body["roots"]
    assert good["exists"] is True
    assert bad["exists"] is None and bad["error"].startswith("не успел: корень") and "viset" in bad["error"]
    assert any(x.startswith("не успел: корень") and "viset" in x for x in body["late"])
    assert body["ok"] is True and body["version"] == agent.VERSION
    # в журнале — какая проверка и сколько ждала
    lines = [r.getMessage() for r in caplog.records if "не успела" in r.getMessage()]
    assert len(lines) == 1 and "exists:" in lines[0] and "viset" in lines[0] and "2.5 с" in lines[0], lines
    # висевшая проверка кончилась — вторая строка: сколько шла
    hang.release.set()
    assert wait_for(lambda: any("шла" in r.getMessage() and "viset" in r.getMessage() for r in caplog.records))


def test_hung_check_is_not_stacked_and_next_request_is_fast(port, data, hang):
    """Корень уже проверяется — второй поток к нему не заводим, ответ — сразу."""
    two_roots(data)
    first, _ = health(port)
    body, sec = health(port)
    assert sec < 1.0, sec
    assert hang.calls["exists"] == 1
    assert body["roots"][1]["exists"] is None


def test_resolve_hang_does_not_hold_tree_of_a_healthy_disk(port, data, hang):
    """/tree по исправному диску при висящем resolve соседнего корня: 200, в срок; второй раз — сразу."""
    hang.on.update(exists=False, resolve=True)
    two_roots(data)
    (data / "a.txt").write_text("x", encoding="utf-8")
    url = f"/tree?path={quote(str(data))}"
    code, body, sec = ask(port, url, timeout=FROM_UPDATER * 2)
    assert code == 200 and sec < FROM_UPDATER, (code, sec)
    assert "a.txt" in body.decode("utf-8")
    code2, _body2, sec2 = ask(port, url, timeout=FROM_UPDATER * 2)
    assert code2 == 200 and sec2 < 1.0, sec2
    assert hang.calls["resolve"] == 1
    body, sec = health(port)
    assert sec < FROM_UPDATER and body["roots"][1]["exists"] is None and body["roots"][0]["exists"] is True


def test_file_of_a_healthy_disk_is_served_while_a_root_hangs(port, data, hang):
    hang.on.update(exists=False, resolve=True)
    two_roots(data)
    (data / "a.txt").write_text("привет", encoding="utf-8")
    code, body, sec = ask(port, f"/file?path={quote(str(data / 'a.txt'))}", timeout=FROM_UPDATER * 2)
    assert code == 200 and body == "привет".encode("utf-8") and sec < FROM_UPDATER


def test_root_that_raises_winerror_87_on_resolve_is_unknown_not_a_crash(port, data, monkeypatch):
    real = Path.resolve

    def resolve(self, *a, **kw):
        if self.name == "bez_toma":
            raise OSError(22, "Параметр задан неверно", str(self), 87)
        return real(self, *a, **kw)
    monkeypatch.setattr(Path, "resolve", resolve)
    agent.CONFIG["data_roots"] = f"{data};{data.parent / 'bez_toma'}"
    body, sec = health(port)
    assert sec < 2.0 and [r["exists"] for r in body["roots"]] == [True, None]
    assert "Параметр задан неверно" in body["roots"][1]["error"]
    assert ask(port, f"/tree?path={quote(str(data))}")[0] == 200


def test_missing_roots_at_startup_are_split_into_absent_and_unknown(data, hang):
    two_roots(data)
    states = agent.roots_report(0.6)
    assert [s["exists"] for s in states] == [True, None]
    hang.on["exists"] = False
    hang.release.set()
    assert wait_for(lambda: [s["exists"] for s in agent.roots_report(0.6)] == [True, False])


def test_unknown_busy_is_not_free(port, data, monkeypatch):
    """restart_hold и exec_running: не успели — ответ «не знаем», а не пусто («свободна»)."""
    release = threading.Event()
    monkeypatch.setattr(agent, "restart_hold", lambda now=None: release.wait(120) or [])
    monkeypatch.setattr(agent, "exec_running", lambda now=None: release.wait(120) or [])
    try:
        body, sec = health(port)
    finally:
        release.set()
    assert sec < FROM_UPDATER
    assert body["restart_hold"] and body["restart_hold"][0].startswith("не успел: restart_hold")
    assert body["exec_running"] is None
    assert "не успел: restart_hold" in body["late"] and "не успел: exec_running" in body["late"]


def test_slow_check_gives_last_good_value_and_is_listed(port, data, monkeypatch):
    first, _ = health(port)
    assert first["late"] == [] and first["failed"] == [] and first["commit"] is not None
    release = threading.Event()
    monkeypatch.setattr(agent, "git_commit", lambda: release.wait(120) or "x")
    agent._CHECK_LAST_GOOD["health:commit"] = "abc123"
    try:
        body, sec = health(port)
    finally:
        release.set()
    assert body["commit"] == "abc123" and "не успел: commit" in body["late"]


def test_failed_check_is_listed_not_a_500(port, data, monkeypatch):
    def boom():
        raise RuntimeError("реестр не читается")
    monkeypatch.setattr(agent, "station_who", boom)
    body, _ = health(port)
    assert body["ok"] is True and any("station_who" in x or "who" in x for x in body["failed"])


def test_bins_lock_held_by_a_hung_refresh_returns_the_previous_list(monkeypatch):
    monkeypatch.setattr(agent, "PC3000_BINS_LOCK_WAIT", 0.2)
    agent._PC3000_BINS.update(at=None, bins=[Path("C:/prev")])
    holder = threading.Event()
    agent._PC3000_BINS_LOCK.acquire()
    try:
        t0 = time.monotonic()
        assert agent.pc3000_read_bins() == [Path("C:/prev")]
        assert time.monotonic() - t0 < 1.0
    finally:
        agent._PC3000_BINS_LOCK.release()
        holder.set()


def test_rlab_busy_is_unknown_when_load_hangs(monkeypatch):
    release = threading.Event()
    rlab = SimpleNamespace(status=lambda: {"current": "r1"})
    monkeypatch.setattr(agent, "RLAB", rlab)
    monkeypatch.setattr(agent, "station_load", lambda *a, **kw: release.wait(120) or {"busy": [], "stale": [],
                                                                                      "watching": []})
    try:
        t0 = time.monotonic()
        out = agent.build_rlab(deadline=1.0)
        sec = time.monotonic() - t0
    finally:
        release.set()
    assert sec < 3.0
    assert out["current"] == "r1"
    assert out["busy"] and out["busy"][0].startswith("не успел: load")
    assert out["late"] == ["не успел: load"]


def test_rlab_route_uses_the_bounded_answer(port, data, monkeypatch):
    rlab = SimpleNamespace(status=lambda: {"current": "r1"})
    monkeypatch.setattr(agent, "RLAB", rlab)
    code, body, _ = ask(port, "/rlab")
    out = json.loads(body)
    assert code == 200 and out["current"] == "r1" and out["late"] == [] and "busy" in out


# ── весь проход обновлятора: настоящий /health по настоящему адресу ──

def _pass_setup(tmp_path, monkeypatch, port):
    from test_updater import _setup
    new, restarts = _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(U, "health", REAL_HEALTH)
    monkeypatch.setattr(agent, "git_commit", lambda: new[:12])        # агент «поднялся новой версией»
    return new, restarts, {"port": port, "token": TOKEN}


def test_updater_pass_old_to_new_with_a_hanging_root(port, data, hang, tmp_path, monkeypatch):
    """До и после установки обновлятор спрашивает /health: висящий корень не должен ни задержать, ни откатить."""
    two_roots(data)
    new, restarts, cfg = _pass_setup(tmp_path, monkeypatch, port)
    t0 = time.monotonic()
    msg = U.run_once(cfg, {"repo": "r", "agent_task": "lab_agent"})
    assert "установлена" in msg, msg
    assert time.monotonic() - t0 < 2 * FROM_UPDATER + 1
    assert restarts == ["lab_agent", ""]


def test_updater_defers_when_busy_is_unknown(port, data, tmp_path, monkeypatch):
    """Не успели узнать, занята ли станция, — обновлятор откладывает установку, а не ставит вслепую."""
    release = threading.Event()
    monkeypatch.setattr(agent, "restart_hold", lambda now=None: release.wait(120) or [])
    new, restarts, cfg = _pass_setup(tmp_path, monkeypatch, port)
    try:
        msg = U.run_once(cfg, {"repo": "r", "agent_task": "lab_agent"})
    finally:
        release.set()
    assert "отложена" in msg and "не успел: restart_hold" in msg, msg
    assert restarts == []
