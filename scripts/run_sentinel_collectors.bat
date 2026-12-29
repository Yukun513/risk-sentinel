@echo off
rem Sentinel three-source online collectors (aiqicha/rmfygg/pccz) + T1/T2/T6 sync.
rem Separate from scripts/run_daily.bat (zhuziyi's local T3/daily_diff chain).
rem Overrides via env vars: RISK_PYTHON (python exe), RISK_CONFIG (config json path).
rem Extra args are passed through to CLI run, e.g. run_daily.bat --sources rmfygg,pccz
setlocal
set "ROOT=%~dp0.."
pushd "%ROOT%"

if not defined RISK_PYTHON (
    if exist "C:\Python314\python.exe" (set "RISK_PYTHON=C:\Python314\python.exe") else (set "RISK_PYTHON=python")
)
if not defined RISK_CONFIG (set "RISK_CONFIG=config\runtime.json")
if not exist "data" mkdir "data"

echo ==== %date% %time% ==== >> data\daily_run.log
"%RISK_PYTHON%" -X utf8 -m src.main_agent.cli --config "%RISK_CONFIG%" run --feishu %* >> data\daily_run.log 2>&1
set "RC=%ERRORLEVEL%"
popd
exit /b %RC%
