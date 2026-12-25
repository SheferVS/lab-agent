"""Версии Recovery Lab на станции (rlab.py, задача 4688).

    python -m pytest test_rlab.py -q          (или python test_rlab.py)

Проверяется то, из-за чего выкатка на станцию опасна: архив мимо папки версий, подменённый архив,
переключение на непроверенную версию, переключение под идущим листингом, откат и то, что прошлая
версия остаётся рядом.
"""
import io
import json
import os
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rlab  # noqa: E402

#: Минимальная «версия Recovery Lab»: файлы, без которых архив не берётся, плюс рабочий построитель.
GOOD_TOOL = "import argparse\nap = argparse.ArgumentParser()\nap.add_argument('--task')\nap.parse_args()\n"
BAD_TOOL = "import nosuchmodule_4688\n"


def make_zip(files, prefix="rlab-test/"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, body in files.items():
            z.writestr(prefix + name, body)
    return buf.getvalue()


def release_files(tool=GOOD_TOOL):
    return {name: "# заглушка\n" for name in rlab.REQUIRED if name != rlab.LISTING_TOOL} | {
        rlab.LISTING_TOOL: tool}


@pytest.fixture()
def rel(tmp_path):
    return rlab.Releases(tmp_path / "rlab")


def test_принимает_и_проверяет_версию(rel):
    data = make_zip(release_files())
    item, err = rel.receive("aaaa1111", data, by="тест")
    assert err is None, err
    assert item["verify"]["ok"], item["verify"]
    assert [c["name"] for c in item["verify"]["checks"]] == ["файлы", "компиляция", "построитель"]
    assert rel.path_of("aaaa1111") is not None
    assert rel.current_ref() == "", "приём не должен сам переключать версию"


def test_версия_без_нужных_файлов_не_берётся(rel):
    item, err = rel.receive("bbbb2222", make_zip({"readme.md": "не Recovery Lab"}))
    assert item is None and "не Recovery Lab" in err


def test_построитель_который_не_запускается_версией_не_становится(rel):
    item, err = rel.receive("cccc3333", make_zip(release_files(tool=BAD_TOOL)))
    assert item is None and "построитель" in err
    assert rel.path_of("cccc3333") is None, "негодная версия не должна лежать как годная"
    bad = list((rel.releases_dir).glob(".bad-cccc3333"))
    assert bad, "негодную версию держим рядом, чтобы было видно, что не так"
    report = json.loads((bad[0] / "release.json").read_text(encoding="utf-8"))
    assert report["verify"]["ok"] is False

    st, err2 = rel.activate("cccc3333")
    assert st is None and "нет" in err2


def test_подменённый_архив_не_раскладывается(rel):
    data = make_zip(release_files())
    item, err = rel.receive("dddd4444", data, sha256="0" * 64)
    assert item is None and "sha256" in err
    assert rel.path_of("dddd4444") is None


@pytest.mark.parametrize("name", ["../agent.py", "C:/windows/system32/evil.py", "a/../../b.py"])
def test_путь_мимо_папки_версий_отказ(rel, name):
    item, err = rel.receive("eeee5555", make_zip(release_files() | {name: "x = 1"}))
    assert item is None and "недопустимое имя" in err


def test_ref_с_путём_отказ(rel):
    item, err = rel.receive("../../evil", make_zip(release_files()))
    assert item is None and "ref:" in err


def test_переключение_и_откат_держат_прошлую_рядом(rel):
    for ref in ("1111aaaa", "2222bbbb"):
        _, err = rel.receive(ref, make_zip(release_files()), by="тест")
        assert err is None, err
    assert rel.activate("1111aaaa", by="тест")[1] is None
    assert rel.activate("2222bbbb", by="тест")[1] is None
    assert (rel.current_ref(), rel.prev_ref()) == ("2222bbbb", "1111aaaa")
    assert rel.listing_tool() == rel.path_of("2222bbbb") / Path(rlab.LISTING_TOOL)

    st, err = rel.rollback(by="тест")
    assert err is None and st["current"] == "1111aaaa"
    assert st["prev"] == "2222bbbb", "откатились — вернуться назад можно тем же откатом"
    assert rel.path_of("2222bbbb") is not None, "прошлая версия обязана остаться на диске"
    assert rel.rollback(by="тест")[0]["current"] == "2222bbbb"

    actions = [j["action"] for j in rel.tail()]
    assert actions.count("activate") == 2 and actions.count("rollback") == 2, actions


def test_текущую_версию_повторная_выкатка_не_перекладывает(rel):
    data = make_zip(release_files())
    assert rel.receive("5555dddd", data)[1] is None
    assert rel.activate("5555dddd")[1] is None
    marker = rel.path_of("5555dddd") / "следы-листинга.txt"
    marker.write_text("по этой версии идёт работа", encoding="utf-8")
    for force in (False, True):
        item, err = rel.receive("5555dddd", data, force=force)
        assert err is None and item["existed"] is True, (force, err)
        assert marker.is_file(), "текущую версию не сносим даже по force — по ней может идти листинг"
    assert rel.current_ref() == "5555dddd"


def test_откатываться_некуда(rel):
    st, err = rel.rollback()
    assert st is None and "не на что" in err


def test_под_идущим_листингом_версия_не_переключается(tmp_path):
    rel = rlab.Releases(tmp_path / "rlab", busy_fn=lambda: ["идёт листинг 45559-20261202"])
    _, err = rel.receive("3333cccc", make_zip(release_files()))
    assert err is None, err
    st, err = rel.activate("3333cccc")
    assert st is None and "занята" in err
    assert rel.current_ref() == ""
    st, err = rel.activate("3333cccc", force=True)
    assert err is None and st["current"] == "3333cccc", "по force — переключаем (решение владельца)"


def test_уборка_не_трогает_текущую_прошлую_и_свежие(tmp_path):
    rel = rlab.Releases(tmp_path / "rlab", keep=2)
    refs = ["ref%04d" % i for i in range(5)]
    for ref in refs:
        assert rel.receive(ref, make_zip(release_files()))[1] is None
    rel.activate(refs[0])                           # текущая и прошлая — самые старые из пяти
    rel.activate(refs[1])
    assert [d.name for d in rel.releases_dir.iterdir()] == refs, "свежие версии уборка не трогает"
    for i, ref in enumerate(refs):                  # делаем все «старыми», по возрастанию времени
        os.utime(rel.path_of(ref), (1000 * (i + 1), 1000 * (i + 1)))
    gone = rel.prune()
    assert gone == [refs[2]], gone                  # keep=2 оставляет ref0003 и ref0004
    assert rel.path_of(refs[0]) is not None and rel.path_of(refs[1]) is not None, \
        "текущую и прошлую не удаляем, даже если они самые старые"
    assert rel.rollback()[1] is None, "после уборки откат по-прежнему возможен"
    assert not list(rel.releases_dir.glob(rlab.TRASH_PREFIX + "*")), "корзина после уборки пустая"
    assert [j for j in rel.tail() if j["action"] == "prune"][-1]["detail"] == "удалены: ref0002"


# ── Уборка не портит занятую версию (8674). LAB-VLAD 24.12 (#7987): rmtree стёр паспорт и файлы 5f83ebe632f5 и
# оборвался на занятом — обломок, откат «не прошла проверку», в журнале ни строки. К46855 (№514/№519): копия
# выдачи шла отвязанным python из releases\<sha> не текущей и не прошлой — busy_fn её не видит.

def _five_old(tmp_path, **kw):
    """Пять старых версий, keep=2, текущая ref0001, прошлая ref0000 → уборке достаётся одна ref0002."""
    rel = rlab.Releases(tmp_path / "rlab", keep=2, **kw)
    refs = ["ref%04d" % i for i in range(5)]
    for ref in refs:
        assert rel.receive(ref, make_zip(release_files()))[1] is None
    assert rel.activate(refs[0])[1] is None and rel.activate(refs[1])[1] is None
    for i, ref in enumerate(refs):
        os.utime(rel.path_of(ref), (1000 * (i + 1), 1000 * (i + 1)))
    return rel


def _whole(rel, ref):
    """Версия цела: паспорт на месте, проверка в нём пройдена, файлы на месте, откатиться на неё можно."""
    d = rel.path_of(ref)
    assert d is not None, f"папки {ref} нет"
    assert rel.passport(ref).get("verify", {}).get("ok"), f"паспорт {ref} стёрт или пуст"
    assert all((d / Path(r)).is_file() for r in rlab.REQUIRED), f"файлы {ref} стёрты"
    item = [r for r in rel.list() if r["ref"] == ref][0]
    assert item["verified"] and item["files"], item


def _prune_lines(rel):
    return [j for j in rel.tail() if j["action"] == "prune"]


def test_уборка_не_трогает_версию_из_которой_живёт_процесс(tmp_path):
    root = tmp_path / "rlab"
    copy = (4242, r'C:\Python312\python.exe "%s\releases\ref0002\station\deliver_copy.py" --dst F:\CM_Lab' % root)
    other = (77, r"C:\Windows\System32\svchost.exe C:\Windows\System32\svchost.exe -k netsvcs")
    rel = _five_old(tmp_path, procs_fn=lambda: [other, copy])

    assert rel.prune() == []
    _whole(rel, "ref0002")
    line = _prune_lines(rel)[-1]
    assert line["ok"] is False and line["ref"] == "ref0002" and "занята pid 4242" in line["detail"], line
    assert line["pids"] == [4242]


def test_уборка_удаляет_старую_версию_когда_процесс_живёт_из_соседней(tmp_path):
    rel = _five_old(tmp_path, procs_fn=lambda: [(5, r"python releases\ref00021\station\deliver_copy.py")])
    assert rel.prune() == ["ref0002"], "ref00021 — другая версия, ref0002 не занята"
    assert rel.path_of("ref0002") is None


def test_процессы_не_прочитаны_уборка_ничего_не_удаляет(tmp_path):
    rel = _five_old(tmp_path, procs_fn=lambda: None)
    assert rel.prune() == []
    _whole(rel, "ref0002")
    line = _prune_lines(rel)[-1]
    assert line["ok"] is False and "не прочитаны" in line["detail"] and "ref0002" in line["detail"], line


def test_папку_нельзя_переименовать_версия_остаётся_целой(tmp_path, monkeypatch):
    """Прежде rmtree успевал стереть паспорт и половину файлов, а потом падал на занятом. Теперь первый ход —
    переименование: отказал — не стёрто ничего."""
    rel = _five_old(tmp_path, procs_fn=list)
    real = Path.rename

    def busy_rename(self, target):
        if self.name == "ref0002":
            raise PermissionError(32, "Процесс не может получить доступ к файлу", str(self))
        return real(self, target)

    monkeypatch.setattr(Path, "rename", busy_rename)
    removed = []
    monkeypatch.setattr(rlab.shutil, "rmtree", lambda p, *a, **k: removed.append(Path(p).name))
    assert rel.prune() == []
    _whole(rel, "ref0002")
    assert "ref0002" not in removed, "по папке версии rmtree больше не ходит"
    line = _prune_lines(rel)[-1]
    assert line["ok"] is False and line["ref"] == "ref0002" and "переименовать нельзя" in line["detail"], line


@pytest.mark.skipif(os.name != "nt", reason="замок открытого файла — поведение Windows")
def test_открытый_файл_в_версии_уборка_её_не_портит(tmp_path):
    """То же на настоящем замке Windows: файл версии открыт без права удаления (как журнал, который пишет процесс
    из этой версии). Старый rmtree стирал всё вокруг него и release.json — этот тест на старом коде красный."""
    rel = _five_old(tmp_path, procs_fn=list)
    held = rel.path_of("ref0002") / "modules" / "listing" / "listing.py"
    with open(held, "rb"):
        assert rel.prune() == []
    _whole(rel, "ref0002")
    assert _prune_lines(rel)[-1]["ok"] is False


def test_обломок_корзины_добивает_следующая_уборка(tmp_path, monkeypatch):
    rel = _five_old(tmp_path, procs_fn=list)
    real = rlab.shutil.rmtree
    calls = []

    def flaky(p, *a, **k):
        calls.append(Path(p).name)
        if len(calls) == 1:
            raise PermissionError(32, "занято", str(p))
        return real(p, *a, **k)

    monkeypatch.setattr(rlab.shutil, "rmtree", flaky)
    assert rel.prune() == ["ref0002"], "из списка версий ушла — переименована в корзину"
    assert rel.path_of("ref0002") is None and "ref0002" not in [r["ref"] for r in rel.list()]
    assert (rel.releases_dir / (rlab.TRASH_PREFIX + "ref0002")).is_dir()
    assert "удалён не весь" in _prune_lines(rel)[-1]["detail"]
    rel.prune()
    assert not list(rel.releases_dir.glob(rlab.TRASH_PREFIX + "*")), "обломок добит второй уборкой"


def test_повторный_приём_той_же_версии_не_перекладывает_занятую(tmp_path):
    """`--ref <sha> --no-activate` поверх лежащей — так чинили обломок 5f83ebe (#7987). Если из неё сейчас идёт
    копия, прежде её файлы стирались подряд: целую оставляем, обломок не трогаем — отказ с причиной."""
    procs = []
    rel = rlab.Releases(tmp_path / "rlab", procs_fn=lambda: procs)
    data = make_zip(release_files())
    assert rel.receive("6666ffff", data)[1] is None
    marker = rel.path_of("6666ffff") / "журнал-копии.txt"
    marker.write_text("копия идёт", encoding="utf-8")
    procs.append((514, r"python.exe C:\lab\rlab\releases\6666ffff\station\deliver_copy.py --src I:\46855_data"))

    item, err = rel.receive("6666ffff", data)
    assert err is None and item["existed"] and "pid 514" in item["busy"], (item, err)
    assert marker.is_file(), "целую занятую версию повторный приём не перекладывает"

    (rel.path_of("6666ffff") / "release.json").unlink()          # обломок: паспорта нет
    item, err = rel.receive("6666ffff", data)
    assert item is None and "pid 514" in err and marker.is_file()

    procs.clear()                                                # копия кончилась — переложить можно
    item, err = rel.receive("6666ffff", data)
    assert err is None and item["verify"]["ok"] and not marker.is_file()
    _whole(rel, "6666ffff")
    assert not list(rel.releases_dir.glob(rlab.TRASH_PREFIX + "*"))


@pytest.mark.parametrize("text, hit", [
    (r'"C:\lab\rlab\releases\c1334acceca2\station\deliver_copy.py"', True),
    (r"python.exe releases\C1334ACCECA2\station\deliver_copy.py --src I:\46855_data", True),
    ("C:/lab/rlab/releases/c1334acceca2/modules/extract/extract.py", True),
    (r"C:\lab\rlab\releases\c1334acceca2", True),
    (r"C:\lab\rlab\releases\c1334acceca2x\station\deliver_copy.py", False),
    (r"C:\lab\rlab\myreleases\c1334acceca2\x.py", False),
    (r"I:\46855_run\deliver_copy.py c1334acceca2", False),
])
def test_кто_живёт_из_папки_версии(text, hit):
    assert (rlab.release_users("c1334acceca2", [(9, text)]) == [9]) is hit


@pytest.mark.skipif(os.name != "nt", reason="опрос процессов — Windows")
def test_опрос_процессов_видит_свой_процесс(monkeypatch):
    """Настоящий PowerShell этой машины: в выводе есть этот pytest с путём своего python. Ловит кавычки
    команды и кодировку вывода — на подмене их не видно."""
    monkeypatch.setattr(rlab, "PROC_SCAN", True)
    procs = rlab.station_processes()
    assert procs, "опрос не ответил"
    mine = dict(procs).get(os.getpid(), "")
    assert os.path.basename(sys.executable).lower() in mine.lower(), mine


def test_исполнитель_из_версии_поднимается_без_текущей_папки_в_sys_path(tmp_path, monkeypatch):
    """Встраиваемый Python станции (python312._pth) не кладёт текущую папку в sys.path при `-m`:
    03.12 на LAB-VLAD `rlab.py --runner` падал «No module named 'station'» (заявки ворот 12 и 13,
    задача 4872), и исполнитель из выкаченной версии не поднимался. Здесь то же поведение включает
    PYTHONSAFEPATH=1 (Python 3.11+) — дочерний процесс его наследует, как наследовал бы ._pth."""
    rel = rlab.Releases(tmp_path / "rlab")
    marker = tmp_path / "ran.json"
    runner = ("import json, sys\n"
              "json.dump({'argv': sys.argv[1:], 'name': __name__, 'file': __file__},\n"
              "          open(%r, 'w', encoding='utf-8'))\n" % str(marker))
    files = release_files() | {"station/__init__.py": "", "station/runner.py": runner}
    _, err = rel.receive("5555eeee", make_zip(files), by="тест")
    assert err is None, err
    assert rel.activate("5555eeee", by="тест")[1] is None
    ini = tmp_path / "agent.ini"
    ini.write_text("[agent]\nrlab_root = %s\n" % (tmp_path / "rlab"), encoding="utf-8")
    monkeypatch.setenv("PYTHONSAFEPATH", "1")

    rc = rlab.main(["--config", str(ini), "--runner", "--once", "--job", "K1"])

    assert rc == 0 and marker.is_file(), "исполнитель из текущей версии не запустился"
    got = json.loads(marker.read_text(encoding="utf-8"))
    assert got["name"] == "__main__", "модуль обязан идти как `-m`: под именем __main__"
    assert got["argv"] == ["--once", "--job", "K1"], "аргументы после --runner — исполнителю как есть"
    assert Path(got["file"]).resolve() == (rel.path_of("5555eeee") / "station" / "runner.py").resolve()


@pytest.mark.parametrize("console, flags", [(False, rlab.NO_WINDOW), (True, 0)])
def test_исполнитель_без_консоли_идёт_без_окна(tmp_path, monkeypatch, console, flags):
    """LAB-VLAD 18.12.2026: задача планировщика «Recovery Lab watch» раз в 2 мин поднимала pythonw
    `rlab.py --runner --watch`, а тот — консольный python.exe без флага, и на рабочем столе станции
    открывалось окно (7642). Без своей консоли — CREATE_NO_WINDOW; из консоли (station_runner.bat руками)
    флага нет, и вывод исполнителя остаётся в ней."""
    rel = rlab.Releases(tmp_path / "rlab")
    _, err = rel.receive("6666ffff", make_zip(release_files()), by="тест")
    assert err is None, err
    assert rel.activate("6666ffff", by="тест")[1] is None
    ini = tmp_path / "agent.ini"
    ini.write_text("[agent]\nrlab_root = %s\n" % (tmp_path / "rlab"), encoding="utf-8")
    seen = {}

    def fake_call(cmd, **kw):
        seen.update(kw, cmd=cmd)
        return 0

    monkeypatch.setattr(rlab, "has_console", lambda: console)
    monkeypatch.setattr(rlab.subprocess, "call", fake_call)

    assert rlab.main(["--config", str(ini), "--runner", "--watch"]) == 0
    assert seen["cmd"][-2:] == ["station.runner", "--watch"]
    assert seen.get("creationflags") == flags


def test_консольные_запуски_агента_все_с_creationflags():
    """Агент, обновлятор и лаунчер работают под pythonw: любой консольный дочерний процесс без
    creationflags открывает окно на рабочем столе станции (python.exe исполнителя раз в 2 мин, 7642).
    Новый запуск без флага здесь краснеет — решать о флаге при написании, а не после жалобы с рабочего стола."""
    import ast
    here = Path(__file__).resolve().parent
    calls = {"run", "call", "Popen", "check_output", "check_call"}
    bad, seen = [], 0
    for f in sorted(here.glob("*.py")):
        if f.name.startswith("test_"):
            continue
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"), str(f))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in calls and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "subprocess"):
                seen += 1
                if not any(k.arg == "creationflags" for k in node.keywords):
                    bad.append(f"{f.name}:{node.lineno}")
    assert seen, "запусков subprocess не нашлось — проверка ничего не смотрит"
    assert not bad, "без creationflags: " + ", ".join(bad)


def test_код_станции_только_складывается(tmp_path):
    inc = rlab.Incoming(tmp_path / "incoming")
    data = make_zip({"agent.py": "VERSION = '1.7'\n", "rlab.py": "x = 1\n"})
    item, err = inc.put("77778888", data, by="сервер")
    assert err is None and item["state"] == "pending"
    assert [i["ref"] for i in inc.pending()] == ["77778888"]
    assert (tmp_path / "incoming" / "station-77778888.zip").is_file()

    nope, err = inc.put("99990000", make_zip({"readme.md": "не код станции"}))
    assert nope is None and "agent.py" in err

    inc.mark("77778888", "installed", "версия агента 1.7")
    assert inc.pending() == []
    assert inc.items()[0]["state"] == "installed"


if __name__ == "__main__":
    raise SystemExit(pytest.main([os.path.abspath(__file__), "-q"]))
