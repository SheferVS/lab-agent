"""Выгрузка папки на шару выдачи (агент 1.11, #6442): python -m pytest tools/lab_agent/test_delivery_copier.py

Папки настоящие (временный каталог pytest): «шара» — локальная папка, имя учётки пустое, поэтому `_connect` ничего не
делает. Чем тест отличается от кода: файлы создаются отдельно от Copier и сверяются побайтно (содержимое, время), а
не тем же счётчиком, которым считает копия. Чего не доказывает: что `net use` и запись на настоящую шару Synology из
сессии агента («без входа», S4U) проходят — это проверяется на станции, на живой папке.
"""
import hashlib
import json
import os
import sys
import threading
import time
import unicodedata
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import datapool as D  # noqa: E402


def _wait(c: D.Copier, cid: str, states=("done", "failed", "cancelled"), timeout=30.0) -> dict:
    end = time.time() + timeout
    while time.time() < end:
        it = c.get(cid)
        if it and it["state"] in states:
            return it
        time.sleep(0.05)
    raise AssertionError(f"копия не дошла до {states}: {c.get(cid)}")


def _src(tmp_path: Path, files: dict[str, bytes], name="46738_data") -> Path:
    d = tmp_path / "src" / name
    for rel, body in files.items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(body)
        old = time.time() - 3600
        os.utime(p, (old, old))
    return d


def _copier(tmp_path: Path, src: Path, **kw) -> D.Copier:
    dst = tmp_path / "share"
    dst.mkdir(exist_ok=True)
    kw.setdefault("retry_pause", 0.01)
    return D.Copier(tmp_path / "copies.json", root=str(dst), allowed_fn=lambda: {os.path.normcase(str(src))},
                    fresh_sec=0, **kw)


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_copier_copies_all_files_threaded(tmp_path):
    files = {f"sub{i % 5}/f{i}.bin": os.urandom(1000 + i) for i in range(60)}
    files["корень.txt"] = b"x" * 10
    src = _src(tmp_path, files)
    c = _copier(tmp_path, src, threads=8)
    seen_threads: set[str] = set()
    real = c._copy_one

    def spy(*a, **k):
        seen_threads.add(threading.current_thread().name)
        time.sleep(0.01)                       # чтобы потоки пересеклись
        return real(*a, **k)

    c._copy_one = spy
    rec, err = c.start(str(src), ref="77")
    assert err is None and rec["ref"] == "77"
    it = _wait(c, rec["id"])
    assert it["state"] == "done", it
    assert it["verify"]["ok"] and it["verify"]["dst_files"] == 61 and it["files_done"] == 61
    assert it["bytes_done"] == it["bytes_total"] == sum(len(b) for b in files.values())
    assert len(seen_threads) > 1, "копия шла одним потоком"
    for rel, body in files.items():
        got = Path(c.root) / src.name / rel
        assert got.read_bytes() == body
        assert abs(got.stat().st_mtime - (src / rel).stat().st_mtime) < 2.1      # время источника
    assert not list(Path(c.root).rglob("*" + D.Copier.PART))


def test_copier_resume_skips_same_and_overwrites_part(tmp_path):
    files = {"a.bin": os.urandom(5000), "b.bin": os.urandom(7000), "c/d.bin": os.urandom(3000)}
    src = _src(tmp_path, files)
    c = _copier(tmp_path, src)
    dst = Path(c.root) / src.name
    # первый проход «оборвался»: a.bin лёг целиком (с временем источника), b.bin — обрубок во временном файле
    (dst / "c").mkdir(parents=True)
    (dst / "a.bin").write_bytes(files["a.bin"])
    mt = (src / "a.bin").stat().st_mtime
    os.utime(dst / "a.bin", (mt, mt))
    (dst / ("b.bin" + D.Copier.PART)).write_bytes(b"obrubok")
    marker = os.stat(dst / "a.bin").st_ino
    rec, _ = c.start(str(src))
    it = _wait(c, rec["id"])
    assert it["state"] == "done" and it["skipped"] == 1, it
    assert (dst / "b.bin").read_bytes() == files["b.bin"]
    assert os.stat(dst / "a.bin").st_ino == marker, "готовый файл перезаписан"
    assert not list(dst.rglob("*" + D.Copier.PART))


def test_copier_cancel_leaves_no_part_files(tmp_path):
    files = {f"f{i}.bin": os.urandom(40_000) for i in range(30)}
    src = _src(tmp_path, files)
    c = _copier(tmp_path, src, threads=4)
    c.CHUNK = 4096                                  # много кусков на файл — отмена застаёт файлы посередине
    started = threading.Event()
    real = c._copy_one

    def slow(*a, **k):
        started.set()
        time.sleep(0.05)
        return real(*a, **k)

    c._copy_one = slow
    rec, _ = c.start(str(src))
    assert started.wait(10)
    got, err = c.cancel(rec["id"])
    assert err is None and got["cancel_requested"] is True
    it = _wait(c, rec["id"])
    assert it["state"] == "cancelled" and it["finished_at"], it
    dst = Path(c.root) / src.name
    assert not list(dst.rglob("*" + D.Copier.PART)), "после отмены остались временные файлы"
    for f in dst.rglob("*"):                        # то, что успело лечь, — целые файлы
        if f.is_file():
            assert f.read_bytes() == files[f.name]
    assert all((src / rel).exists() for rel in files), "источник тронут"
    assert c.cancel("нет такой")[1] == "no such copy"
    assert c.cancel(rec["id"])[0]["state"] == "cancelled"        # повтор на законченной — как есть


