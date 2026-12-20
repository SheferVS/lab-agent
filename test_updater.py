"""Обновлятор без сети и без планировщика: подменяем GitHub, перезапуск и /health. Проверяем, что
плохая версия откатывается, хорошая встаёт, agent.ini не трогается. python -m pytest tools/lab_agent/test_updater.py"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import updater as U  # noqa: E402


def _setup(tmp_path, monkeypatch, *, health_commit=None, bad_code=False):
    monkeypatch.setattr(U, "HERE", tmp_path)
    (tmp_path / "agent.py").write_text("VERSION = '1.2'\n", encoding="utf-8")
    (tmp_path / "agent.ini").write_text("[agent]\ntoken=x\n", encoding="utf-8")
    (tmp_path / "REVISION").write_text("a" * 40, encoding="utf-8")
    new = "b" * 40
    monkeypatch.setattr(U, "remote_sha", lambda repo, br: new)
    monkeypatch.setattr(U, "commit_authors", lambda repo, sha: ("SheferVS", "SheferVS"))
    body = b"def (:\n" if bad_code else b"VERSION = '1.3'\n"
    monkeypatch.setattr(U, "fetch_release", lambda repo, sha: {"agent.py": body, "screen.py": b"x = 1\n"})
    restarts = []
    monkeypatch.setattr(U, "restart", lambda task: restarts.append(task))
    monkeypatch.setattr(U, "health", lambda cfg, wait=60: {"ok": True, "version": "1.3",
                                                           "commit": (health_commit or new)[:12]})
    return new, restarts


def test_good_release_installed(tmp_path, monkeypatch):
    new, restarts = _setup(tmp_path, monkeypatch)
    msg = U.run_once({"port": 1, "token": "x"}, {"repo": "r", "agent_task": "lab_agent"})
    assert "установлена 1.3" in msg
    assert (tmp_path / "REVISION").read_text() == new and "1.3" in (tmp_path / "agent.py").read_text()
    assert (tmp_path / "agent.ini").read_text().startswith("[agent]") and restarts == ["lab_agent", ""]
    assert U.run_once({}, {"repo": "r"}).startswith("стоит последняя")


def test_agent_not_up_rolls_back_and_marks_bad(tmp_path, monkeypatch):
    new, restarts = _setup(tmp_path, monkeypatch, health_commit="c" * 40)
    msg = U.run_once({"port": 1, "token": "x"}, {"repo": "r", "agent_task": "lab_agent"})
    assert "откатили" in msg
    assert "1.2" in (tmp_path / "agent.py").read_text() and (tmp_path / "REVISION").read_text() == "a" * 40
    assert new in U.load_state()["bad"] and restarts.count("lab_agent") == 2
    assert "уже откатывали" in U.run_once({}, {"repo": "r"})


def test_broken_code_never_installed(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch, bad_code=True)
    msg = U.run_once({"port": 1, "token": "x"}, {"repo": "r"})
    assert "не взят" in msg and "1.2" in (tmp_path / "agent.py").read_text()


def test_auto_off_only_reports(tmp_path, monkeypatch):
    new, restarts = _setup(tmp_path, monkeypatch)
    msg = U.run_once({"port": 1, "token": "x"}, {"repo": "r", "auto": "false"})
    assert "не ставлю" in msg and "1.2" in (tmp_path / "agent.py").read_text() and restarts == []
    assert U.load_state()["available"] == new


def test_foreign_author_rejected(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(U, "commit_authors", lambda repo, sha: ("stranger", "SheferVS"))
    msg = U.run_once({"port": 1, "token": "x"}, {"repo": "r"})
    assert "stranger" in msg and "1.2" in (tmp_path / "agent.py").read_text()


def test_only_own_files_touched(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    (tmp_path / "runner.py").write_text("RUNNER", encoding="utf-8")
    (tmp_path / "README.md").write_text("станционный", encoding="utf-8")
    monkeypatch.setattr(U, "fetch_release", lambda repo, sha: {"agent.py": b"VERSION = '1.3'\n"})
    U.run_once({"port": 1, "token": "x"}, {"repo": "r"})
    assert (tmp_path / "runner.py").read_text() == "RUNNER"
    assert (tmp_path / "README.md").read_text(encoding="utf-8") == "станционный"


def test_web_flow_merge_allowed_only_for_own_author():
    allowed = {"SheferVS"}
    assert U.author_ok(("SheferVS", "web-flow"), allowed)
    assert not U.author_ok(("stranger", "web-flow"), allowed)
    assert not U.author_ok(("", "SheferVS"), allowed)


def test_new_file_arrives_on_second_pass_once(tmp_path, monkeypatch):
    """1.3 → 1.4: прежний обновлятор ставит только agent.py/updater.py, datapool.py докладывает новый — один раз."""
    new, restarts = _setup(tmp_path, monkeypatch)
    (tmp_path / "REVISION").write_text(new, encoding="utf-8")          # версию уже поставил прежний обновлятор
    monkeypatch.setattr(U, "fetch_release", lambda repo, sha: {f: b"VERSION = '1.4'\n" for f in U.FILES})
    msg = U.run_once({"port": 1, "token": "x"}, {"repo": "r", "agent_task": "lab_agent"})
    assert "установлена" in msg and (tmp_path / "datapool.py").exists()
    assert U.run_once({}, {"repo": "r"}).startswith("стоит последняя")  # всё на месте — второй раз не ставим


def _old_to_new_files(tmp_path, monkeypatch, *, release_files):
    """Станция после первой установки прежним обновлятором: REVISION = sha, agent.py/updater.py новые, rlab.py и
    station_update.py нет, а прежний установщик уже записал в состояние healed = sha (LAB-VLAD 02.12, #4803)."""
    new, restarts = _setup(tmp_path, monkeypatch)
    (tmp_path / "REVISION").write_text(new, encoding="utf-8")
    for f in ("agent.py", "screen.py", "screen_helper.py", "updater.py", "datapool.py", "listings.py", "pc3000mon.py"):
        (tmp_path / f).write_text("X = 1\n", encoding="utf-8")
    (tmp_path / "updater_state.json").write_text(json.dumps({"current": new, "healed": new}), encoding="utf-8")
    monkeypatch.setattr(U, "fetch_release", lambda repo, sha: {f: b"VERSION = '1.7'\n" for f in release_files})
    return new, restarts


def test_old_files_to_new_files_heals_despite_old_healed_key(tmp_path, monkeypatch):
    """Прежний установщик записал healed = sha — второй проход всё равно докладывает rlab.py и station_update.py."""
    new, restarts = _old_to_new_files(tmp_path, monkeypatch, release_files=U.FILES)
    assert not (tmp_path / "rlab.py").exists()
    msg = U.run_once({"port": 1, "token": "x"}, {"repo": "r", "agent_task": "lab_agent"})
    assert msg.startswith("установлена") and (tmp_path / "rlab.py").exists() and (tmp_path / "station_update.py").exists()
    st = U.load_state()
    assert "healed" not in st and "healed_for" not in st             # всё приехало — метки нет
    assert U.run_once({}, {"repo": "r"}).startswith("стоит последняя") and restarts == ["lab_agent", ""]


def test_file_missing_in_release_is_retried_once_per_missing_set(tmp_path, monkeypatch):
    """Нет файла и в самом релизе: ставим один раз, дальше «стоит последняя» — без перезапуска агента каждые 5 минут."""
    new, restarts = _old_to_new_files(tmp_path, monkeypatch, release_files=[f for f in U.FILES if f != "rlab.py"])
    assert U.run_once({"port": 1, "token": "x"}, {"repo": "r", "agent_task": "lab_agent"}).startswith("установлена")
    assert U.load_state()["healed_for"] == {"sha": new, "missing": ["rlab.py"]}
    assert U.run_once({}, {"repo": "r"}).startswith("стоит последняя")
    assert restarts == ["lab_agent", ""]
    # в релизе появился rlab.py — тот же sha невозможен, но набор недостающих изменился бы: метка не совпадёт
    (tmp_path / "station_update.py").unlink()
    assert U.run_once({"port": 1, "token": "x"}, {"repo": "r", "agent_task": "lab_agent"}).startswith("установлена")


def test_normal_install_writes_no_heal_mark(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(U, "fetch_release", lambda repo, sha: {f: b"VERSION = '1.3'\n" for f in U.FILES})
    U.run_once({"port": 1, "token": "x"}, {"repo": "r"})
    st = U.load_state()
    assert "healed" not in st and "healed_for" not in st
