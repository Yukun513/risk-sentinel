@echo off
cd /d E:\work_file\risk-monitor
set PY=E:\work_file\ali-asset-scraper_20261111\ali-asset-scraper\.venv\Scripts\python.exe
echo ==== %date% %time% ==== >> data\daily_run.log
"%PY%" -X utf8 scripts\collect_commercial.py --sites tyc --delay 10 --refresh >> data\daily_run.log 2>&1
"%PY%" -X utf8 scripts\collect_tyc_basic.py --refresh >> data\daily_run.log 2>&1
"%PY%" -X utf8 scripts\collect_official_details.py >> data\daily_run.log 2>&1
"%PY%" -X utf8 scripts\daily_diff.py >> data\daily_run.log 2>&1
"%PY%" -X utf8 scripts\verify_daily.py --sources tyc >> data\daily_run.log 2>&1
"%PY%" -X utf8 scripts\run_supplement.py --sources tyc_detail,tyc_basic,aiqicha_detail,rmfygg,pccz --delay 8 >> data\daily_run.log 2>&1
"%PY%" -X utf8 scripts\sync_t3_to_t2.py >> data\daily_run.log 2>&1
"%PY%" -X utf8 scripts\daily_card.py >> data\daily_run.log 2>&1
