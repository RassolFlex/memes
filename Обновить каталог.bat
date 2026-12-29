@echo off
chcp 65001 >nul
title Обновить каталог мемов
set "ROOT=%~dp0"
set "PY=%ROOT%.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%ROOT%manage.py" scan_memes
pause
