"""«Что открыто» на станции: `GET /opened` и блок `opened` в /health (1.14, задача 4873).

Тест не похож на проверяемый код тем, что снимки для него пишет не агент, а эта проверка — файлами того
вида, которые кладёт помощник Recovery Lab в сессии пользователя (`modules/pc3000/opened.py`). То есть
проверяется договор между двумя репозиториями: поля русскими именами, `работает-секунд` вместо времени
загрузки, план подъёма отдельным файлом. Разойдётся одна сторона — прогон покраснеет.

Что проверяется:
  1. снимков нет — `GET /opened` отвечает 404 и говорит, чего не хватает (а не пустым объектом);
  2. «перед последней перезагрузкой» — последний снимок ПРОШЛОЙ загрузки Windows, считается по
     `работает-секунд`: подведённые часы станции ответ не портят, а перезагрузка видна;
  3. в пульсе (`/health.opened`) видно, идут ли снимки, сколько чего открыто, висит ли окно Windows
     «Вы почти закончили настройку ПК» и ждёт ли разрешения план подъёма;
  4. без `full=1` командные строки наружу не уходят, с `full=1` — снимок целиком;
  5. у агента нет ручки «поднять»: подъём PC-3000 идёт только заявкой рук с разрешением.
"""
import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).parent))
import agent  # noqa: E402

TOKEN = "t" * 40
NOW = datetime(2026, 12, 3, 8, 0, tzinfo=timezone.utc)


