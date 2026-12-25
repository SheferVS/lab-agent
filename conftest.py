"""Общее для тестов станции: процессы машины — не фикстура тестов.

Уборка версий (`rlab.Releases.prune`, 8674) спрашивает процессы станции PowerShell'ом. В тестах опрос выключен —
`station_processes` отдаёт пустой список; тест, которому нужны процессы, подставляет свои (`procs_fn`) или включает
опрос сам (`monkeypatch.setattr(rlab, "PROC_SCAN", True)`). Обновлятор этот файл на станции не ставит (белый
список `updater.FILES`).
"""
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(autouse=True)
def _no_machine_process_scan(monkeypatch):
    import rlab
    monkeypatch.setattr(rlab, "PROC_SCAN", False)
