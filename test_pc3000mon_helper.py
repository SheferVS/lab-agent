"""Монитор PC-3000 в служебной сессии (задача 5044): окна берутся из снимка помощника, а не из пустой службы.

04.12.2026 ~22:43 `GET /pc3000` на LAB-VLAD и LAB-2 отдал `kernels: []` при открытом Data Extractor. Здесь
проверяется то, что это больше не молчит: свежий снимок помощника даёт окна и порт → задачу → заказ, устаревший
не берётся, а пустой ответ служебной сессии помечается `blind`, чтобы «не вижу» не путали с «ничего не открыто».
Файл — `opened_now.json` снимка «что открыто» (ключ `pc3000` — строки окон из `monitor.window_rows`, `порты` — по
паре «комплекс + порт»), его строит Recovery Lab: один файл и для `/opened`, и для `/pc3000`.
"""
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pc3000mon  # noqa: E402
import listings   # noqa: E402

TASK = "G:\\46841"

SNAP = {
    "время": "2026-12-04T16:43:45+00:00",
    "pc3000": [
        {"комплекс": "portable", "порт": "Port1", "порт-как-найден": "заголовок окна", "pid": 3804,
         "вид": "утилита", "задача": "", "заказ": "", "заголовок": "Port1 # 7.10.3 # PC-3000 Portable PRO",
         "отвечает": True, "молчит-с": "", "молчит-минут": 0},
        {"комплекс": "portable", "порт": "Port2", "порт-как-найден": "командная строка ядра (-A:2)",
         "pid": 4100, "вид": "de", "задача": TASK, "заказ": "46841",
         "заголовок": " # 7.10.3 # PC-3000 Portable PRO - [Data Extractor : Задача - \"" + TASK + "\"]",
         "отвечает": True, "молчит-с": "", "молчит-минут": 0},
    ],
    "зависшие": [],
    "порты": [
        {"комплекс": "portable", "порт": "Port1", "pid": [3804], "виды": ["утилита"], "отвечает": True,
         "задача": "", "заказ": ""},
        {"комплекс": "portable", "порт": "Port2", "pid": [4100], "виды": ["de"], "отвечает": True,
         "задача": TASK, "заказ": "46841", "запись-пишет": False, "последняя-запись": "2026-12-04T16:37:16+00:00",
         "секунд-назад": 389, "где": "DSFStor.dsf\\part00.dsf",
         "паспорт": {"порт-создания": "PC3000 SATA0", "модель": "ST4000NM0053-1C1170", "серийник": "Z1Z5BLNK"}},
    ],
}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.file = os.path.join(self.dir, pc3000mon.HELPER_FILE)
        self._old = pc3000mon.helper_dir
        pc3000mon.helper_dir = lambda: self.dir
        self.addCleanup(setattr, pc3000mon, "helper_dir", self._old)
        # Собственных окон у агента нет — как в служебной сессии.
        p = mock.patch.object(pc3000mon, "own_kernels", return_value=[])
        p.start()
        self.addCleanup(p.stop)

    def put(self, data=None, age=2):
        with open(self.file, "w", encoding="utf-8") as fh:
            json.dump(SNAP if data is None else data, fh, ensure_ascii=False)
        stamp = time.time() - age
        os.utime(self.file, (stamp, stamp))


class Fallback(Base):
    def test_fresh_helper_snapshot_gives_kernels_and_active_task(self):
        self.put()
        ks = pc3000mon.kernels()
        self.assertEqual([k["port"] for k in ks], ["Port1", "Port2"])
        de = ks[1]
        self.assertEqual((de["task"], de["utility"], de["source"]), (TASK, "Data Extractor", "helper"))
        self.assertEqual(pc3000mon.active_tasks(), {os.path.normcase(os.path.normpath(TASK))})
        self.assertEqual(pc3000mon.is_active(TASK + "\\DSFStor.dsf"), os.path.normcase(os.path.normpath(TASK)))

    def test_listing_guard_sees_the_open_task_again(self):
        # Ровно дефект 5044: в сессии 0 запрет листинга по открытой задаче не видел ничего.
        self.put()
        self.assertIn("Port2", listings._open_in_pc3000(TASK + "\\DSFStor.dsf"))
        self.assertIsNone(listings._open_in_pc3000("G:\\468410"))

    def test_stale_snapshot_is_not_used(self):
        self.put(age=pc3000mon.HELPER_MAX_AGE + 30)
        self.assertEqual(pc3000mon.kernels(), [])
        snap = pc3000mon.snapshot()
        self.assertEqual((snap["source"], snap["helper"]["seen"], snap["helper"]["fresh"]), ("none", True, False))
        self.assertGreater(snap["helper"]["age_sec"], pc3000mon.HELPER_MAX_AGE)

    def test_own_windows_win_over_helper(self):
        self.put()
        own = [dict(pid=1, port="Port0", utility="Data Extractor", task="X:\\11111", responding=True)]
        with mock.patch.object(pc3000mon, "own_kernels", return_value=own):
            self.assertEqual(pc3000mon.kernels(), own)
            self.assertEqual(pc3000mon.snapshot()["source"], "agent")

    def test_broken_file_is_no_snapshot(self):
        for raw in ("", "{", "[1]", "null"):
            with open(self.file, "w", encoding="utf-8") as fh:
                fh.write(raw)
            self.assertIsNone(pc3000mon.helper_snapshot(), repr(raw))
            self.assertEqual(pc3000mon.kernels(), [])


