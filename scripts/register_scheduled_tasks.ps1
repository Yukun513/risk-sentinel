# 注册风险监测凌晨分时任务（Windows Task Scheduler）
# 用法：powershell -ExecutionPolicy Bypass -File scripts\register_scheduled_tasks.ps1
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$bat = Join-Path $root "scripts\run_slot.bat"
$jitter = 120

function Register-DailySlot {
    param([string]$Name, [string]$Slot, [string]$At)
    $action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$bat`" $Slot --jitter $jitter"
    $trigger = New-ScheduledTaskTrigger -Daily -At $At
    Register-ScheduledTask -TaskName $Name -Action $action -Trigger $trigger -Force | Out-Null
    Write-Host "registered $Name $At -> $Slot"
}

function Register-WeeklySlot {
    param([string]$Name, [string]$Slot, [string]$At, [string]$Day)
    $action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$bat`" $Slot --jitter $jitter"
    $trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $Day -At $At
    Register-ScheduledTask -TaskName $Name -Action $action -Trigger $trigger -Force | Out-Null
    Write-Host "registered $Name $Day $At -> $Slot"
}

Register-DailySlot "RiskMonitorSessionCheck" "session" "00:15"
Register-DailySlot "RiskMonitorAiqicha" "aiqicha" "00:35"
Register-DailySlot "RiskMonitorPccz" "pccz" "01:00"
Register-DailySlot "RiskMonitorRmfygg" "rmfygg" "01:15"
Register-DailySlot "RiskMonitorTycCounts" "tyc-counts" "01:40"
Register-DailySlot "RiskMonitorTycBasic" "tyc-basic" "02:40"
Register-DailySlot "RiskMonitorTycDetails" "tyc-details" "03:20"
Register-WeeklySlot "RiskMonitorQixin" "qixin" "04:10" "Wednesday"
Register-DailySlot "RiskMonitorRetry" "retry" "05:30"
Register-DailySlot "RiskMonitorRunReport" "report" "06:30"
Register-WeeklySlot "RiskMonitorManualReminder" "manual-reminder" "16:00" "Thursday"

# 现有 08:30 的 RiskMonitorDaily 改为只做 diff + 核验 + 补采 + T3→T2 + 卡片，不再重复采集
$daily = Get-ScheduledTask -TaskName "RiskMonitorDaily" -ErrorAction SilentlyContinue
if ($daily) {
    $newAction = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$bat`" diff-card --jitter 60"
    Set-ScheduledTask -TaskName "RiskMonitorDaily" -Action $newAction | Out-Null
    Write-Host "updated RiskMonitorDaily -> diff-card (08:30)"
} else {
    Register-DailySlot "RiskMonitorDaily" "diff-card" "08:30"
}
Write-Host "done. run_slot.bat = $bat"
