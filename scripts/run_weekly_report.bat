@echo off
cd /d E:\work_file\risk-monitor
set PY=E:\work_file\ali-asset-scraper_20261111\ali-asset-scraper\.venv\Scripts\python.exe
echo ==== %date% %time% ==== >> data\weekly_report.log
"%PY%" -X utf8 -m src.main_agent.cli weekly --publish --send >> data\weekly_report.log 2>&1