class Snapshot(Base):
    def test_ports_answer_port_task_order(self):
        self.put()
        with mock.patch.object(pc3000mon, "_agent_session", return_value=0):
            snap = pc3000mon.snapshot()
        self.assertEqual(snap["source"], "helper")
        self.assertFalse(snap["blind"])
        self.assertEqual(snap["active_tasks"], [TASK])
        port2 = [p for p in snap["ports"] if p["port"] == "Port2"][0]
        self.assertEqual((port2["complex"], port2["task"], port2["order"], port2["writing"], port2["write_age_sec"]),
                         ("portable", TASK, "46841", False, 389))
        self.assertEqual(port2["passport"]["серийник"], "Z1Z5BLNK")
        self.assertEqual(port2["pids"], [4100])
        self.assertEqual(snap["helper"]["at"], SNAP["время"])

    def test_service_session_without_helper_is_blind(self):
        with mock.patch.object(pc3000mon, "_agent_session", return_value=0):
            snap = pc3000mon.snapshot()
        self.assertEqual((snap["kernels"], snap["source"], snap["blind"]), ([], "none", True))
        self.assertFalse(snap["helper"]["seen"])

    def test_user_session_with_no_windows_is_not_blind(self):
        # Агент в сессии пользователя и окон нет — это «ничего не открыто», а не «не вижу».
        with mock.patch.object(pc3000mon, "_agent_session", return_value=1):
            self.assertFalse(pc3000mon.snapshot()["blind"])

    def test_old_response_keys_stay(self):
        self.put()
        snap = pc3000mon.snapshot()
        for key in ("at", "kernels", "active_tasks", "hung"):
            self.assertIn(key, snap)

    def test_hung_window_from_helper(self):
        data = json.loads(json.dumps(SNAP))
        data["pc3000"][1]["отвечает"] = False
        self.put(data)
        self.assertEqual(pc3000mon.snapshot()["hung"], [4100])


class Processes(Base):
    PS = ('[{"ProcessId":4100,"Name":"PCKernelPortable3.exe","CommandLine":"PCKernelPortable3.exe -A:2",'
          '"CreationDate":"x"},{"ProcessId":5200,"Name":"PCKernelExpress.exe","CommandLine":"PCKernelExpress.exe -A:0","CreationDate":"y"}]')

    def run_ps(self, out=None, boom=False):
        pc3000mon._proc_cache.update(at=0.0, data=[])
        if boom:
            return mock.patch.object(pc3000mon.subprocess, "run", side_effect=OSError("нет powershell"))
        return mock.patch.object(pc3000mon.subprocess, "run",
                                 return_value=mock.Mock(stdout=(out or self.PS).encode("utf-8")))

    def test_kernel_processes_give_ports_without_windows(self):
        with self.run_ps():
            rows = pc3000mon.kernel_processes(force=True)
        self.assertEqual([(r["pid"], r["port_arg"]) for r in rows], [(4100, 2), (5200, 0)])

    def test_snapshot_without_helper_shows_kernel_processes(self):
        # LAB-2: помощника нет, агент под SYSTEM — какие ядра на каких портах видно, какая задача — нет.
        with self.run_ps(), mock.patch.object(pc3000mon, "_agent_session", return_value=0):
            snap = pc3000mon.snapshot()
        self.assertEqual((snap["source"], snap["blind"], snap["kernels"]), ("none", True, []))
        self.assertEqual([p["port_arg"] for p in snap["procs"]], [2, 0])

    def test_fresh_helper_snapshot_makes_process_query_unneeded(self):
        self.put()
        with self.run_ps() as run:
            snap = pc3000mon.snapshot()
        self.assertEqual(snap["procs"], [])
        run.assert_not_called()

    def test_powershell_failure_is_empty_not_error(self):
        with self.run_ps(boom=True):
            self.assertEqual(pc3000mon.kernel_processes(force=True), [])

    def test_process_answer_is_cached(self):
        with self.run_ps() as run:
            pc3000mon.kernel_processes(force=True)
            pc3000mon.kernel_processes()
        self.assertEqual(run.call_count, 1)


class DefaultFolder(unittest.TestCase):
    def test_default_folder_is_programdata_opened(self):
        old = pc3000mon.helper_dir
        pc3000mon.helper_dir = None
        try:
            with mock.patch.dict(os.environ, {"ProgramData": "D:\\PD"}):
                self.assertEqual(pc3000mon._helper_path(), os.path.join("D:\\PD", "rlab", "pc3000", "opened", "opened_now.json"))
        finally:
            pc3000mon.helper_dir = old


if __name__ == "__main__":
    unittest.main()