def snapshot(when, uptime, *, kernels=(), programs=(), claude=(), tasks=(), setup=None):
    """Снимок того вида, который пишет помощник Recovery Lab (`opened.snapshot`)."""
    return {
        "версия": 1,
        "время": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "хост": "LAB-VLAD", "пользователь": "Lab2", "сессия-windows": 1,
        "работает-секунд": uptime,
        "загрузка": (when - timedelta(seconds=uptime)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "окно-настройки-windows": setup,
        "pc3000": list(kernels), "задачи-de": list(tasks),
        "программы": list(programs), "claude": list(claude),
        "отпечаток": "k|p|c",
    }


KERNEL = {"порт": "Port2", "номер-порта": 2, "pid": 3804, "hwnd": 1578512, "вид": "утилита",
          "задача": "", "подпись": "Seagate F3 Architecture * Port2",
          "заголовок": "Port2 # 7.10.3 # PC-3000 Portable PRO3 - [Seagate F3 Architecture * Port2]",
          "отвечает": True, "программа": r"C:\ACE\PCKernelPortable3.exe",
          "команда": r'"C:\ACE\PCKernelPortable3.exe" -A:2'}
WORD = {"pid": 900, "hwnd": 11, "класс": "OpusApp", "имя": "winword.exe",
        "заголовок": "Договор.docx - Word", "файл": "Договор.docx",
        "программа": r"C:\Office\WINWORD.EXE",
        "команда": r'"C:\Office\WINWORD.EXE" "H:\дела\секретное дело.docx"'}
SESSION = {"session-id": "e180e5c5-7555-4326-98d6-53feb206d182", "pid": 4628, "вид": "терминал",
           "папка": "H:\\recovery-lab", "remote-control": True,
           "программа": r"C:\npm\claude.exe", "команда": "claude --session-id e180e5c5 --token СЕКРЕТ"}


class OpenedTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "data").mkdir()
        self.opened = root / "opened"
        agent.CONFIG.clear()
        agent.CONFIG.update(token=TOKEN, data_roots=str(root / "data"), opened_dir=str(self.opened),
                            _config_path=str(root / "agent.ini"))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), agent.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        agent.CONFIG.clear()
        self.tmp.cleanup()

    # ── помощники теста ──

    def call(self, path):
        req = urllib.request.Request(self.base + path)
        req.add_header("Authorization", f"Bearer {TOKEN}")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def write_now(self, snap):
        self.opened.mkdir(parents=True, exist_ok=True)
        (self.opened / "opened_now.json").write_text(json.dumps(snap, ensure_ascii=False),
                                                     encoding="utf-8")

    def write_history(self, *snaps, day="20261203"):
        self.opened.mkdir(parents=True, exist_ok=True)
        path = self.opened / f"opened-{day}.jsonl"
        with path.open("a", encoding="utf-8") as fh:
            for snap in snaps:
                fh.write(json.dumps(snap, ensure_ascii=False) + "\n")

    def fresh_now(self, **kw):
        """Снимок «сейчас» свежий: пульс станции смотрит на его возраст."""
        snap = snapshot(datetime.now(timezone.utc), 120, **kw)
        self.write_now(snap)
        return snap

    # ── 1: снимков нет ──

    def test_no_snapshots_is_404_with_reason(self):
        code, body = self.call("/opened")
        self.assertEqual(code, 404, body)
        self.assertIn("помощник", body["error"])
        self.assertFalse(body["health"]["enabled"])
        self.assertFalse(body["health"]["fresh"])

    def test_health_has_all_fields_even_without_snapshots(self):
        # Сервер читает ответ по именам: пропавшее поле стоило бы ему исключения на пустой станции.
        block = self.call("/health")[1]["opened"]
        for key in ("enabled", "dir", "at", "age_sec", "fresh", "counts", "setup_window", "plan",
                    "restore", "before_reboot_at", "history", "uptime_sec", "boot_at"):
            self.assertIn(key, block)
        self.assertEqual(block["counts"], {"pc3000": 0, "programs": 0, "claude": 0, "de_tasks": 0})

    # ── 2: что было перед перезагрузкой ──

    def test_before_reboot_is_last_snapshot_of_previous_boot(self):
        self.write_history(snapshot(NOW, 7200, kernels=[KERNEL]),
                           snapshot(NOW + timedelta(minutes=5), 7500, kernels=[KERNEL],
                                    programs=[WORD]))
        self.fresh_now()                       # после перезагрузки: работает две минуты
        code, body = self.call("/opened?history=10")
        self.assertEqual(code, 200, body)
        self.assertEqual(body["before_reboot"]["работает-секунд"], 7500)
        self.assertEqual([p["имя"] for p in body["before_reboot"]["программы"]], ["winword.exe"])
        self.assertEqual(body["health"]["before_reboot_at"], body["before_reboot"]["время"])

    def test_clock_shift_is_not_a_reboot(self):
        # Служба времени подвела часы назад: Windows работает дольше, значит загрузка та же.
        self.write_history(snapshot(NOW, 7200, kernels=[KERNEL]))
        self.write_now(snapshot(NOW - timedelta(minutes=1), 7320, kernels=[KERNEL]))
        body = self.call("/opened?history=10")[1]
        self.assertIsNone(body["before_reboot"])

    def test_history_is_returned_only_when_asked(self):
        self.write_history(snapshot(NOW, 7200), snapshot(NOW + timedelta(minutes=5), 7500))
        self.fresh_now()
        self.assertEqual(self.call("/opened")[1]["history"], [])
        self.assertEqual(len(self.call("/opened?history=10")[1]["history"]), 2)

    # ── 3: пульс ──

    def test_health_counts_and_setup_window(self):
        self.fresh_now(kernels=[KERNEL], programs=[WORD], claude=[SESSION],
                       tasks=[{"путь": "L:\\46591", "из": "окно", "порт": "Port2",
                               "открыта-без-закрытия": True}],
                       setup={"заголовок": "Вы почти закончили настройку ПК", "pid": 1500,
                              "по-заголовку": True})
        block = self.call("/health")[1]["opened"]
        self.assertTrue(block["enabled"])
        self.assertTrue(block["fresh"])
        self.assertEqual(block["counts"], {"pc3000": 1, "programs": 1, "claude": 1, "de_tasks": 1})
        self.assertEqual(block["setup_window"], "Вы почти закончили настройку ПК")

    def test_stale_snapshot_is_not_fresh(self):
        # Вход в Windows не выполнен — помощника нет, снимки стоят. Это и должно быть видно.
        self.write_now(snapshot(datetime.now(timezone.utc) - timedelta(minutes=40), 7200))
        block = self.call("/health")[1]["opened"]
        self.assertTrue(block["enabled"])
        self.assertFalse(block["fresh"])
        self.assertGreater(block["age_sec"], agent.OPENED_FRESH_SEC)

    def test_health_shows_plan_waiting_for_approval_and_restore_result(self):
        self.fresh_now()
        (self.opened / "restore_plan.json").write_text(json.dumps({
            "id": "plan_abc123", "создан": "2026-12-03T08:00:00Z", "снимок-время": "2026-12-03T07:13:00Z",
            "по-разрешению": [{"действие": "port.start", "параметры": {"port": 2}},
                              {"действие": "de.open_task", "параметры": {"port": 2,
                                                                         "task_path": "L:\\46591"}}],
            "нечем": [{"что": "утилита Seagate F3 Architecture на порту 2", "почему": "кнопки панелей"}],
            "расходован": None}, ensure_ascii=False), encoding="utf-8")
        (self.opened / "restore_state.json").write_text(json.dumps({
            "время": "2026-12-03T08:01:00Z", "вердикт": "частично", "примечание": "",
            "поднято-самим": [{"что": "winword.exe", "вердикт": "поднято"},
                              {"что": "7zfm.exe", "вердикт": "не-вышло", "почему": "нет файла"}]},
            ensure_ascii=False), encoding="utf-8")
        block = self.call("/health")[1]["opened"]
        self.assertEqual(block["plan"], {"id": "plan_abc123", "at": "2026-12-03T08:00:00Z",
                                         "was_at": "2026-12-03T07:13:00Z", "steps": 2, "cannot": 1,
                                         "used_at": None})
        self.assertEqual((block["restore"]["verdict"], block["restore"]["restored"],
                          block["restore"]["failed"]), ("частично", 1, 1))

    def test_broken_snapshot_file_does_not_break_health(self):
        self.opened.mkdir(parents=True, exist_ok=True)
        (self.opened / "opened_now.json").write_text("не json", encoding="utf-8")
        code, body = self.call("/health")
        self.assertEqual(code, 200, body)
        self.assertFalse(body["opened"]["enabled"])

    # ── 4: что уходит наружу ──

    def test_command_lines_do_not_leave_the_station_without_full(self):
        self.fresh_now(kernels=[KERNEL], programs=[WORD], claude=[SESSION])
        body = self.call("/opened")[1]
        text = json.dumps(body, ensure_ascii=False)
        self.assertNotIn("секретное дело.docx", text, "командные строки в пульсе не нужны")
        self.assertNotIn("СЕКРЕТ", text)
        self.assertEqual(body["now"]["программы"][0]["файл"], "Договор.docx")
        self.assertEqual(body["now"]["claude"][0]["session-id"], SESSION["session-id"])

    TERMINALS = [{"com": "COM3", "адаптер": "Prolific PL2303GC", "вид": "usb", "состояние": "занят", "почему": "",
                  "экземпляр": "USB-VID_067B-PID_23A3", "секунд": 0.41, "файловых": 9963,
                  "держит": [{"pid": 13388, "комплекс": "express", "порт": "SATA0",
                              "программа": "PCKernelExpress.exe", "команда": "PCKernelExpress.exe -A:0 --СЕКРЕТ"}],
                  "шлейф": "шлейф не проверен"},
                 {"com": "COM7", "адаптер": "Silicon Labs CP210x", "вид": "usb", "состояние": "свободен", "почему": "",
                  "держит": [], "шлейф": "шлейф не проверен"}]

    def test_terminals_go_out_as_an_explicit_list_without_counters_and_command_lines(self):
        """#10265: терминалы в пульсе — явный список; время, счётчики обхода и командные строки сервер не получает
        (он считает отпечаток по всему снимку и завёл бы строку истории на каждый опрос)."""
        snap = snapshot(datetime.now(timezone.utc), 120)
        snap["терминалы"] = self.TERMINALS
        self.write_now(snap)
        body = self.call("/opened")[1]
        rows = body["now"]["терминалы"]
        self.assertEqual([r["com"] for r in rows], ["COM3", "COM7"])
        self.assertEqual(rows[0]["держит"], [{"pid": 13388, "комплекс": "express", "порт": "SATA0",
                                             "программа": "PCKernelExpress.exe"}])
        self.assertEqual(rows[0]["состояние"], "занят")
        self.assertEqual(rows[0]["шлейф"], "шлейф не проверен")
        text = json.dumps(rows, ensure_ascii=False)          # только терминалы: «работает-секунд» — старое поле
        for bad in ("секунд", "файловых", "СЕКРЕТ", "экземпляр"):
            self.assertNotIn(bad, text)

    STORE = {"программа": "закрыта", "примечание": "закрылась программа PC-3000 SAS, с ней ушли все тома",
             "пропали": [{"letter": "K", "model": "ST12000VE001-3BN", "serial": "ZV700BY6", "volume_serial": "F0E5D7BD",
                          "label": "Yeah", "port": "SAS1", "state": "нет", "since": "2026-12-31T10:12:50Z",
                          "since_note": "", "orders": ["46623"], "confirmed": True}],
             "не-так": [{"letter": "O", "model": "HUS726060ALS640", "port": "SAS3", "state": "только-чтение",
                         "since": None, "orders": ["43782"], "confirmed": False}]}

    def test_storage_disks_go_out_without_time_serials_and_labels(self):
        """10072: в пульсе /opened — буква, модель, порт, состояние, заказы; время пропажи, серийники и метки не уходят."""
        snap = snapshot(datetime.now(timezone.utc), 120)
        snap["диски-хранения"] = self.STORE
        self.write_now(snap)
        got = self.call("/opened")[1]["now"]["диски-хранения"]
        self.assertEqual(got["программа"], "закрыта")
        self.assertEqual(got["пропали"], [{"буква": "K", "модель": "ST12000VE001-3BN", "порт": "SAS1", "состояние": "нет",
                                           "заказы": ["46623"], "подтверждён": True}])
        self.assertEqual(got["не-так"][0]["состояние"], "только-чтение")
        text = json.dumps(got, ensure_ascii=False)
        for bad in ("10:12:50", "ZV700BY6", "F0E5D7BD", "Yeah"):
            self.assertNotIn(bad, text)
        self.assertEqual(self.call("/opened?full=1")[1]["now"]["диски-хранения"], self.STORE)

    def test_snapshot_without_storage_disks_has_empty_field_not_a_crash(self):
        self.fresh_now()
        self.assertEqual(self.call("/opened")[1]["now"]["диски-хранения"], {})

    def test_snapshot_without_terminals_has_an_empty_list_not_a_crash(self):
        """Снимок старого помощника (до 10265) ключа не знает — пульс не падает."""
        self.fresh_now()
        self.assertEqual(self.call("/opened")[1]["now"]["терминалы"], [])

    def test_full_snapshot_keeps_terminals_as_written(self):
        snap = snapshot(datetime.now(timezone.utc), 120)
        snap["терминалы"] = self.TERMINALS
        self.write_now(snap)
        self.assertEqual(self.call("/opened?full=1")[1]["now"]["терминалы"], self.TERMINALS)

    def test_full_returns_the_whole_snapshot(self):
        self.fresh_now(programs=[WORD])
        body = self.call("/opened?full=1")[1]
        self.assertIn("секретное дело.docx", body["now"]["программы"][0]["команда"])

    def test_restore_and_plan_also_hide_command_lines(self):
        # В состоянии подъёма и в плане лежат те же командные строки: в пульсе их быть не должно.
        self.fresh_now()
        (self.opened / "restore_state.json").write_text(json.dumps({
            "время": "2026-12-03T08:01:00Z", "вердикт": "поднято",
            "поднято-самим": [{"вид": "программа", "что": "winword.exe", "вердикт": "поднято",
                               "команда": r'"C:\Office\WINWORD.EXE" "H:\дела\секретное дело.docx"'}],
            "план": {"id": "plan_abc123", "сами": [{"вид": "claude", "команда": "claude --token СЕКРЕТ"}],
                     "по-разрешению": [{"действие": "port.start", "параметры": {"port": 2}}]}},
            ensure_ascii=False), encoding="utf-8")
        (self.opened / "restore_plan.json").write_text(json.dumps({
            "id": "plan_abc123",
            "сами": [{"вид": "программа", "команда": r'"C:\Office\WINWORD.EXE" "H:\дела\секретное дело.docx"'}],
            "по-разрешению": [{"действие": "de.open_task", "параметры": {"port": 2,
                                                                          "task_path": "L:\\46591"}}],
            "нечем": []}, ensure_ascii=False), encoding="utf-8")
        body = self.call("/opened")[1]
        text = json.dumps(body, ensure_ascii=False)
        self.assertNotIn("секретное дело.docx", text)
        self.assertNotIn("СЕКРЕТ", text)
        # А то, ради чего сервер это читает, на месте: шаги по разрешению и итог подъёма.
        self.assertEqual(body["plan"]["по-разрешению"][0]["параметры"]["task_path"], "L:\\46591")
        self.assertEqual(body["plan"]["сами"], 1)
        self.assertEqual(body["restore"]["поднято-самим"][0]["вердикт"], "поднято")
        full = self.call("/opened?full=1")[1]
        self.assertIn("секретное дело.docx", json.dumps(full, ensure_ascii=False))

    def test_bad_numbers_are_400(self):
        self.fresh_now()
        self.assertEqual(self.call("/opened?history=abc")[0], 400)
        self.assertEqual(self.call("/opened?days=abc")[0], 400)

    # ── 5: поднимать агент не умеет ──

    def test_agent_has_no_restore_handle(self):
        # Подъём PC-3000 — только заявка рук с разрешением Виктора: POST /hands/restore.pc3000.
        req = urllib.request.Request(self.base + "/opened", method="POST", data=b"{}")
        req.add_header("Authorization", f"Bearer {TOKEN}")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                self.fail("ручка не должна существовать, ответ %s" % r.status)
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 404)

    def test_opened_needs_token(self):
        req = urllib.request.Request(self.base + "/opened")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                self.fail("без токена ответа быть не должно, %s" % r.status)
        except urllib.error.HTTPError as e:
            self.assertEqual(e.code, 401)


if __name__ == "__main__":
    unittest.main(verbosity=2)