def test_copier_nfc_names(tmp_path):
    nfd = unicodedata.normalize("NFD", "Приложение й.docx")
    assert nfd != unicodedata.normalize("NFC", nfd)
    src = _src(tmp_path, {nfd: b"docx", "sub/" + nfd: b"inner"})
    c = _copier(tmp_path, src)
    rec, _ = c.start(str(src))
    it = _wait(c, rec["id"])
    assert it["state"] == "done" and it["verify"]["ok"], it
    names = sorted(os.listdir(Path(c.root) / src.name))
    assert unicodedata.normalize("NFC", nfd) in names and nfd not in names, names


def test_two_names_one_nfc_name_refused_before_copy(tmp_path):
    nfd = unicodedata.normalize("NFD", "й.txt")
    nfc = unicodedata.normalize("NFC", "й.txt")
    if os.path.normcase(nfd) == os.path.normcase(nfc):
        pytest.skip("файловая система не различает формы Юникода")
    src = _src(tmp_path, {nfd: b"1", nfc: b"2"})
    c = _copier(tmp_path, src)
    rec, _ = c.start(str(src))
    it = _wait(c, rec["id"])
    if len(os.listdir(src)) < 2:
        pytest.skip("файловая система склеила имена")
    assert it["state"] == "failed" and "одним именем" in it["error"], it
    assert not list((Path(c.root) / src.name).rglob("*")) if (Path(c.root) / src.name).exists() else True


def test_failed_file_retried_then_reported(tmp_path):
    src = _src(tmp_path, {"ok.bin": b"1" * 100, "bad.bin": b"2" * 100})
    c = _copier(tmp_path, src, threads=2)
    calls = {"n": 0}
    real_replace = os.replace

    def flaky(a, b):
        if str(b).endswith("bad.bin"):
            calls["n"] += 1
            raise OSError("шара моргнула")
        return real_replace(a, b)

    D.os.replace = flaky
    try:
        rec, _ = c.start(str(src))
        it = _wait(c, rec["id"])
    finally:
        D.os.replace = real_replace
    assert calls["n"] == D.Copier.TRIES, "три попытки на файл"
    assert it["state"] == "failed" and it["verify"]["mismatch"] == ["bad.bin"], it
    assert it["errors"] and "bad.bin" in it["errors"][0]
    assert (Path(c.root) / src.name / "ok.bin").exists()
    assert not list((Path(c.root) / src.name).rglob("*" + D.Copier.PART))


def test_speed_and_eta_reported(tmp_path):
    src = _src(tmp_path, {f"f{i}.bin": os.urandom(20_000) for i in range(20)})
    c = _copier(tmp_path, src, threads=1)
    c.PROGRESS_EVERY = 0.05
    real = c._copy_one

    def slow(*a, **k):
        time.sleep(0.05)
        return real(*a, **k)

    c._copy_one = slow
    rec, _ = c.start(str(src))
    seen = []
    end = time.time() + 20
    while time.time() < end:
        it = c.get(rec["id"])
        if it["state"] == "copying" and it.get("bps"):
            seen.append((it["bps"], it["eta_sec"]))
        if it["state"] in ("done", "failed"):
            break
        time.sleep(0.03)
    assert seen and all(b > 0 for b, _e in seen), "скорость не показана"
    assert any(e is not None for _b, e in seen), "прогноз не показан"
    assert _wait(c, rec["id"])["state"] == "done"


