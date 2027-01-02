"""Руки станции: POST /hands/<действие>, GET /hands/<id>, блок `hands` в /health (задача 4820).

Тест не похож на проверяемый код тем, что смотрит ПОСЛЕДСТВИЕ, а не возвращённое слово: «заявка не принята» —
это пустая папка `in\\`, а не текст в ответе. Подпись разрешения тест считает своей строкой кода по формуле,
записанной в договоре с сервером (`dashboard/lab_exec_gate.signature`), а не вызовом `agent.approval_signature`:
поменяет агент формулу в одну сторону — прогон покраснеет, потому что сервер её не поменял.

Что проверяется:
  1. без `hands_secret` ручек нет (404): подписать заявку нечем, а неподписанную помощник не выполнит;
  2. без разрешения сервера — 403 и ПУСТАЯ очередь; с разрешением — ровно одна заявка, повтор — 403;
  3. `hwnd` и `script` по сети не принимаются, и номер разрешения при этом не сгорает;
  4. заявка в очереди — ровно того вида, который ждёт помощник (поля, канон подписи, порт как есть);
  5. `GET /hands/<id>` — 404, пока ответа нет, и ответ помощника слово в слово, когда он появился;
  6. блок `hands` в /health: живость по отметке моложе 60 с, сессия, права, длина очереди.
"""
import hashlib
import hmac
import json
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

sys.path.insert(0, str(Path(__file__).parent))
import agent  # noqa: E402

TOKEN = "t" * 40
SECRET = "hands-secret-для-теста-4820"
#: Поля заявки по ТЗ 4820 и по `modules/pc3000/hands.make_request` — набор сверяется целиком.
WANT_FIELDS = {"протокол", "id", "время", "действие", "параметры", "разрешение", "да-инженера", "кто", "подпись"}


