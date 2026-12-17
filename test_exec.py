"""Запуск команд агентом (1.6, #4279): включается только строкой exec = on, вывод доходит в обеих оболочках,
таймаут убивает дерево процессов. Только Windows (cmd, powershell, taskkill).

Разрешение сервера у /exec (#4570, вернулось в 1.9 — в этот репозиторий код станции перенесли без него, и
боевая LAB-2 на 1.7.1 выполняла команды без нажатия Виктора): проверяется последствием — команда дописывает
строку в файл, поэтому «не выполнилось» видно на диске, а не в тексте ответа."""
import json
import sys
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).parent))
import agent  # noqa: E402
from test_hands import TOKEN, server_approval  # noqa: E402  (подпись сервера — одна на оба набора тестов)


@unittest.skipUnless(sys.platform == "win32", "команды станции — Windows")
class ExecTest(unittest.TestCase):
    def tearDown(self):
        agent.CONFIG.pop("exec", None)

    def test_off_by_default(self):
        agent.CONFIG.pop("exec", None)
        self.assertFalse(agent.exec_enabled())
        for v in ("on", "true", "1", "YES"):
            agent.CONFIG["exec"] = v
            self.assertTrue(agent.exec_enabled(), v)
        agent.CONFIG["exec"] = "off"
        self.assertFalse(agent.exec_enabled())

    def test_cmd_output_and_code(self):
        r = agent.run_command("echo привет& exit /b 3", shell="cmd", timeout=30)
        self.assertEqual(r["exit_code"], 3)
        self.assertIn("привет", r["stdout"])
        self.assertFalse(r["timed_out"])

    def test_powershell_quotes_and_unicode(self):
        r = agent.run_command('Write-Output "диск ""C"" свободно"; exit 0', shell="powershell", timeout=60)
        self.assertEqual(r["exit_code"], 0, r["stderr"])
        self.assertIn('диск "C" свободно', r["stdout"])

    def test_timeout_kills(self):
        t0 = time.monotonic()
        r = agent.run_command("ping -n 30 127.0.0.1 >nul", shell="cmd", timeout=2)
        self.assertTrue(r["timed_out"])
        self.assertLess(time.monotonic() - t0, 20)


class ExecServerCase(unittest.TestCase):
    """Агент на свободном порту с exec = on — общий для проверок разрешения (#4570) и итога по номеру (#6943)."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "data").mkdir()
        self.mark = root / "ran.txt"
        agent.CONFIG.clear()
        agent.CONFIG.update(token=TOKEN, data_roots=str(root / "data"), exec="on",
                            _config_path=str(root / "agent.ini"))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), agent.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        agent.CONFIG.clear()
        self.tmp.cleanup()

    def post(self, body):
        req = urllib.request.Request(self.base + "/exec", data=json.dumps(body).encode("utf-8"), method="POST")
        req.add_header("Authorization", f"Bearer {TOKEN}")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def ran(self):
        if not self.mark.exists():
            return 0
        return len([x for x in self.mark.read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()])

    @property
    def cmd(self):
        return f'echo ran>> "{self.mark}"'


@unittest.skipUnless(sys.platform == "win32", "команды станции — Windows")
class ExecApprovalTest(ExecServerCase):
    """#4570: без разрешения сервера команда не запускается. Разрешение одноразовое и привязано к тексту."""

    def test_without_approval_403_and_nothing_ran(self):
        code, body = self.post({"cmd": self.cmd, "shell": "cmd", "timeout": 20})
        self.assertEqual(code, 403, body)
        self.assertTrue(body.get("need_approval"))
        self.assertEqual(self.ran(), 0, "команда без разрешения выполнилась — этого и боялись")

    def test_approval_runs_once_and_replay_403(self):
        appr = server_approval(self.cmd, "cmd", None, by="Виктор (TG)", request_id=1)
        code, body = self.post({"cmd": self.cmd, "shell": "cmd", "timeout": 20, "approval": appr})
        self.assertEqual(code, 200, body)
        self.assertEqual(self.ran(), 1)

        code2, body2 = self.post({"cmd": self.cmd, "shell": "cmd", "timeout": 20, "approval": appr})
        self.assertEqual(code2, 403, body2)
        self.assertEqual(self.ran(), 1, "повтор того же разрешения выполнил команду второй раз")

    def test_tampered_cmd_rejected(self):
        appr = server_approval("echo безобидное", "cmd", None, by="Виктор (TG)", request_id=2)
        code, body = self.post({"cmd": self.cmd, "shell": "cmd", "timeout": 20, "approval": appr})
        self.assertEqual(code, 403, body)
        self.assertIn("другую команду", body["error"])
        self.assertEqual(self.ran(), 0)