def test_configure_persists_and_hides_password(tmp_path, caplog):
    src = _src(tmp_path, {"a.bin": b"1"})
    setup = tmp_path / "delivery.json"
    c = D.Copier(tmp_path / "copies.json", root="", allowed_fn=lambda: set(), setup_path=setup)
    assert c.setup_info()["source"] == "none" and c.start(str(src))[1]       # шары нет — выгрузки нет
    secret = "S3kret-пароль"
    with caplog.at_level("DEBUG"):
        info = c.configure("\\\\nas\\web\\", "station_w", secret)
    assert info == {"source": "server", "root": "\\\\nas\\web", "user": "station_w",
                    "key_fp": hashlib.sha256(f"station_w\n{secret}".encode()).hexdigest()[:12]}   # формула сервера
    for blob in (json.dumps(info), json.dumps(c.setup_info()), json.dumps(c.list()), caplog.text):
        assert secret not in blob
    # после перезапуска агента учётка на месте и главнее agent.ini
    c2 = D.Copier(tmp_path / "copies.json", root="\\\\old\\share", user="ini_user", password="ini_pass",
                  allowed_fn=lambda: set(), setup_path=setup)
    assert c2.setup_info()["source"] == "server" and c2.user == "station_w" and c2.password == secret
    # без файла — agent.ini
    c3 = D.Copier(tmp_path / "c3.json", root="\\\\old\\share", user="ini_user", password="p",
                  allowed_fn=lambda: set(), setup_path=tmp_path / "нет.json")
    assert c3.setup_info()["source"] == "ini" and c3.user == "ini_user"
    # отказы: не UNC, без имени, пока идёт выгрузка
    for bad in (("C:\\share", "u", "p"), ("\\\\nas\\web", "", "p"), ("\\\\nas", "u", "p"), ("\\\\nas\\web", "u", "")):
        with pytest.raises(ValueError):
            c.configure(*bad)
    c.items.append({"id": "x", "state": "copying", "src": "s"})
    with pytest.raises(ValueError, match="идёт выгрузка"):
        c.configure("\\\\nas\\web", "u", "p")


def test_agent_health_has_no_password(tmp_path):
    import agent
    setup = tmp_path / "delivery.json"
    saved = agent.COPIER
    try:
        agent.COPIER = D.Copier(tmp_path / "copies.json", root="", allowed_fn=lambda: set(), setup_path=setup)
        agent.COPIER.configure("\\\\nas\\web", "station_w", "Pa55-secret")
        agent.COPIER._probe = {"ok": False, "error": "тест", "root": agent.COPIER.root, "at": "x", "_ts": time.time()}
        h = agent.delivery_health()
        assert h["delivery_setup"]["user"] == "station_w" and h["delivery_setup"]["source"] == "server"
        assert h["delivery_threads"] == 8 and h["delivery_probe"]["ok"] is False
        assert "Pa55-secret" not in json.dumps(h)
        assert tuple(map(int, agent.VERSION.split("."))) >= (1, 11)   # выгрузка 1.11 и всё, что после (сводка 7666)
    finally:
        agent.COPIER = saved


def test_folder_name_on_share_is_nfc(tmp_path):
    """Имя самой папки на шаре — в составной форме, как у сервера (`nas_folder`): иначе сверка сервера не найдёт папку."""
    nfd = unicodedata.normalize("NFD", "К46738_данные_й")
    src = _src(tmp_path, {"a.bin": b"1"}, name=nfd)
    c = _copier(tmp_path, src)
    rec, _ = c.start(str(src))
    assert rec["dst"].endswith(unicodedata.normalize("NFC", nfd)) and not rec["dst"].endswith(nfd)
    assert _wait(c, rec["id"])["state"] == "done"


class _Net:
    """Заглушка `net use`: журнал вызовов и очередь ответов (код, текст)."""

    def __init__(self, replies):
        self.calls, self.replies = [], list(replies)

    def __call__(self, cmd, **kw):
        self.calls.append(list(cmd))
        code, text = self.replies.pop(0) if self.replies else (0, "")
        return type("R", (), {"returncode": code, "stdout": text.encode("cp866"), "stderr": b""})()


def _net_copier(tmp_path: Path, **kw) -> D.Copier:
    return D.Copier(tmp_path / "copies.json", root="\\\\nas\\web", user="station_w", password="x", **kw)


def test_connect_1219_reconnects_when_idle(tmp_path, monkeypatch):
    """Подключение к серверу уже есть (1219), копий нет — старое снимаем и входим своей учёткой: запись не пойдёт
    под чужой."""
    net = _Net([(2, "Системная ошибка 1219"), (0, ""), (0, "")])
    monkeypatch.setattr(D.subprocess, "run", net)
    _net_copier(tmp_path)._connect()
    assert [c[3] for c in net.calls] == ["x", "/delete", "x"] and net.calls[1][:3] == ["net", "use", "\\\\nas\\web"]


def test_connect_1219_keeps_connection_while_copy_runs(tmp_path, monkeypatch):
    """Идёт другая копия — соединение не рвём (она пишет через него)."""
    net = _Net([(2, "Системная ошибка 1219"), (2, "Системная ошибка 1219"), (0, ""), (0, "")])
    monkeypatch.setattr(D.subprocess, "run", net)
    c = _net_copier(tmp_path)
    c.items.append({"id": "busy", "state": "copying"})
    c._connect()
    assert len(net.calls) == 1
    c._connect("busy")                       # сама подключающаяся копия «занятостью» не считается
    assert any("/delete" in x for x in net.calls)


def test_connect_other_error_raises_without_password_in_message(tmp_path, monkeypatch):
    monkeypatch.setattr(D.subprocess, "run", _Net([(2, "Системная ошибка 1326: неверное имя или пароль")]))
    with pytest.raises(RuntimeError) as e:
        _net_copier(tmp_path)._connect()
    assert "1326" in str(e.value) and "x\\" not in str(e.value)
