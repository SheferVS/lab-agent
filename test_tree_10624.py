"""Опись `/tree` и папки «$…» (задача 10624).

29.12.2026, К46975, LAB-VLAD: общий `GET /tree` папки H:\\46975_data\\udal_rest отдал 1 006 файлов, а запрос прямо в
`_удалённые\\$RECYCLE.BIN` — ещё 951, которых в общей описи не было. Раскладка ниже — как там: корзина тома клиента
внутри папки данных, в ней файлы и своя папка «$R…».
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agent  # noqa: E402
import datapool  # noqa: E402


def _data(tmp_path: Path) -> Path:
    base = tmp_path / "46975_data"
    for rel, size in (("status.json", 10), ("_удалённые/Август/C0001.MP4", 100),
                      ("_удалённые/$RECYCLE.BIN/$I047S9A.MOV", 7), ("_удалённые/$RECYCLE.BIN/$RCH0IN5/C0002.MP4", 1000),
                      ("_удалённые/$RECYCLE.BIN/$RCH0IN5/видео/C0003.MP4", 5000)):
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * size)
    return base


def test_recycle_bin_inside_data_is_listed(tmp_path):
    base = _data(tmp_path)
    got = agent.scan_tree(base)
    rels = {f["rel"].replace("\\", "/") for f in got["files"]}
    assert "_удалённые/$RECYCLE.BIN/$RCH0IN5/видео/C0003.MP4" in rels
    assert (got["count"], got["bytes"], got["skipped_dirs"], got["unreadable"]) == (5, 6117, [], 0)


def test_listing_agrees_with_disk_index(tmp_path):
    """Второй счёт того же агента (`tree_totals`, им же сверяется копия) обязан сойтись с описью."""
    base = _data(tmp_path)
    got = agent.scan_tree(base)
    assert datapool.tree_totals(str(base))[:2] == (got["count"], got["bytes"])


def test_volume_root_skips_station_bin_and_says_so(tmp_path, monkeypatch):
    base = _data(tmp_path)
    (tmp_path / "$RECYCLE.BIN").mkdir()
    (tmp_path / "$RECYCLE.BIN" / "station.tmp").write_bytes(b"zz")
    monkeypatch.setattr(agent, "_is_volume_root", lambda p: p == tmp_path)
    got = agent.scan_tree(tmp_path)
    assert got["skipped_dirs"] == ["$RECYCLE.BIN"]
    assert got["count"] == agent.scan_tree(base)["count"] == 5     # корзина станции — нет, корзина клиента внутри — да


def test_is_volume_root():
    here = Path(__file__).resolve()
    assert agent._is_volume_root(Path(here.anchor)) and not agent._is_volume_root(here.parent)


def test_unreadable_is_counted(tmp_path, monkeypatch):
    base = _data(tmp_path)
    real = Path.stat

    def stat(self, **kw):
        if self.name == "C0001.MP4":
            raise OSError("нет доступа")
        return real(self, **kw)

    monkeypatch.setattr(Path, "stat", stat)
    got = agent.scan_tree(base)
    assert (got["count"], got["unreadable"]) == (4, 1)
