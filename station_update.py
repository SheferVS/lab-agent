"""Код станции приезжает с сервера: агент его только принял, ставим мы.

Задача 4688, решение Виктора 02.12.2026 ~01:15–01:25: станцию «обновляет только сервер, сама себя
не трогает». Поэтому обязанности разведены:

  сервер            `python scripts/station_deploy.py --station LAB-VLAD --station-code <ref>`
                    (репозиторий recovery-lab) — делает архив кода станции и кладёт его агенту
                    ручкой `POST /station/release`;
  агент (agent.py)  архив только складывает в `<rlab_root>/incoming` — свои файлы не меняет и
                    сам себя не перезапускает;
  этот файл         раз в 5 минут задачей планировщика: берёт принятый архив, кладёт файлы белого
                    списка, перезапускает агента, проверяет `/health`, при сбое откатывает.

    python station_update.py --config agent.ini            один проход (его зовёт планировщик)
    python station_update.py --config agent.ini --check    только сказать, что лежит в incoming

Отличие от `updater.py`: тот берёт код из ОТКРЫТОГО `SheferVS/lab-agent` сам (так станция
обновлялась до 4688, и это остаётся путём первой установки), а этот — только то, что положил наш
сервер из закрытого `SheferVS/lab-station`. Когда станция переведена на серверную выкатку, в
agent.ini ставится `auto = false` в секции `[update]`, иначе открытый репозиторий перетрёт
серверную версию задним числом.

Состояние — в `station-<ref>.json` рядом с архивом (`state`: pending → installed | rolled_back |
rejected), журнал — `station_update.log`. Только стандартная библиотека.
"""
from __future__ import annotations

import argparse
import configparser
import hashlib
import io
import json
import logging
import logging.handlers
import sys
import zipfile
from pathlib import Path

import rlab
from updater import FILES, compiles, health, install, restart, rollback

HERE = Path(__file__).resolve().parent
log = logging.getLogger("lab_agent.station_update")


def files_from_zip(data: bytes) -> dict[str, bytes]:
    """Файлы белого списка из архива кода станции. Проверки пути — те же, что у версий Recovery Lab."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        members, err = rlab.safe_members(z)
        if err:
            raise RuntimeError(err)
        out = {name: z.read(info) for info, name in members if name in FILES}
    if "agent.py" not in out:
        raise RuntimeError("в архиве нет agent.py — это не код станции")
    return out


def incoming_dir(cfg: dict) -> Path:
    """Та же папка, в которую пишет агент: корень версий из agent.ini, иначе рядом с агентом."""
    root = str(cfg.get("rlab_root", "")).strip() or str(Path(cfg.get("state_dir") or HERE) / "rlab")
    return Path(root) / "incoming"


def apply_one(cfg: dict, up: dict, item: dict, inc: rlab.Incoming) -> str:
    ref = item["ref"]
    data = Path(item["zip"]).read_bytes()
    got = hashlib.sha256(data).hexdigest()
    if item.get("sha256") and got != item["sha256"]:
        inc.mark(ref, "rejected", "sha256 архива не совпал с принятым")
        return f"{ref}: архив испорчен (sha256 не совпал) — не ставлю"
    try:
        files = files_from_zip(data)
        compiles(files)
    except Exception as e:                      # noqa: BLE001 — любой разбор архива: версия не ставится
        inc.mark(ref, "rejected", str(e))
        return f"{ref} не взят: {e}"
    prev = install(files, ref)
    try:
        restart(up.get("agent_task", ""))
        restart(up.get("helper_task", ""))
        h = health(cfg)
        if not h.get("ok") or h.get("commit", "")[:12] != ref[:12]:
            raise RuntimeError(f"агент поднялся не той версией: {h.get('version')} {h.get('commit')}")
    except Exception as e:                      # noqa: BLE001 — не встало: возвращаем прежние файлы
        log.error("код станции %s не встал (%s) — откат", ref, e)
        rollback(prev)
        try:
            restart(up.get("agent_task", ""))
            restart(up.get("helper_task", ""))
        except Exception as e2:                 # noqa: BLE001
            log.error("перезапуск после отката: %s", e2)
        inc.mark(ref, "rolled_back", str(e))
        return f"{ref} откатили: {e}"
    inc.mark(ref, "installed", f"версия агента {h.get('version')}")
    return f"{ref}: поставлена версия агента {h.get('version')}"


def run_once(cfg: dict, up: dict, *, check_only: bool = False) -> str:
    inc = rlab.Incoming(incoming_dir(cfg))
    pending = inc.pending()
    if not pending:
        return "нечего применять: сервер нового кода станции не присылал"
    newest = pending[0]                          # items() отдаёт свежими вперёд
    if check_only:
        return f"лежит код станции {newest['ref']} ({newest.get('bytes')} Б от {newest.get('at')})"
    for old in pending[1:]:                      # ставим только самый свежий, остальные закрываем
        inc.mark(old["ref"], "skipped", f"пришёл более свежий {newest['ref']}")
    return apply_one(cfg, up, newest, inc)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(HERE / "agent.ini"))
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    parser = configparser.ConfigParser()
    if not parser.read(args.config, encoding="utf-8") or "agent" not in parser:
        sys.exit(f"Не читается конфиг агента: {args.config}")
    cfg = dict(parser["agent"])
    up = dict(parser["update"]) if "update" in parser else {}
    handlers: list[logging.Handler] = [logging.handlers.TimedRotatingFileHandler(
        HERE / "station_update.log", when="midnight", backupCount=14, encoding="utf-8")]
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)-7s | %(message)s",
                        handlers=handlers)
    log.info(run_once(cfg, up, check_only=args.check))


if __name__ == "__main__":
    main()
