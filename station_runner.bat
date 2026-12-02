@echo off
rem Исполнитель заданий станции ИЗ ТЕКУЩЕЙ версии Recovery Lab (задача 4688).
rem Версию на станцию кладёт сервер (scripts/station_deploy.py в recovery-lab), путь к ней
rem разбирает rlab.py — поэтому задача планировщика не привязана ни к клону репозитория, ни к sha.
rem   station_runner.bat            цикл
rem   station_runner.bat --once     один проход и выход
rem   station_runner.bat --status   что исполнитель видит в папке дел
rem Другой интерпретатор — переменная RLAB_PYTHON (путей к машине в коде не держим).
setlocal
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
if "%RLAB_PYTHON%"=="" (set "PY=python") else (set "PY=%RLAB_PYTHON%")
"%PY%" rlab.py --config "%~dp0agent.ini" --runner %*
endlocal