def server_approval(cmd: str, shell: str, cwd, *, by: str, request_id, token: str = TOKEN,
                    issued_at: int | None = None) -> dict:
    """Разрешение так, как его выписывает сервер. Формула здесь написана отдельно от кода агента нарочно."""
    fingerprint = hashlib.sha256("\n".join([shell.strip().lower(), (cwd or "").strip(),
                                            cmd or ""]).encode("utf-8")).hexdigest()
    appr = {"nonce": f"n{int(time.time() * 1000)}{request_id}", "fingerprint": fingerprint,
            "issued_at": int(issued_at if issued_at is not None else time.time()),
            "by": by, "request_id": str(request_id)}
    key = hmac.new(token.encode("utf-8"), b"lab-exec-approval-v1", hashlib.sha256).digest()
    payload = json.dumps({k: appr[k] for k in ("nonce", "fingerprint", "issued_at", "by", "request_id")},
                         ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    appr["signature"] = hmac.new(key, payload, hashlib.sha256).hexdigest()
    return appr


def hands_approval(action: str, params: dict, *, by: str = "Виктор (TG)", request_id=1, **kw) -> dict:
    """Разрешение на заявку рук: отпечаток — от действия и параметров, «оболочка» — hands."""
    body = json.dumps(params, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return server_approval(f"{action}\n{body}", "hands", None, by=by, request_id=request_id, **kw)


class HandsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "data").mkdir()
        self.hands = root / "hands"
        agent.CONFIG.clear()
        agent.CONFIG.update(token=TOKEN, data_roots=str(root / "data"), hands_secret=SECRET,
                            hands_dir=str(self.hands), _config_path=str(root / "agent.ini"))
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), agent.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        agent.CONFIG.clear()
        self.tmp.cleanup()

    # ── помощники теста ──

    def call(self, path, body=None, method="GET"):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=None if body is None else json.dumps(body).encode("utf-8"))
        req.add_header("Authorization", f"Bearer {TOKEN}")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def queued(self):
        folder = self.hands / "in"
        return sorted(folder.glob("*.json")) if folder.is_dir() else []

    def used_nonces(self):
        path = Path(agent.CONFIG["_config_path"]).with_name(agent.EXEC_USED_FILE)
        if not path.exists():
            return []
        return [x[0] for x in json.loads(path.read_text(encoding="utf-8"))["used"]]

    def write_state(self, *, age_sec=5, session=1, elevated=True, in_queue=0, claude_auth=None, screen=None):
        self.hands.mkdir(parents=True, exist_ok=True)
        when = datetime.now(timezone.utc) - timedelta(seconds=age_sec)
        data = {
            "время": when.isoformat(timespec="seconds"), "pid": 4242, "хост": "LAB-TEST",
            "сессия": session, "права-администратора": elevated, "папка": str(self.hands),
            "протокол": 1, "секрет-задан": True, "в-очереди": in_queue,
        }
        if claude_auth is not None:
            data["вход-claude"] = claude_auth
        if screen is not None:
            data["экран"] = screen
        (self.hands / "state.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")

    # ── 1: без секрета канала ручек нет ──

    def test_no_secret_no_handles(self):
        agent.CONFIG.pop("hands_secret")
        code, body = self.call("/hands/port.start", {"params": {"port": 2}}, method="POST")
        self.assertEqual(code, 404, body)
        self.assertIn("hands disabled", body["error"])
        self.assertEqual(self.call("/hands/abcdef123456")[0], 404)
        self.assertFalse(self.call("/health")[1]["hands"]["enabled"])

    # ── 2: разрешение сервера ──

    def test_without_approval_nothing_queued(self):
        code, body = self.call("/hands/port.terminate", {"params": {"port": 2, "evidence": "окно не отвечает"}},
                               method="POST")
        self.assertEqual(code, 403, body)
        self.assertTrue(body.get("need_approval"))
        self.assertEqual(self.queued(), [], "заявка без разрешения попала в очередь — этого и боялись")

    def test_approval_queues_once_and_replay_is_403(self):
        params = {"port": 2, "evidence": "окно не отвечает"}
        appr = hands_approval("port.terminate", params)
        code, body = self.call("/hands/port.terminate", {"params": params, "approval": appr}, method="POST")
        self.assertEqual(code, 200, body)
        self.assertEqual(len(self.queued()), 1)
        ident = body["id"]

        code2, body2 = self.call("/hands/port.terminate", {"params": params, "approval": appr}, method="POST")
        self.assertEqual(code2, 403, body2)
        self.assertIn("уже использовано", body2["error"])
        self.assertEqual([p.stem for p in self.queued()], [ident], "повтор разрешения положил вторую заявку")

    def test_approval_for_other_action_rejected(self):
        """Разрешение привязано к действию и параметрам: подменить их после нажатия нельзя."""
        appr = hands_approval("port.start", {"port": 2})
        code, body = self.call("/hands/port.terminate", {"params": {"port": 2}, "approval": appr}, method="POST")
        self.assertEqual(code, 403, body)
        self.assertIn("другую команду", body["error"])
        code, body = self.call("/hands/port.start", {"params": {"port": 3}, "approval": appr}, method="POST")
        self.assertEqual(code, 403, body)
        self.assertEqual(self.queued(), [])

    def test_approval_for_exec_not_valid_for_hands(self):
        """Разрешение, выписанное на командную строку, рукам не годится: «оболочка» в отпечатке другая."""
        appr = server_approval("port.terminate\n{\"port\":2}", "cmd", None, by="Виктор (TG)", request_id=7)
        code, body = self.call("/hands/port.terminate", {"params": {"port": 2}, "approval": appr}, method="POST")
        self.assertEqual(code, 403, body)
        self.assertEqual(self.queued(), [])

    def test_stale_approval_rejected(self):
        params = {"port": 2}
        appr = hands_approval("port.start", params, issued_at=int(time.time()) - agent.EXEC_APPROVAL_TTL - 5)
        code, body = self.call("/hands/port.start", {"params": params, "approval": appr}, method="POST")
        self.assertEqual(code, 403, body)
        self.assertIn("срок разрешения вышел", body["error"])

    def test_bad_signature_rejected(self):
        params = {"port": 2}
        appr = hands_approval("port.start", params, request_id=11)
        appr["signature"] = "0" * 64
        code, body = self.call("/hands/port.start", {"params": params, "approval": appr}, method="POST")
        self.assertEqual(code, 403, body)
        self.assertIn("подпись не сошлась", body["error"])
        self.assertEqual(self.queued(), [])

    # ── 3: чего не передаём по сети ──

    def test_hwnd_and_script_rejected_and_nonce_survives(self):
        for key, value in (("hwnd", 123456), ("script", r"C:\чужое\evil.vbs")):
            with self.subTest(key=key):
                params = {"port": 2, key: value}
                appr = hands_approval("de.open_task", params, request_id=f"net-{key}")
                code, body = self.call("/hands/de.open_task", {"params": params, "approval": appr}, method="POST")
                self.assertEqual(code, 400, body)
                self.assertIn(key, body["error"])
                self.assertEqual(self.queued(), [])
                # номер разрешения не израсходован: негодная заявка не должна сжигать нажатие Виктора
                self.assertNotIn(appr["nonce"], self.used_nonces())

    def test_action_name_form(self):
        # последний — кириллица в URL-кодировке: агент путь не раскодирует, поэтому имя не того вида
        for bad in ("../../secret", "PORT.start", "port..start", "", "a", "x" * 80,
                    "%D0%BF%D0%BE%D1%80%D1%82.%D1%81%D1%82%D0%B0%D1%80%D1%82"):
            with self.subTest(action=bad):
                code, _ = self.call(f"/hands/{bad}", {"params": {}}, method="POST")
                self.assertNotEqual(code, 200, bad)
                self.assertEqual(self.queued(), [])

    # ── 4: вид заявки — тот, который ждёт помощник ──

    def test_request_shape_and_signature(self):
        params = {"port": 2, "path": "Инструменты|Очистка накопителя"}
        appr = hands_approval("menu.click", params, by="Виктор Шефер (TG)", request_id=42)
        code, body = self.call("/hands/menu.click",
                               {"params": params, "approval": appr, "engineer_who": "Влад (голосом)",
                                "by": "сервер (задача 4820)"}, method="POST")
        self.assertEqual(code, 200, body)
        request = json.loads(self.queued()[0].read_text(encoding="utf-8"))

        self.assertEqual(set(request), WANT_FIELDS)
        self.assertEqual(request["протокол"], 1)
        self.assertEqual(request["действие"], "menu.click")
        self.assertEqual(request["параметры"], params)        # порт и текст пункта меню доходят как есть
        self.assertEqual(request["разрешение"]["nonce"], appr["nonce"])
        self.assertEqual(request["разрешение"]["кто"], "Виктор Шефер (TG)")
        self.assertEqual(request["да-инженера"], "Влад (голосом)")
        self.assertEqual(request["кто"], "сервер (задача 4820)")
        self.assertEqual(request["id"], body["id"])
        self.assertTrue(datetime.fromisoformat(request["время"]).tzinfo, "время заявки без часового пояса")

        # Канон подписи — как у помощника (`hands.canonical`): все поля, кроме подписи, sort_keys, без пробелов.
        body_wo = {k: v for k, v in request.items() if k != "подпись"}
        payload = json.dumps(body_wo, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        want = hmac.new(SECRET.encode("utf-8"), payload, hashlib.sha256).hexdigest()
        self.assertEqual(request["подпись"], want)

    def test_params_must_be_object(self):
        code, body = self.call("/hands/port.start", {"params": [2]}, method="POST")
        self.assertEqual(code, 400, body)

    # ── 5: ответ помощника ──

    def test_answer_404_until_hands_reply_then_as_is(self):
        ident = "abcDEF-123456"
        code, body = self.call(f"/hands/{ident}")
        self.assertEqual(code, 404, body)
        self.assertEqual(body["id"], ident)

        answer = {"протокол": 1, "id": ident, "действие": "port.terminate", "вердикт": "отказано",
                  "код": "нет-окна", "причина": "на порту 2 нет окна комплекса", "итог": None,
                  "снимок-до": r"C:\rlab\shots\до.png", "снимок-после": None,
                  "запись": {"ts": "2026-12-02T17:20:00+06:00", "вердикт": "отказано"}}
        out = self.hands / "out"
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{ident}.json").write_text(json.dumps(answer, ensure_ascii=False, indent=1), encoding="utf-8")

        code, got = self.call(f"/hands/{ident}")
        self.assertEqual(code, 200, got)
        self.assertEqual(got, answer, "ответ помощника дошёл не слово в слово")

    def test_answer_id_form(self):
        for bad in ("..", "a", "../../agent", "ok/../../x"):
            with self.subTest(ident=bad):
                self.assertIn(self.call(f"/hands/{bad}")[0], (400, 404), bad)

    # ── 6: /health ──

    def test_health_hands_block(self):
        got = self.call("/health")[1]["hands"]
        self.assertTrue(got["enabled"])
        self.assertFalse(got["alive"], "помощника нет, а /health сказал «живой»")
        self.assertEqual(got["dir"], str(self.hands))
        self.assertNotIn(SECRET, json.dumps(got, ensure_ascii=False))

        self.write_state(age_sec=5, session=1, elevated=True, in_queue=0)
        got = self.call("/health")[1]["hands"]
        self.assertTrue(got["alive"])
        self.assertLessEqual(got["age_sec"], agent.HANDS_ALIVE_SEC)
        self.assertEqual(got["session"], 1)
        self.assertTrue(got["elevated"])
        self.assertEqual(got["queue"], 0)

        self.write_state(age_sec=agent.HANDS_ALIVE_SEC + 30)
        self.assertFalse(self.call("/health")[1]["hands"]["alive"], "лежалая отметка сошла за живого помощника")

    def test_health_claude_auth(self):
        """#6896: итог сторожа входа Claude из отметки помощника — в /health как есть; старый помощник — None."""
        self.write_state()
        self.assertIsNone(self.call("/health")[1]["hands"]["claude_auth"])
        block = {"status": "expired", "ok": False, "text": "вход Claude: вход истёк или токен не принят",
                 "fix": "на станции в окне команд: ... setup", "token_file": False}
        self.write_state(claude_auth=block)
        self.assertEqual(self.call("/health")[1]["hands"]["claude_auth"], block)
        self.write_state(claude_auth="мусор")
        self.assertIsNone(self.call("/health")[1]["hands"]["claude_auth"])

    def test_health_screen(self):
        """#10305: стоит ли экран станции — из отметки помощника; старый помощник — None, «не знаем»."""
        self.write_state()
        self.assertIsNone(self.call("/health")[1]["hands"]["screen"])
        block = {"обновляется": False, "без-перемен-сек": 400, "с": "28.12 17:54"}
        self.write_state(screen=block)
        self.assertEqual(self.call("/health")[1]["hands"]["screen"], block)
        self.write_state(screen="мусор")
        self.assertIsNone(self.call("/health")[1]["hands"]["screen"])

    def test_health_queue_counts_requests(self):
        self.write_state()
        params = {"port": 2}
        for n in (1, 2):
            appr = hands_approval("port.start", params, request_id=f"q{n}")
            self.assertEqual(self.call("/hands/port.start", {"params": params, "approval": appr},
                                       method="POST")[0], 200)
        self.assertEqual(self.call("/health")[1]["hands"]["queue"], 2)
        self.assertTrue(self.call("/health")[1]["exec_approval"])


if __name__ == "__main__":
    unittest.main()
