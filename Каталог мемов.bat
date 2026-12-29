@echo off
chcp 65001 >nul
title Каталог мемов
set "ROOT=%~dp0"
set "LAUNCHED_VIA_BAT=1"
set "PY=%ROOT%.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%ROOT%manage.py" run_local
if errorlevel 1 pause
