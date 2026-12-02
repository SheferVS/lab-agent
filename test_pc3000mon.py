"""Тесты монитора PC-3000: разбор заголовков (образцы — реальные заголовки окон станции, 26.11.2026)
и запрет листинга по открытой задаче. Окнам PC-3000 ничего не посылается."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pc3000mon  # noqa: E402
import listings   # noqa: E402

T_DE = ('Port0 # 7.10.3(7.10.3.15377) # PC-3000 Portable PRO (x64) /USB 3.0/ - Kyrgyzstan - '
        '[Data Extractor : Задача - "X:\\11111"]')
T_DE_NOPORT = (' # 7.10.3(7.10.3.15377) # PC-3000 Portable PRO (x64) /USB 3.0/ - Kyrgyzstan - '
               '[Data Extractor : Задача - "Y:\\22222"]')
T_UTIL = ('NVMe1 # 7.10.3(7.10.3.15377) # PC-3000 Portable PRO (x64) /USB 3.0/ - Kyrgyzstan - '
          '[Универсальная утилита PC-3000 USB * NVMe1]')
T_EXPRESS = ('PC-3000 EXPRESS (x64) - Российская Федерация - '
             '[Утилита подключения/отключения PC-3000 диска (только для Win 7) * SATA1]')
T_PICK = 'PC-3000 EXPRESS (x64) - Российская Федерация - [Выбор утилиты]'


class Titles(unittest.TestCase):
    def test_de_task(self):
        r = pc3000mon.parse_title(T_DE)
        self.assertEqual(r["port"], "Port0")
        self.assertEqual(r["utility"], "Data Extractor")
        self.assertEqual(r["task"], "X:\\11111")
        self.assertEqual(r["version"], "7.10.3(7.10.3.15377)")
        self.assertTrue(r["product"].startswith("PC-3000 Portable PRO"))

    def test_no_port(self):
        r = pc3000mon.parse_title(T_DE_NOPORT)
        self.assertIsNone(r["port"])
        self.assertEqual(r["task"], "Y:\\22222")

    def test_utility_port_tail(self):
        r = pc3000mon.parse_title(T_UTIL)
        self.assertEqual(r["port"], "NVMe1")
        self.assertEqual(r["utility"], "Универсальная утилита PC-3000 USB")
        self.assertIsNone(r["task"])

    def test_express(self):
        r = pc3000mon.parse_title(T_EXPRESS)
        self.assertEqual(r["port"], "SATA1")
        self.assertEqual(r["product"], "PC-3000 EXPRESS (x64)")
        self.assertIsNone(r["version"])

    def test_pick(self):
        r = pc3000mon.parse_title(T_PICK)
        self.assertIsNone(r["port"])
        self.assertEqual(r["utility"], "Выбор утилиты")


class Guard(unittest.TestCase):
    KS = [dict(pid=1, port="Port0", utility="Data Extractor", task="X:\\11111", responding=True),
          dict(pid=2, port="SATA1", utility="Выбор утилиты", task=None, responding=True)]

    def test_open_task_refused(self):
        with mock.patch.object(pc3000mon, "kernels", return_value=self.KS):
            self.assertIn("Port0", listings._open_in_pc3000("x:\\11111"))
            self.assertIn("X:\\11111", listings._open_in_pc3000("X:\\11111\\DSFStor.dsf"))
            self.assertIsNone(listings._open_in_pc3000("X:\\111110"))
            self.assertIsNone(listings._open_in_pc3000("X:\\22222"))

    def test_monitor_failure_does_not_block(self):
        with mock.patch.object(pc3000mon, "kernels", side_effect=OSError("x")):
            self.assertIsNone(listings._open_in_pc3000("X:\\11111"))

    def test_live_snapshot_shape(self):
        s = pc3000mon.snapshot()
        self.assertIn("kernels", s)
        for k in s["kernels"]:
            self.assertIn("responding", k)


if __name__ == "__main__":
    unittest.main()
