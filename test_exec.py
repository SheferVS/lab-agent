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


@unittest.skipUnless(sys.platform == "win32", "команды станции — Windows")
class ExecApprovalTest(unittest.TestCase):
    """#4570: без разрешения сервера команда не запускается. Разрешение одноразовое и привязано к тексту."""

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


if __name__ == "__main__":
    unittest.main()
