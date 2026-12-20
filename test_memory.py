"""Занятая агентом память: блок `memory` в /health и /station (задача 5306).

Число берётся у операционной системы, а не из фикстуры: тест выделяет и трогает 120 МБ и ждёт, что замер
вырос не меньше чем на 80 МБ, — иначе блок показывал бы что-то другое, чем реально занятое процессом.
"""
import json
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import agent

TOKEN = "t" * 40


class ProcessMemoryTest(unittest.TestCase):
    def test_fields_and_sane_numbers(self):
        m = agent.process_memory()
        self.assertNotIn("error", m)
        for key in ("rss_mb", "peak_mb", "private_mb"):
            self.assertIsInstance(m[key], float, key)
            self.assertGreater(m[key], 5, key)              # интерпретатор с агентом меньше 5 МБ не бывает
        self.assertGreaterEqual(m["peak_mb"], m["rss_mb"] - 1)
        self.assertGreaterEqual(m["uptime_sec"], 0)

    def test_follows_real_allocation(self):
        before = agent.process_memory()
        chunk = bytearray(120 * 1024 * 1024)
        for i in range(0, len(chunk), 4096):                # тронуть каждую страницу: иначе в рабочий набор не попадёт
            chunk[i] = 1
        after = agent.process_memory()
        self.assertGreaterEqual(after["rss_mb"] - before["rss_mb"], 80, (before, after))
        self.assertGreaterEqual(after["private_mb"] - before["private_mb"], 80, (before, after))
        del chunk

    def test_failure_does_not_raise(self):
        # /health роняет обновлятор в откат: сбой замера — это `error` в блоке, а не исключение
        target = "_memory_windows" if agent.os.name == "nt" else "_memory_proc"
        with mock.patch.object(agent, target, side_effect=OSError("нет доступа")):
            m = agent.process_memory()
        self.assertEqual(m["error"], "нет доступа")
        self.assertIsNone(m["rss_mb"])
        json.dumps(m)


class HealthMemoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "data").mkdir()
        agent.CONFIG.clear()
        agent.CONFIG.update(token=TOKEN, data_roots=str(root / "data"), _config_path=str(root / "agent.ini"))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), agent.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        agent.CONFIG.clear()
        self.tmp.cleanup()

    def get(self, path):
        req = urllib.request.Request(self.base + path)
        req.add_header("Authorization", f"Bearer {TOKEN}")
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())

    def test_health_and_station_carry_memory(self):
        for path in ("/health", "/station"):
            m = self.get(path)["memory"]
            self.assertGreater(m["rss_mb"], 5, path)
            self.assertEqual(m["pid"], agent.os.getpid(), path)

    def test_broken_probe_keeps_health_alive(self):
        target = "_memory_windows" if agent.os.name == "nt" else "_memory_proc"
        with mock.patch.object(agent, target, side_effect=RuntimeError("сломано")):
            body = self.get("/health")
        self.assertTrue(body["ok"])
        self.assertEqual(body["memory"]["error"], "сломано")


if __name__ == "__main__":
    unittest.main()
