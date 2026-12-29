@echo off
rem 通用槽位入口：优先 RISK_PYTHON，其次 C:\Python314\python.exe，再朱紫怡机 E 盘 venv，最后 PATH python
cd /d "%~dp0.."
set "PY=python"
if defined RISK_PYTHON set "PY=%RISK_PYTHON%"
if not defined RISK_PYTHON if exist "C:\Python314\python.exe" set "PY=C:\Python314\python.exe"
if not defined RISK_PYTHON if not exist "C:\Python314\python.exe" if exist "E:\work_file\ali-asset-scraper_20261111\ali-asset-scraper\.venv\Scripts\python.exe" set "PY=E:\work_file\ali-asset-scraper_20261111\ali-asset-scraper\.venv\Scripts\python.exe"
if not exist "data" mkdir "data"
"%PY%" -X utf8 scripts\run_slot.py %* >> data\slot_run.log 2>&1
