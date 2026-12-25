"""Долгая команда сервера не обрывается перезапуском самого агента (1.20, задача 7262).

17.12.2026 по К46768 заявки №129, №140, №141 (выгрузка, листинг) упали на часовом пределе ворот, и каждую
пришлось просить заново новым «да» Виктора. С 1.17 команда идёт фоном до 12 ч, а сервер опрашивает итог по номеру
(ворота — #7103), но обновлятор агента перезапускал его сразу, не спрашивая, и «занята» идущих команд не видела.
Проверяется последствием: обновлятор при занятом агенте НЕ перезапускает его и НЕ ставит файлы (их видно на диске),
а агент посреди команды называет её в «занята», `/health` и ходе итога — и перестаёт, когда она кончилась.
"""
import json
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agent  # noqa: E402
import updater as U  # noqa: E402
from test_hands import TOKEN, server_approval  # noqa: E402
from test_updater import _setup  # noqa: E402


# ── агент: идущая команда видна ──

@unittest.skipUnless(sys.platform == "win32", "команды станции — Windows")
class RunningExecTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "data").mkdir()
        agent.CONFIG.clear()
        agent.CONFIG.update(token=TOKEN, data_roots=str(root / "data"), exec="on",
                            _config_path=str(root / "agent.ini"), hands_dir=str(root / "hands"))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), agent.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        agent.CONFIG.clear()
        self.tmp.cleanup()

    def call(self, path, body=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method="POST" if body is not None else "GET")
        req.add_header("Authorization", f"Bearer {TOKEN}")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_async_command_holds_busy_health_and_shows_progress(self):
        cmd = "ping -n 5 127.0.0.1 >nul& echo конец"
        appr = server_approval(cmd, "cmd", None, by="Виктор (TG)", request_id=129)
        code, body = self.call("/exec", {"cmd": cmd, "shell": "cmd", "timeout": 7200, "approval": appr,
                                         "async": True})
        self.assertEqual(code, 202, body)
        nonce = appr["nonce"]

        code, h = self.call("/health")
        self.assertEqual(code, 200, h)
        self.assertEqual([it["nonce"] for it in h["exec_running"]], [nonce])
        self.assertEqual((h["exec_running"][0]["request_id"], h["exec_running"][0]["mode"]), ("129", "async"))
        self.assertTrue(h["restart_hold"] and "заявка 129" in h["restart_hold"][0], h["restart_hold"])
        busy = agent.station_busy()
        self.assertTrue(any("идёт команда сервера (заявка 129, async)" in b for b in busy), busy)
        self.assertIn("из 120", next(b for b in busy if "заявка 129" in b))       # 7200 с = 120 мин

        code, rec = self.call(f"/exec/{nonce}")
        self.assertEqual((code, rec["state"]), (200, "running"), rec)
        self.assertGreaterEqual(rec["running_sec"], 0)
        deadline = datetime.fromisoformat(rec["deadline"])
        started = datetime.fromisoformat(rec["started"])
        self.assertAlmostEqual((deadline - started).total_seconds(), 7200, delta=2)

        t0 = time.monotonic()
        while time.monotonic() - t0 < 30:
            code, rec = self.call(f"/exec/{nonce}")
            if rec.get("state") != "running":
                break
            time.sleep(0.3)
        self.assertEqual(rec["state"], "done", rec)
        self.assertNotIn("running_sec", rec)                         # ход — только у идущей
        code, h = self.call("/health")
        self.assertEqual((h["exec_running"], h["restart_hold"]), ([], []))
        self.assertFalse(any("команда сервера" in b for b in agent.station_busy()))

    def test_failed_start_does_not_stick_in_running(self):
        appr = {"nonce": "brokenstart123", "request_id": 5}
        real = agent.run_command
        agent.run_command = lambda *a, **k: (_ for _ in ()).throw(OSError("нет такой оболочки"))
        try:
            rec = agent.exec_run_recorded(appr, "x", "cmd", None, 60, "sync")
        finally:
            agent.run_command = real
        self.assertEqual(rec["state"], "failed")
        self.assertEqual(agent.exec_running(), [])
        self.assertEqual(agent.restart_hold(), [])


# ── обновлятор: занятый агент не перезапускается ──

def _hold(monkeypatch, answers):
    """`/health` агента по очереди: dict — ответ, Exception — не ответил."""
    calls = []

    def health(cfg, wait=60):
        calls.append(wait)
        a = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(U, "health", health)
    return calls


BUSY = {"ok": True, "version": "1.20", "commit": "a" * 12,
        "restart_hold": ["идёт команда сервера (заявка 129, async) 40 мин из 720, предел до 2026-12-17T16:25:03+00:00"]}


def test_busy_agent_postpones_install_without_download(tmp_path, monkeypatch):
    new, restarts = _setup(tmp_path, monkeypatch)
    _hold(monkeypatch, [BUSY])
    fetched = []
    monkeypatch.setattr(U, "fetch_release", lambda repo, sha: fetched.append(sha) or {"agent.py": b"V = 1\n"})
    msg = U.run_once({"port": 1, "token": "x"}, {"repo": "r", "agent_task": "lab_agent"})
    assert "отложена" in msg and "заявка 129" in msg
    assert restarts == [] and fetched == []
    assert "1.2" in (tmp_path / "agent.py").read_text() and (tmp_path / "REVISION").read_text() == "a" * 40
    st = U.load_state()
    assert st["held"]["sha"] == new and "заявка 129" in st["held"]["why"][0]
    assert new not in st.get("bad", [])


