"""Агент сам доводит agent.ini до рабочего состояния (задача 4872).

Проверяем ровно то, из-за чего раньше звали человека на станцию: `exec = on` и секрет канала
рук появляются сами, а уже заданное и чужие пояснения в файле остаются как были.
"""
import configparser
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import agent

INI = """\
[agent]
; пояснение, которое нельзя потерять
name = LAB-TEST
port = 47999
token = %s
data_roots = C:\\
certfile = station.crt
keyfile = station.key

[update]
auto = false
""" % ("t" * 40)


class EnsureReadyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.ini = Path(self.tmp.name) / "agent.ini"
        self.ini.write_text(INI, encoding="utf-8")
        self.was = dict(agent.CONFIG)
        agent.CONFIG.clear()

    def tearDown(self):
        agent.CONFIG.clear()
        agent.CONFIG.update(self.was)
        self.tmp.cleanup()

    def read(self):
        parser = configparser.ConfigParser()
        self.assertTrue(parser.read(str(self.ini), encoding="utf-8"))
        return parser

    def test_exec_i_sekret_poyavlyayutsya_sami(self):
        out = agent.ensure_ready(str(self.ini))
        self.assertEqual(out.get("exec"), "on")
        self.assertEqual(out.get("hands_secret"), "задан")     # сам секрет не отдаём наружу
        parser = self.read()
        self.assertEqual(parser["agent"]["exec"], "on")
        self.assertGreaterEqual(len(parser["agent"]["hands_secret"]), 32)
        # и действуют сразу, без второго перезапуска агента
        self.assertTrue(agent.exec_enabled())
        self.assertTrue(agent.hands_enabled())

    def test_poyasneniya_i_drugie_sekcii_ostayutsya(self):
        agent.ensure_ready(str(self.ini))
        text = self.ini.read_text(encoding="utf-8")
        self.assertIn("; пояснение, которое нельзя потерять", text)
        self.assertIn("[update]", text)
        self.assertEqual(self.read()["agent"]["name"], "LAB-TEST")

    def test_zadannoe_vladelcem_ne_perezapisyvaem(self):
        self.ini.write_text(INI.replace("[agent]\n", "[agent]\nexec = off\nhands_secret = moy-sekret\n"),
                            encoding="utf-8")
        out = agent.ensure_ready(str(self.ini))
        self.assertEqual(out, {})                              # менять нечего
        parser = self.read()
        self.assertEqual(parser["agent"]["exec"], "off")        # решение владельца сильнее умолчания
        self.assertEqual(parser["agent"]["hands_secret"], "moy-sekret")

    def test_vtoroj_zapusk_nichego_ne_menyaet(self):
        agent.ensure_ready(str(self.ini))
        first = self.ini.read_text(encoding="utf-8")
        secret = self.read()["agent"]["hands_secret"]
        self.assertEqual(agent.ensure_ready(str(self.ini)), {})
        self.assertEqual(self.ini.read_text(encoding="utf-8"), first)
        self.assertEqual(self.read()["agent"]["hands_secret"], secret)   # секрет не перевыпускается

    def test_kopiya_prezhnego_fajla_ostayotsya(self):
        agent.ensure_ready(str(self.ini))
        bak = self.ini.with_name(self.ini.name + ".before-4872.bak")
        self.assertTrue(bak.is_file())
        self.assertEqual(bak.read_text(encoding="utf-8"), INI)

    def test_bez_sekcii_agent_nichego_ne_pishem(self):
        self.ini.write_text("[nope]\nx = 1\n", encoding="utf-8")
        self.assertEqual(agent.ensure_ready(str(self.ini)), {})
        self.assertEqual(self.ini.read_text(encoding="utf-8"), "[nope]\nx = 1\n")
        self.assertFalse(self.ini.with_name(self.ini.name + ".before-4872.bak").exists())

    def test_fajla_net_eto_ne_padenie(self):
        self.assertEqual(agent.ensure_ready(str(Path(self.tmp.name) / "net.ini")), {})


class WhoTest(unittest.TestCase):
    def test_who_govorit_pro_sebya(self):
        who = agent.station_who()
        self.assertEqual(who["pid"], __import__("os").getpid())
        # сессия и повышение — числа/логические, а не «наверное»: по ним решают, хватает ли прав
        self.assertIn(type(who["session"]), (int, type(None)))
        self.assertIn(type(who["elevated"]), (bool, type(None)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
