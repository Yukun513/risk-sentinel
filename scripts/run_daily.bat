@echo off
rem 通用日间全链路入口（不分电脑路径）：自动采集 -> 官方源T2 -> 爱企查多因子T1/T2/T6 -> diff/补采 -> T1统一对齐 -> 日报
cd /d "%~dp0.."
set "PY=python"
if defined RISK_PYTHON set "PY=%RISK_PYTHON%"
if not defined RISK_PYTHON if exist "C:\Python314\python.exe" set "PY=C:\Python314\python.exe"
if not defined RISK_PYTHON if not exist "C:\Python314\python.exe" if exist "E:\work_file\ali-asset-scraper_20261111\ali-asset-scraper\.venv\Scripts\python.exe" set "PY=E:\work_file\ali-asset-scraper_20261111\ali-asset-scraper\.venv\Scripts\python.exe"
if not exist "data" mkdir "data"
echo ==== %date% %time% ==== >> data\daily_run.log
"%PY%" -X utf8 scripts\collect_commercial.py --sites tyc --delay 10 --refresh >> data\daily_run.log 2>&1
"%PY%" -X utf8 scripts\collect_tyc_basic.py --refresh >> data\daily_run.log 2>&1
"%PY%" -X utf8 scripts\collect_official_details.py --source pccz --delay 5 >> data\daily_run.log 2>&1
"%PY%" -X utf8 scripts\collect_official_details.py --source rmfygg --delay 8 >> data\daily_run.log 2>&1
"%PY%" -X utf8 scripts\collect_aiqicha_factors.py --feishu >> data\daily_run.log 2>&1
"%PY%" -X utf8 scripts\daily_diff.py >> data\daily_run.log 2>&1
"%PY%" -X utf8 scripts\verify_daily.py --sources tyc >> data\daily_run.log 2>&1
"%PY%" -X utf8 scripts\run_supplement.py --sources tyc_detail,tyc_basic,aiqicha_detail,rmfygg,pccz --delay 8 >> data\daily_run.log 2>&1
"%PY%" -X utf8 scripts\sync_t3_to_t2.py >> data\daily_run.log 2>&1
"%PY%" -X utf8 scripts\sync_t1_auto.py --feishu >> data\daily_run.log 2>&1
"%PY%" -X utf8 scripts\daily_card.py >> data\daily_run.log 2>&1
