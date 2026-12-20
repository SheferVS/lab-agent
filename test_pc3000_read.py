"""Задачи PC-3000 на системном томе — серверу на чтение (задача 6028).

09.12.2026 на LAB-2 индекс `/disks` видел 535 папок задач в C:\\Program Files (x86)\\ACE Lab\\PC-3000*\\Bin (в т.ч.
PC-3000\\Bin\\46762), а `GET /tree` по ним отвечал 400 «path not allowed or not a directory»: C: нет в `data_roots`.
Виктор 09.12 ~16:46: «Открыть папки PC-3000» — только чтение папок задач; Windows, профили и ключи станции закрыты.

Bin здесь — как у настоящей установки (C:\\Program Files\\ACE Lab\\PC-3000\\Bin на машине владельца, 17.12): задачи с
номером (45795, 45825-usb), `!Profiles`, `Repository`, файлы программы в самом Bin. Сервер агента — настоящий
(`agent.Handler`), запросы — те же GET, что шлёт бэк.
"""
import json
import os
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agent  # noqa: E402
import datapool  # noqa: E402

TOKEN = "c" * 40
INFO = "ST1000DM003 recovery\r\nSource -PC3000 SATA1\r\n    ST1000DM003-1CH162 CC47 Z1D5ABCD\r\nDestin -DE-Storage\r\n"