@unittest.skipUnless(sys.platform == "win32", "команды станции — Windows")
class ExecResultTest(ExecServerCase):
    """1.17 (#6943): итог команды по номеру разрешения — по факту станции, а не по ответу на соединении (№129:
    команда кончилась за 24 мин, ответ не дошёл, сервер записал «могла успеть выполниться»)."""

    def get(self, path):
        req = urllib.request.Request(self.base + path)
        req.add_header("Authorization", f"Bearer {TOKEN}")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def wait_done(self, nonce, limit=30.0):
        t0 = time.monotonic()
        while time.monotonic() - t0 < limit:
            code, rec = self.get(f"/exec/{nonce}")
            if code == 200 and rec.get("state") != "running":
                return rec
            time.sleep(0.3)
        self.fail(f"итог {nonce} не пришёл за {limit} с")

    def test_sync_result_is_kept_by_nonce(self):
        cmd = f'echo ran>> "{self.mark}"& echo готово& exit /b 4'
        appr = server_approval(cmd, "cmd", None, by="Виктор (TG)", request_id=129)
        code, body = self.post({"cmd": cmd, "shell": "cmd", "timeout": 20, "approval": appr})
        self.assertEqual(code, 200, body)
        self.assertEqual(body["exit_code"], 4)
        self.assertEqual(body["nonce"], appr["nonce"])
        # Ответ мог потеряться по дороге — тот же итог лежит на станции и отдаётся по номеру.
        code, rec = self.get(f"/exec/{appr['nonce']}")
        self.assertEqual(code, 200, rec)
        self.assertEqual(rec["state"], "done")
        self.assertEqual(rec["exit_code"], 4)
        self.assertIn("готово", rec["stdout"])
        self.assertEqual(rec["request_id"], "129")
        self.assertEqual(rec["mode"], "sync")
        self.assertTrue(rec["started"] and rec["finished"])

    def test_async_answers_at_once_and_runs_once(self):
        cmd = f'ping -n 4 127.0.0.1 >nul& echo ran>> "{self.mark}"& echo конец'
        appr = server_approval(cmd, "cmd", None, by="Виктор (TG)", request_id=7)
        t0 = time.monotonic()
        code, body = self.post({"cmd": cmd, "shell": "cmd", "timeout": 60, "approval": appr, "async": True})
        took = time.monotonic() - t0
        self.assertEqual(code, 202, body)
        self.assertLess(took, 2.5, "ответ «принято» ждал конца команды — соединение опять висит")
        self.assertEqual((body["state"], body["nonce"]), ("running", appr["nonce"]))
        code, rec = self.get(f"/exec/{appr['nonce']}")
        self.assertEqual((code, rec["state"]), (200, "running"), rec)
        self.assertEqual(self.ran(), 0)
        rec = self.wait_done(appr["nonce"])
        self.assertEqual(rec["state"], "done", rec)
        self.assertEqual(rec["exit_code"], 0)
        self.assertIn("конец", rec["stdout"])
        self.assertEqual(rec["mode"], "async")
        self.assertEqual(self.ran(), 1)
        # Тот же номер второй раз — отказ, как у обычной команды.
        code, body = self.post({"cmd": cmd, "shell": "cmd", "timeout": 60, "approval": appr, "async": True})
        self.assertEqual(code, 403, body)
        time.sleep(4)
        self.assertEqual(self.ran(), 1, "повтор того же разрешения выполнил команду второй раз")

    def test_async_limit_is_not_an_hour(self):
        cmd = "exit /b 0"
        appr = server_approval(cmd, "cmd", None, by="Виктор (TG)", request_id=8)
        code, body = self.post({"cmd": cmd, "shell": "cmd", "timeout": 10 ** 6, "approval": appr, "async": True})
        self.assertEqual(code, 202, body)
        self.assertEqual(body["timeout"], agent.EXEC_ASYNC_MAX_TIMEOUT)
        self.assertGreater(agent.EXEC_ASYNC_MAX_TIMEOUT, agent.EXEC_MAX_TIMEOUT)
        self.wait_done(appr["nonce"])
        appr2 = server_approval(cmd, "cmd", None, by="Виктор (TG)", request_id=9)
        code, body = self.post({"cmd": cmd, "shell": "cmd", "timeout": 10 ** 6, "approval": appr2})
        self.assertEqual(code, 200, body)
        self.assertEqual(self.get(f"/exec/{appr2['nonce']}")[1]["timeout"], agent.EXEC_MAX_TIMEOUT)

    def test_unknown_nonce_says_whether_station_took_it(self):
        code, body = self.get("/exec/neverseen123")
        self.assertEqual(code, 404, body)
        self.assertEqual((body["state"], body["nonce_used"]), ("not_received", False))
        # Номер принят (агент до 1.17 итог не писал), а итога нет — «неизвестно», не «не выполнялась».
        self.assertTrue(agent.exec_use_nonce("acceptedbefore117"))
        code, body = self.get("/exec/acceptedbefore117")
        self.assertEqual(code, 404, body)
        self.assertEqual((body["state"], body["nonce_used"]), ("unknown", True))

    def test_bad_nonce_400(self):
        self.assertEqual(self.get("/exec/x")[0], 400)
        self.assertEqual(self.get("/exec/..%5Cagent")[0], 400)

    def test_running_from_previous_agent_is_lost(self):
        import os
        agent.exec_result_write("oldagentnonce1", {"nonce": "oldagentnonce1", "state": "running",
                                                   "agent_pid": os.getpid() + 100000})
        code, rec = self.get("/exec/oldagentnonce1")
        self.assertEqual(code, 200, rec)
        self.assertEqual(rec["state"], "lost")
        self.assertIn("перезапускался", rec["error"])

    def test_exec_off_hides_results(self):
        agent.exec_result_write("hiddennonce12", {"nonce": "hiddennonce12", "state": "done"})
        agent.CONFIG["exec"] = "off"
        self.assertEqual(self.get("/exec/hiddennonce12")[0], 404)

    def test_prune_keeps_fresh(self):
        import os
        agent.exec_result_write("freshnonce123", {"state": "done"})
        agent.exec_result_write("stalenonce123", {"state": "done"})
        old = time.time() - agent.EXEC_RESULTS_KEEP_SEC - 60
        os.utime(agent.exec_result_path("stalenonce123"), (old, old))
        self.assertEqual(agent.exec_results_prune(), 1)
        self.assertTrue(agent.exec_result_path("freshnonce123").exists())
        self.assertFalse(agent.exec_result_path("stalenonce123").exists())


class KeepaliveTest(unittest.TestCase):
    def test_keepalive_on_socket(self):
        import socket
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            self.assertTrue(agent.tcp_keepalive(s))
            self.assertEqual(s.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE), 1)
        finally:
            s.close()

    def test_bad_socket_does_not_raise(self):
        self.assertFalse(agent.tcp_keepalive(object()))


if __name__ == "__main__":
    unittest.main()
