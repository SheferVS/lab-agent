"""Индекс дисков на каталоге в миллионы файлов (5306, LAB-VLAD 05.12.2026): python -m pytest test_datapool_scandir.py

Папка заказа 45685 на G: держала 7 464 822 куска img<LBA>.bin в одном каталоге. list(os.scandir()) собирал их в
память (пик агента 8,7 ГБ), листинг под идущим снятием шёл минутами, проход обрывался по SCAN_BUDGET_SEC, и из
индекса выпадали целые тома (60 папок из 202). Огромный каталог здесь — подмена os.scandir генератором: писать
миллион файлов на диск в тесте незачем, проверяется именно то, что код не держит их списком.
"""
import os
import sys
import tracemalloc

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import datapool as D  # noqa: E402


class _Stat:
    def __init__(self, size, mtime):
        self.st_size, self.st_mtime = size, mtime


class _Entry:
    """Запись каталога без диска: то, что datapool берёт у os.DirEntry."""

    def __init__(self, folder, name, *, is_dir=False, size=1 << 20, mtime=1_700_000_000.0):
        self.name, self.path = name, os.path.join(folder, name)
        self._dir, self._st = is_dir, _Stat(size, mtime)

    def is_dir(self, follow_symlinks=True):
        return self._dir

    def is_file(self, follow_symlinks=True):
        return not self._dir

    def stat(self, follow_symlinks=True):
        return self._st


class _Scan:
    """Контекст os.scandir над генератором — записи появляются по одной и нигде не копятся."""

    def __init__(self, gen):
        self.gen, self.closed = gen, False

    def __enter__(self):
        return self.gen

    def __exit__(self, *exc):
        self.closed = True
        return False

    def __iter__(self):
        return self.gen


def _fake_fs(monkeypatch, tree, counters=None):
    """os.scandir по словарю {каталог: функция → генератор записей}. Остальное — настоящая ФС."""
    real = os.scandir

    def scandir(path="."):
        key = os.path.normcase(os.fspath(path))
        for folder, make in tree.items():
            if os.path.normcase(folder) == key:
                if counters is not None:
                    counters[folder] = counters.get(folder, 0) + 1
                return _Scan(make())
        return real(path)
    monkeypatch.setattr(D.os, "scandir", scandir)


def _chunks(folder, n, with_map=True):
    def gen():
        if with_map:
            yield _Entry(folder, "Head.map", size=4096)
        for i in range(n):
            yield _Entry(folder, "img%010d.bin" % (i * 2048), size=1 << 20)
    return gen


def test_million_chunk_dir_is_not_kept_in_memory(monkeypatch, tmp_path):
    """Каталог в миллион кусков: память не растёт списком записей, предел — «больше N», а не обрыв."""
    order = str(tmp_path / "45685")
    os.mkdir(order)
    _fake_fs(monkeypatch, {order: _chunks(order, 1_000_000)})
    monkeypatch.setattr(D, "MAX_DIR_ENTRIES", 2_000_000)          # дочитать весь миллион
    tracemalloc.start()
    try:
        rec, subdirs = D.describe(order, depth=1, volume="G")
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    chunks = [i for i in rec["images"] if i["kind"] == "pc3000-chunks"]
    assert chunks[0]["files"] == 1_000_000 and chunks[0]["bytes"] == 1_000_000 << 20
    # список из миллиона DirEntry-подобных записей — сотни МБ; потоком — единицы МБ
    assert peak < 20 * 1024 * 1024, "пик %d байт — записи копятся списком" % peak
    assert subdirs == []


def test_entries_limit_marks_partial_and_stops_reading(monkeypatch, tmp_path):
    order = str(tmp_path / "45685")
    os.mkdir(order)
    read = {"n": 0}

    def gen():
        yield _Entry(order, "Head.map", size=4096)
        for i in range(10_000_000):
            read["n"] += 1
            yield _Entry(order, "img%010d.bin" % i)
    _fake_fs(monkeypatch, {order: gen})
    monkeypatch.setattr(D, "MAX_DIR_ENTRIES", 5_000)
    rec, _ = D.describe(order, depth=1, volume="G")
    chunks = [i for i in rec["images"] if i["kind"] == "pc3000-chunks"][0]
    assert chunks["partial"] is True and chunks["entries_more_than"] == 5_000
    assert chunks["files"] == 4_999                                  # + Head.map = 5 000 записей
    assert rec["entries_truncated"] == {"limit": 5_000, "where": [""]}
    assert read["n"] < 5_010                                          # дальше предела не читали


