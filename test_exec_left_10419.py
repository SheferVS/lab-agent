"""Команда кончилась, а процесс, который она запустила, работает (1.21, задачи 10419 и 7863).

28.12.2026 заявка №1071 (К46975): PowerShell запустил две очереди чтения через `Start-Process
-RedirectStandardOutput` и через 75 с вышел, а «идёт команда» висела 24 минуты — агент ждал закрытия вывода,
который унаследовал потомок. Без перенаправления заявка закрывалась, но процесса не видел никто (К46647, 19.12:
выкатка посреди чтения диска). Проверяется последствием на настоящих процессах Windows: через сколько пришёл итог,
жив ли потомок, что отвечает станция на «занята» — и что она свободна, когда он кончился.
"""
import json
import os
import subprocess
import sys
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agent  # noqa: E402
import listings  # noqa: E402
from test_hands import TOKEN, server_approval  # noqa: E402

PY = sys.executable


def alive(pid: int) -> bool:
    return agent.runner_pid_alive(pid)


def kill(pid: int) -> None:
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=30)


def wait_for(what, sec: float = 10):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        got = what()
        if got:
            return got
        time.sleep(0.1)
    return what()


@unittest.skipUnless(sys.platform == "win32", "команды станции — Windows")
class LeftTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        (self.root / "data").mkdir()
        agent.CONFIG.clear()
        agent.CONFIG.update(token=TOKEN, data_roots=str(self.root / "data"), exec="on",
                            _config_path=str(self.root / "agent.ini"), hands_dir=str(self.root / "hands"))
        self.child = self.root / "46975_run" / "sleeper.py"
        self.child.parent.mkdir()
        self.pidfile = self.root / "pid.txt"
        self.sleeper(60)

    def tearDown(self):
        for pid in self.pids():
            kill(pid)
        wait_for(lambda: not agent.exec_left(), 10)
        agent._EXEC_LEFT.clear()
        agent.CONFIG.clear()
        self.tmp.cleanup()

    def sleeper(self, sec: float, extra: str = "") -> None:
        """Потомок: пишет свой номер и спит — безвредный."""
        self.child.write_text(f"import os, sys, time\nopen(r'{self.pidfile}', 'a').write(f'{{os.getpid()}}\\n')\n"
                              f"{extra}\ntime.sleep({sec})\n", encoding="utf-8")

    def pids(self) -> list[int]:
        try:
            return [int(x) for x in self.pidfile.read_text().split()]
        except OSError:
            return []

    def start_process(self, redirect: bool, tail: str = "exit 0") -> str:
        out = (f" -RedirectStandardOutput '{self.root}\\o.txt' -RedirectStandardError '{self.root}\\e.txt'"
               if redirect else "")
        return (f"Start-Process '{PY}' -ArgumentList '\"{self.child}\"' -WindowStyle Hidden{out}; "
                f"while(!(Test-Path '{self.pidfile}')){{Start-Sleep -Milliseconds 100}}; 'запущено'; {tail}")

    def check_left(self, redirect: bool, tail: str, code: int):
        t0 = time.monotonic()
        r = agent.run_command(self.start_process(redirect, tail), shell="powershell", timeout=40,
                              owner={"nonce": "n" * 12, "request_id": 1071})
        took = time.monotonic() - t0
        self.assertLess(took, 15, "итог ждал потомка, а не программу")
        self.assertEqual((r["exit_code"], r["timed_out"], r["truncated"]), (code, False, False), r)
        self.assertIn("запущено", r["stdout"])
        pid = self.pids()[0]
        self.assertTrue(alive(pid), "потомка снимать нельзя: он читает диск клиента")
        self.assertEqual(r["left_pids"], [pid])
        self.assertIn("запущенный процесс остался работать", r["left"])
        self.assertIn(str(pid), r["left"])

        got = agent.exec_left()
        self.assertEqual([(g["request_id"], g["order"], [p["pid"] for p in g["procs"]], g["holds"]) for g in got],
                         [(1071, "46975", [pid], True)], got)
        self.assertIn("sleeper.py", got[0]["procs"][0]["program"])
        self.assertEqual(agent.exec_running(), [])
        for said in (agent.station_busy(), agent.restart_hold()):
            self.assertEqual(len(said), 1, said)
            self.assertIn(f"процесс {pid}", said[0])
            self.assertIn("заявкой 1071", said[0])
            self.assertNotIn("идёт команда", said[0])
        kill(pid)
        self.assertTrue(wait_for(lambda: not agent.exec_left(), 5), "процесс кончился — станция свободна сразу")
        self.assertEqual((agent.station_busy(), agent.restart_hold()), ([], []))

    def test_redirected_child_does_not_hold_result(self):
        self.check_left(True, "exit 0", 0)

    def test_plain_child_is_seen(self):
        """Без перенаправления итог приходил и раньше, а процесса не видел никто (7863)."""
        self.check_left(False, "exit 7", 7)

    def test_grandchild_of_dead_parent_is_seen(self):
        """Промежуточный процесс вышел — по родителям внука уже не найти, задание Windows его помнит."""
        cmd = f'start "" /b cmd /c start "" /b "{PY}" "{self.child}"'
        r = agent.run_command(cmd, shell="cmd", timeout=30)
        self.assertEqual((r["exit_code"], r["timed_out"]), (0, False), r)
        pid = wait_for(self.pids)[0]
        self.assertTrue(alive(pid))
        self.assertIn(pid, [p["pid"] for g in agent.exec_left() for p in g["procs"]])

    def test_child_keeps_writing_to_our_pipe(self):
        """Потомок пишет в унаследованную трубу и после итога: труба жива, он не падает."""
        done = self.root / "done.txt"
        self.sleeper(0, "for i in range(40):\n    print('x' * 20000, flush=True)\n    time.sleep(0.15)\n"
                        f"open(r'{done}', 'w').write('дописал')")
        r = agent.run_command(f'start "" /b "{PY}" "{self.child}"', shell="cmd", timeout=30)
        self.assertFalse(done.exists(), "потомок кончился раньше итога — проверять нечего")
        self.assertEqual(r["exit_code"], 0)
        self.assertIsNotNone(r["left"])
        self.assertTrue(wait_for(done.exists, 20), "потомок упал на записи в закрытую трубу")

    def test_no_child_no_words(self):
        r = agent.run_command("Write-Output ok", shell="powershell", timeout=30)
        self.assertEqual((r["exit_code"], r["left"], r["left_pids"]), (0, None, []))
        self.assertEqual((agent.exec_left(), agent.station_busy()), ([], []))

    def test_timeout_kills_program_with_children(self):
        t0 = time.monotonic()
        r = agent.run_command(self.start_process(True, "Start-Sleep 60"), shell="powershell", timeout=6)
        self.assertLess(time.monotonic() - t0, 25)
        self.assertTrue(r["timed_out"])
        self.assertIn("запущено", r["stdout"])
        self.assertTrue(wait_for(lambda: not alive(self.pids()[0])), "по пределу снимается всё дерево")
        self.assertEqual((r["left"], agent.exec_left()), (None, []))

    def test_unkillable_program_does_not_hang_agent(self):
        """taskkill не помог (чтение зависло в драйвере) — итог всё равно приходит, и процесс назван."""
        real = subprocess.run
        with mock.patch.object(subprocess, "run", lambda a, *k, **kw: None if a[0] == "taskkill" else real(a, *k, **kw)), \
                mock.patch.object(agent, "EXEC_KILL_WAIT_SEC", 1):
            t0 = time.monotonic()
            r = agent.run_command(f'"{PY}" "{self.child}"', shell="cmd", timeout=2)
        self.assertLess(time.monotonic() - t0, 12)
        self.assertEqual((r["timed_out"], r["exit_code"]), (True, None), r)
        self.assertIn("не снялась", r["left"])
        for pid in r["left_pids"]:
            kill(pid)

    def test_big_output_is_cut_and_does_not_block(self):
        n = agent.EXEC_MAX_OUT + 3_000_000
        t0 = time.monotonic()
        r = agent.run_command(f'"{PY}" -c "import sys;sys.stdout.write(\'a\'*{n});sys.stderr.write(\'b\'*{n})"',
                              shell="cmd", timeout=60)
        self.assertLess(time.monotonic() - t0, 30)
        self.assertEqual((r["exit_code"], r["truncated"], len(r["stdout"]), len(r["stderr"])),
                         (0, True, agent.EXEC_MAX_OUT, agent.EXEC_MAX_OUT))

    def test_without_job_children_found_by_parent(self):
        """Задание Windows не создалось — запасной путь: потомки по родителям, итог так же сразу."""
        with mock.patch.object(agent._Win, "job_new", side_effect=OSError("нет заданий")):
            self.check_left(True, "exit 0", 0)

    def test_restart_of_agent_keeps_left_process(self):
        """Агент перезапущен (память пуста) — процесс из файла снова держит станцию; чужой номер — нет."""
        agent.run_command(self.start_process(True), shell="powershell", timeout=40,
                          owner={"nonce": "n" * 12, "request_id": 1071})
        pid = self.pids()[0]
        for g in agent._EXEC_LEFT:
            agent._win().k.CloseHandle(g["job"])
        agent._EXEC_LEFT.clear()
        self.assertEqual(agent.station_busy(), [])
        self.assertEqual(agent.exec_left_restore(), 1)
        self.assertIn(f"процесс {pid}", agent.station_busy()[0])
        kill(pid)
        self.assertTrue(wait_for(lambda: agent.station_busy() == [], 5))
        # номер достался другой программе: время создания не то
        agent._exec_left_path().write_text(json.dumps([{
            "request_id": 1, "since": time.time(), "procs": [{"pid": os.getpid(), "born": 1.0, "program": "x"}]}]))
        self.assertEqual(agent.exec_left_restore(), 0)

    def test_idle_and_trickle_do_not_hold_forever(self):
        agent.run_command(self.start_process(False), shell="powershell", timeout=40, owner={"request_id": 5})
        now = time.time()
        g = agent._EXEC_LEFT[0]
        time.sleep(1)                                         # потомок дошёл до сна: байты больше не двигаются
        agent._exec_left_refresh(now)
        g["moved_at"] = now - agent.EXEC_LEFT_IDLE_SEC - 60
        load = agent.station_load(now)
        self.assertEqual(load["busy"], [])
        self.assertIn("не читает и не пишет 31 мин", load["stale"][0])
        self.assertEqual(agent.restart_hold(now), [])
        g["moved_at"], g["work_at"] = now, now - agent.EXEC_LEFT_TRICKLE_SEC - 60
        load = agent.station_load(now)
        self.assertEqual(load["busy"], [])
        self.assertIn("похоже на сторожа", load["stale"][0])
        g["work_at"] = now
        self.assertEqual(len(agent.station_busy()), 1)

    def test_reading_process_moves_bytes(self):
        """Счётчики настоящие: процесс, который читает файл, двигает байты и держит, сколько бы ни прошло."""
        big = self.root / "big.bin"
        big.write_bytes(b"\0" * (8 << 20))
        self.sleeper(60, f"for _ in range(200):\n    open(r'{big}', 'rb').read()\n    time.sleep(0.05)")
        agent.run_command(self.start_process(False), shell="powershell", timeout=40)
        g = agent._EXEC_LEFT[0]
        g["moved_at"] = g["work_at"] = 0.0
        self.assertTrue(wait_for(lambda: agent.exec_left()[0]["holds"], 20), agent.exec_left())

    def test_http_health_and_result(self):
        """Весь путь заявки сервера: async → итог по номеру раньше предела → процесс в /health → свободна."""
        server = ThreadingHTTPServer(("127.0.0.1", 0), agent.Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        def call(path, body=None):
            req = urllib.request.Request(f"http://127.0.0.1:{server.server_address[1]}{path}",
                                         data=json.dumps(body).encode() if body else None,
                                         headers={"Authorization": f"Bearer {TOKEN}"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        try:
            cmd = self.start_process(True)
            appr = server_approval(cmd, "powershell", None, by="Виктор (TG)", request_id=1071)
            call("/exec", {"cmd": cmd, "shell": "powershell", "timeout": 600, "approval": appr, "async": True})
            rec = wait_for(lambda: (lambda x: x if x["state"] != "running" else None)(
                call(f"/exec/{appr['nonce']}")), 20)
            self.assertEqual((rec["state"], rec["exit_code"], rec["timed_out"]), ("done", 0, False), rec)
            pid = self.pids()[0]
            self.assertEqual(rec["left_pids"], [pid])
            h = call("/health")
            self.assertEqual(h["exec_running"], [])
            self.assertEqual([(g["request_id"], g["procs"][0]["pid"]) for g in h["exec_left"]], [("1071", pid)])
            self.assertEqual(len(h["restart_hold"]), 1)
            kill(pid)
            h = wait_for(lambda: (lambda x: x if not x["exec_left"] else None)(call("/health")), 5)
            self.assertEqual((h["exec_left"], h["restart_hold"]), ([], []))
        finally:
            server.shutdown()
            server.server_close()


class ResultRaceTest(unittest.TestCase):
    """Сервер опрашивает итог раз в 15 с. Опрос, попавший на запись, видел «не читается» (сервер пишет неудачу), а
    запись падала на открытом файле, и итог не ложился вовсе; вопрос сразу после «принято» получал 404."""

    def setUp(self):
        self.tmp = TemporaryDirectory(ignore_cleanup_errors=True)
        agent.CONFIG.clear()
        agent.CONFIG["_config_path"] = str(Path(self.tmp.name) / "agent.ini")

    def tearDown(self):
        agent.CONFIG.clear()
        agent._EXEC_RUNNING.clear()
        self.tmp.cleanup()

    def test_poll_during_write_neither_lies_nor_breaks_it(self):
        nonce, seen, stop = "n" * 12, set(), threading.Event()
        agent.exec_result_write(nonce, {"state": "running", "agent_pid": os.getpid()})

        def poll():
            while not stop.is_set():
                seen.add((agent.exec_result_read(nonce) or {}).get("state"))
        pollers = [threading.Thread(target=poll) for _ in range(2)]
        for t in pollers:
            t.start()
        try:
            for _ in range(300):
                agent.exec_result_write(nonce, {"state": "done"})
        finally:
            stop.set()
            for t in pollers:
                t.join()
        self.assertLessEqual(seen, {"running", "done"})

    def test_file_held_by_stranger_is_written_after_release(self):
        nonce = "n" * 12
        agent.exec_result_write(nonce, {"state": "running", "agent_pid": os.getpid()})
        f = open(agent.exec_result_path(nonce), "rb")
        threading.Timer(0.4, f.close).start()
        agent.exec_result_write(nonce, {"state": "done"})
        self.assertEqual(agent.exec_result_read(nonce)["state"], "done")

    def test_running_is_on_disk_before_accepted(self):
        appr = {"nonce": "n" * 12, "request_id": 7}
        base = agent.exec_begin(appr, "cmd", None, 60, "async")
        self.assertEqual(agent.exec_result_read(appr["nonce"])["state"], "running")
        with mock.patch.object(agent, "run_command", return_value={"exit_code": 0}):
            agent.exec_run_recorded(appr, "x", "cmd", None, 60, "async", base)
        self.assertEqual((agent.exec_result_read(appr["nonce"])["state"], agent.exec_running()), ("done", []))


class ProgramNameTest(unittest.TestCase):
    def test_program_and_order(self):
        exe = r"C:\lab\python.exe"
        self.assertEqual(agent._exec_program(exe, rf'"{exe}" I:\46975_data\k10453\run5.py read'), "python.exe run5.py")
        self.assertEqual(agent._exec_program(exe, "python get.py https://h/x?key=1"), "python.exe get.py")
        self.assertEqual(agent._exec_order(r"$o='I:\46975_data'; x"), "46975")
        self.assertEqual(agent._exec_order("carve.py --device 6 --order 46647 --out D:/x"), "46647")
        self.assertIsNone(agent._exec_order(r"C:\lab\releases\4d989eb3bca8\x.py --device 6"))


class ListingCancelTest(unittest.TestCase):
    def test_stuck_builder_does_not_hang_and_stays_visible(self):
        """Построитель не снялся (taskkill не ответил) — отмена возвращается, а «идёт» остаётся правдой."""
        with TemporaryDirectory() as tmp:
            ls = listings.Listings.__new__(listings.Listings)
            ls.root, ls.lock = Path(tmp), threading.Lock()
            (ls.root / "46975-1").mkdir()
            proc = mock.Mock(pid=1)
            proc.wait.side_effect = subprocess.TimeoutExpired("x", 1)
            proc.poll.return_value = None
            ls.procs = {"46975-1": proc}
            with mock.patch.object(listings.subprocess, "run", side_effect=subprocess.TimeoutExpired("taskkill", 1)):
                self.assertTrue(ls.cancel("46975-1"))
            self.assertIn("46975-1", ls.procs)
            self.assertTrue(ls.status("46975-1")["running"])


if __name__ == "__main__":
    unittest.main()
