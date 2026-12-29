@echo off
cd /d "%~dp0.."
set PY=python
if exist "E:\work_file\ali-asset-scraper_20261111\ali-asset-scraper\.venv\Scripts\python.exe" set PY=E:\work_file\ali-asset-scraper_20261111\ali-asset-scraper\.venv\Scripts\python.exe
"%PY%" -X utf8 scripts\run_slot.py %* >> data\slot_run.log 2>&1