def test_huge_subdir_does_not_cut_the_pass(monkeypatch, tmp_path):
    """Огромная папка на одном томе — проход доходит до конца, папки остальных томов на месте."""
    g, h = tmp_path / "G", tmp_path / "H"
    (g / "45685" / "img").mkdir(parents=True)
    (g / "45685" / "task.info").write_text("Source -PC3000 SATA0\nDestin -Image", encoding="cp1251")
    (h / "46000_data").mkdir(parents=True)
    (h / "46001").mkdir()
    big = str(g / "45685" / "img")
    _fake_fs(monkeypatch, {big: _chunks(big, 300_000)})
    monkeypatch.setattr(D, "MAX_DIR_ENTRIES", 1_000)
    vols = [{"letter": "G", "root": str(g), "type": "fixed", "ready": True},
            {"letter": "H", "root": str(h), "type": "fixed", "ready": True}]
    data = D.scan(vols)
    names = sorted(f["name"] for f in data["folders"])
    assert names == ["45685", "46000_data", "46001"]
    assert data["errors"] == []
    rec = [f for f in data["folders"] if f["name"] == "45685"][0]
    assert rec["entries_truncated"]["where"] == ["img"]
    assert rec["images"][0]["partial"] is True


def test_budget_cut_keeps_collected_volumes(monkeypatch, tmp_path):
    """Обрыв по времени: что собрано до него — в индексе, причина — в errors."""
    g, h = tmp_path / "G", tmp_path / "H"
    for i in range(3):
        (g / ("4600%d" % i)).mkdir(parents=True)
    (h / "47000").mkdir(parents=True)
    clock = {"t": 0.0}

    def mono():
        clock["t"] += 1.0
        return clock["t"]
    monkeypatch.setattr(D.time, "monotonic", mono)
    vols = [{"letter": "G", "root": str(g), "type": "fixed", "ready": True},
            {"letter": "H", "root": str(h), "type": "fixed", "ready": True}]
    data = D.scan(vols, budget_sec=2.5)
    assert 1 <= len(data["folders"]) < 4
    assert all(f["volume"] == "G" for f in data["folders"])
    assert data["errors"] and "предел времени" in data["errors"][0]


def test_store_files_streams_and_limits(monkeypatch, tmp_path):
    store = str(tmp_path / "DSFStor.dsf")
    os.mkdir(store)

    def gen():
        for i in range(50_000):
            yield _Entry(store, "DSFData_%05d.dsf" % i, size=10)
    _fake_fs(monkeypatch, {store: gen})
    assert D._store_files(store, "dsfdata_", ".dsf", limit=None) == {"files": 50_000, "bytes": 500_000}
    part = D._store_files(store, "dsfdata_", ".dsf", limit=1_000)
    assert part == {"files": 1_000, "bytes": 10_000, "partial": True, "entries_more_than": 1_000}


def test_dir_size_streams_million(monkeypatch, tmp_path):
    big = str(tmp_path / "45685")
    os.mkdir(big)
    _fake_fs(monkeypatch, {big: _chunks(big, 1_000_000, with_map=False)})
    tracemalloc.start()
    try:
        res = D.dir_size(big, pause_each=0, max_sec=None)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert res == {"files_total": 1_000_000, "bytes_total": 1_000_000 << 20, "partial": False, "error": None}
    assert peak < 20 * 1024 * 1024, "пик %d байт" % peak


def test_rmtree_safe_batches(monkeypatch, tmp_path):
    """Корзина удаляет пачками: каждый листинг — не больше RM_BATCH записей, дерево уходит целиком."""
    d = tmp_path / "45685"
    d.mkdir()
    for i in range(25):
        (d / ("img%03d.bin" % i)).write_bytes(b"x")
    (d / "sub").mkdir()
    (d / "sub" / "a.bin").write_bytes(b"y")
    monkeypatch.setattr(D, "RM_BATCH", 7)
    D.rmtree_safe(str(d))
    assert not d.exists()


def test_images_in_same_as_before(tmp_path):
    """_images_in по готовым записям — та же легенда, что до 5306."""
    d = tmp_path / "t"
    d.mkdir()
    (d / "Head.map").write_bytes(b"m")
    for i in range(3):
        (d / ("img%d.bin" % i)).write_bytes(b"x" * 10)
    (d / "DataFile_0001.deff").write_bytes(b"z" * 5)
    with os.scandir(d) as it:
        got = D._images_in(list(it))
    assert {"kind": "pc3000-chunks", "files": 3, "bytes": 30} in got
    assert {"kind": "deff", "files": 1, "bytes": 5} in got