@pytest.fixture()
def station(tmp_path, monkeypatch):
    """Станция: корень данных D-подобный и системный том с PC-3000\\Bin."""
    data = tmp_path / "D"
    (data / "46800").mkdir(parents=True)
    (data / "46800" / "list.acerep").write_bytes(b"x" * 10)

    sysvol = tmp_path / "C"
    bin_ = sysvol / "Program Files (x86)" / "ACE Lab" / "PC-3000" / "Bin"
    t = bin_ / "46762"
    (t / "DSFStor.dsf").mkdir(parents=True)
    (t / "task.info").write_bytes(INFO.encode("cp1251"))
    (t / "Task.fdb").write_bytes(b"F" * 300)
    (t / "46762-2.acerep").write_bytes(b"<acerep/>")
    (t / "!backup").mkdir()
    (t / "!backup" / "task.info").write_bytes(INFO.encode("cp1251"))
    (bin_ / "45825-usb").mkdir()
    (bin_ / "45825-usb" / "Stat_0.txt").write_text("0 100", encoding="ascii")
    named = bin_ / "Seagate_test"                     # задача без номера — по паспорту
    named.mkdir()
    (named / "task.info").write_bytes(INFO.encode("cp1251"))
    (bin_ / "!Profiles" / "ST").mkdir(parents=True)  # профили — закрыты
    (bin_ / "!Profiles" / "ST" / "task.info").write_bytes(INFO.encode("cp1251"))
    (bin_ / "Repository").mkdir()
    (bin_ / "Repository" / "fw.bin").write_bytes(b"R")
    (bin_ / "Utils").mkdir()                          # не задача: ни номера, ни паспорта
    (bin_ / "Utils" / "u.dll").write_bytes(b"U")
    (bin_ / "PC3000.exe").write_bytes(b"MZ")
    (bin_ / "license.key").write_bytes(b"KEY")
    (sysvol / "Windows").mkdir()
    (sysvol / "Windows" / "secret.txt").write_bytes(b"S")

    was = dict(agent.CONFIG)
    agent.CONFIG.clear()
    agent.CONFIG.update(token=TOKEN, data_roots=str(data))
    monkeypatch.setattr(datapool, "pc3000_task_roots", lambda: [(str(bin_), "PC-3000")])
    monkeypatch.setattr(agent, "_PC3000_BINS", {"at": None, "bins": []}, raising=False)
    server = ThreadingHTTPServer(("127.0.0.1", 0), agent.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield {"port": server.server_address[1], "bin": bin_, "task": t, "sys": sysvol, "data": data}
    finally:
        server.shutdown()
        server.server_close()
        agent.CONFIG.clear()
        agent.CONFIG.update(was)


def get(st, route, path=None):
    url = f"http://127.0.0.1:{st['port']}{route}"
    if path is not None:
        url += "?" + urllib.parse.urlencode({"path": str(path)})
    req = urllib.request.Request(url)
    req.add_header("Authorization", f"Bearer {TOKEN}")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_опись_папки_задачи_в_bin_отдаётся(station):
    code, body = get(station, "/tree", station["task"])
    assert code == 200, body
    data = json.loads(body)
    rels = sorted(f["rel"] for f in data["files"])
    assert rels == ["!backup\\task.info", "46762-2.acerep", "Task.fdb", "task.info"] or \
        rels == ["!backup/task.info", "46762-2.acerep", "Task.fdb", "task.info"]
    assert data["count"] == 4


def test_файл_задачи_отдаётся_и_из_подпапки(station):
    code, body = get(station, "/file", station["task"] / "46762-2.acerep")
    assert (code, body) == (200, b"<acerep/>")
    code, body = get(station, "/file", station["bin"] / "45825-usb" / "Stat_0.txt")
    assert (code, body) == (200, b"0 100")
    code, _ = get(station, "/tree", station["bin"] / "Seagate_test")      # без номера, по паспорту
    assert code == 200


@pytest.mark.parametrize("rel", ["", "!Profiles", "!Profiles\\ST", "Repository", "Utils"])
def test_bin_и_служебное_pc3000_закрыты(station, rel):
    code, body = get(station, "/tree", station["bin"] / rel if rel else station["bin"])
    assert code == 400, body
    assert json.loads(body)["error"] == "path not allowed or not a directory"


@pytest.mark.parametrize("rel", ["PC3000.exe", "license.key", "Repository\\fw.bin", "Utils\\u.dll",
                                 "!Profiles\\ST\\task.info"])
def test_файлы_программы_и_ключи_закрыты(station, rel):
    code, body = get(station, "/file", station["bin"] / rel)
    assert code == 400, body


def test_остальной_системный_том_закрыт_и_точки_не_выводят(station):
    assert get(station, "/tree", station["sys"])[0] == 400
    assert get(station, "/file", station["sys"] / "Windows" / "secret.txt")[0] == 400
    escape = str(station["task"]) + "\\..\\..\\..\\..\\..\\Windows\\secret.txt"
    assert get(station, "/file", escape)[0] == 400
    escape2 = str(station["task"]) + "\\..\\license.key"
    assert get(station, "/file", escape2)[0] == 400


def test_ссылка_из_задачи_наружу_закрыта(station):
    link = station["task"] / "out"
    try:
        os.symlink(station["sys"] / "Windows", link, target_is_directory=True)
    except (OSError, NotImplementedError) as e:
        try:                                      # junction прав не требует — так ссылки и выглядят на станциях
            import _winapi
            _winapi.CreateJunction(str(station["sys"] / "Windows"), str(link))
        except (ImportError, OSError, AttributeError):
            pytest.skip(f"ни симлинк, ни junction не создать: {e}")
    assert link.exists()
    assert get(station, "/tree", link)[0] == 400
    assert get(station, "/file", link / "secret.txt")[0] == 400


def test_корни_данных_работают_как_раньше(station):
    code, body = get(station, "/file", station["data"] / "46800" / "list.acerep")
    assert (code, body) == (200, b"x" * 10)


def test_выключатель_pc3000_read_off(station):
    agent.CONFIG["pc3000_read"] = "off"
    assert get(station, "/tree", station["task"])[0] == 400
    code, body = get(station, "/health")
    assert code == 200 and json.loads(body)["pc3000_read"] == []


def test_health_показывает_открытые_bin(station):
    code, body = get(station, "/health")
    data = json.loads(body)
    assert code == 200 and data["version"] == agent.VERSION
    assert data["pc3000_read"] == [str(station["bin"].resolve())]


def test_удаление_задачи_из_bin_по_прежнему_запрещено(station, tmp_path, monkeypatch):
    """Чтение открыто — корзина и «удалить сразу» на системном томе закрыты как были (#5323)."""
    drive = os.path.splitdrive(str(station["task"]))[0]
    if not drive:
        pytest.skip("нет буквы тома (не Windows)")
    monkeypatch.setenv("SystemDrive", drive)
    trash = datapool.Trash(tmp_path / "trash.json", allowed_fn=lambda: {os.path.normcase(str(station["task"]))})
    path, why = trash.check(str(station["task"]))
    assert path is None and "системном томе" in why


def test_признаки_задачи(station):
    b = station["bin"]
    assert datapool.is_pc3000_task_dir(str(b / "46762"))
    assert datapool.is_pc3000_task_dir(str(b / "45825-usb"))
    assert datapool.is_pc3000_task_dir(str(b / "Seagate_test"))
    for name in ("!Profiles", "Repository", "Utils", "PC3000.exe", "нет-такой"):
        assert not datapool.is_pc3000_task_dir(str(b / name)), name