def test_install_after_command_finished(tmp_path, monkeypatch):
    new, restarts = _setup(tmp_path, monkeypatch)
    _hold(monkeypatch, [BUSY])
    assert "отложена" in U.run_once({"port": 1, "token": "x"}, {"repo": "r", "agent_task": "lab_agent"})
    since = U.load_state()["held"]["since"]
    assert "отложена" in U.run_once({"port": 1, "token": "x"}, {"repo": "r", "agent_task": "lab_agent"})
    assert U.load_state()["held"]["since"] == since                   # отсчёт — от первой отсрочки этой версии
    _hold(monkeypatch, [{"ok": True, "restart_hold": []}, {"ok": True, "version": "1.3", "commit": new[:12]}])
    msg = U.run_once({"port": 1, "token": "x"}, {"repo": "r", "agent_task": "lab_agent"})
    assert "установлена 1.3" in msg and restarts == ["lab_agent", ""]
    assert "held" not in U.load_state()


def test_hold_longer_than_limit_installs_anyway(tmp_path, monkeypatch):
    new, restarts = _setup(tmp_path, monkeypatch)
    old = (datetime.now(timezone.utc) - timedelta(seconds=U.UPDATE_HOLD_MAX_SEC + 60)).isoformat(timespec="seconds")
    (tmp_path / "updater_state.json").write_text(json.dumps({"held": {"sha": new, "since": old, "why": ["x"]}}),
                                                 encoding="utf-8")
    _hold(monkeypatch, [BUSY, {"ok": True, "version": "1.3", "commit": new[:12]}])
    msg = U.run_once({"port": 1, "token": "x"}, {"repo": "r", "agent_task": "lab_agent"})
    assert "установлена" in msg and restarts == ["lab_agent", ""]


def test_hold_of_other_version_does_not_count(tmp_path, monkeypatch):
    """Отсрочка прошлой версии не съедает срок новой: отсчёт заново."""
    new, restarts = _setup(tmp_path, monkeypatch)
    old = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat(timespec="seconds")
    (tmp_path / "updater_state.json").write_text(json.dumps({"held": {"sha": "c" * 40, "since": old}}),
                                                 encoding="utf-8")
    _hold(monkeypatch, [BUSY])
    assert "отложена (0 мин)" in U.run_once({"port": 1, "token": "x"}, {"repo": "r"})
    assert restarts == []


def test_silent_or_old_agent_does_not_hold(tmp_path, monkeypatch):
    """Агент не ответил — перезапуск и есть лечение; агент до 1.20 поля не знает — ставим как раньше."""
    new, restarts = _setup(tmp_path, monkeypatch)
    calls = _hold(monkeypatch, [RuntimeError("агент не ответил"), {"ok": True, "version": "1.3", "commit": new[:12]}])
    assert "установлена" in U.run_once({"port": 1, "token": "x"}, {"repo": "r", "agent_task": "lab_agent"})
    assert calls[0] == 10                                            # перед установкой ждём коротко, не минуту
    new2 = "d" * 40
    (tmp_path / "REVISION").write_text("a" * 40, encoding="utf-8")
    monkeypatch.setattr(U, "remote_sha", lambda repo, br: new2)
    _hold(monkeypatch, [{"ok": True, "version": "1.19", "commit": "x"}, {"ok": True, "version": "1.3",
                                                                        "commit": new2[:12]}])
    assert "установлена" in U.run_once({"port": 1, "token": "x"}, {"repo": "r", "agent_task": "lab_agent"})


def test_check_only_does_not_ask_agent(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    calls = _hold(monkeypatch, [BUSY])
    assert "есть новая версия" in U.run_once({"port": 1, "token": "x"}, {"repo": "r"}, check_only=True)
    assert calls == []


def test_listing_and_hands_hold_restart(tmp_path, monkeypatch):
    """Листинг, запущенный агентом, и нажатие рук тоже держат перезапуск; кончились — не держат."""
    class Listings:
        running = True

        def list(self):
            return [{"id": "L7", "running": self.running}]
    lst = Listings()
    monkeypatch.setattr(agent, "LISTINGS", lst)
    monkeypatch.setitem(agent.CONFIG, "hands_dir", str(tmp_path))
    assert agent.restart_hold() == ["идёт листинг L7"]
    lst.running = False
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    (tmp_path / agent.HANDS_STATE_FILE).write_text(json.dumps({"сейчас": {"id": 5, "действие": "x", "с": now}}),
                                                   encoding="utf-8")
    hold = agent.restart_hold()
    assert len(hold) == 1 and "руки выполняют заявка рукам 5" in hold[0]


def test_broken_hold_mark_restarts_count(tmp_path, monkeypatch):
    new, restarts = _setup(tmp_path, monkeypatch)
    (tmp_path / "updater_state.json").write_text(json.dumps({"held": {"sha": new, "since": "вчера"}}),
                                                 encoding="utf-8")
    _hold(monkeypatch, [BUSY])
    assert "отложена (0 мин)" in U.run_once({"port": 1, "token": "x"}, {"repo": "r"})
    assert U.load_state()["held"]["since"] != "вчера"
