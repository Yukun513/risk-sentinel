# 注册风险监测定时任务（Windows Task Scheduler）——按当前爬虫实际可用性精简后的版本
# 用法：powershell -ExecutionPolicy Bypass -File scripts\register_scheduled_tasks.ps1
# 取舍原则（对照 13 槽位旧方案）：
# - 保留纯 requests 稳定可跑的源并走主流程（registrar 写表、凌晨不发卡）：aiqicha(00:30) / pccz(01:15) / rmfygg(01:40)；
# - 保留 tyc-counts(02:10)：T1 多个因子的 routing.primary 为 tyc，需主源计数；但需本机 CDP 9222 已登录天眼查，失败只记日志不影响其他任务；
# - 保留前置 session 检查(00:15) 与 05:30 触发式补采 retry、08:30 diff-card 唯一汇总发卡片；
# - 移除固定每日 tyc-basic（爱企查 01–10 快照已作主源）与 tyc-details（只抓首页/错映射且直写 T2 绕过 registrar，改由核验触发补采）；
# - 移除 qixin（仓库无可用采集器且 WAF 硬，空跑无意义）、report（只打印日志不发消息）与 manual-reminder（依赖未配置的 report_chat_id 静默跳过）；
# - 同时主动注销旧版注册脚本残留的同名多余任务，避免合并前注册的 tyc-details 等任务继续绕过 registrar 写 T2。
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$bat = Join-Path $root "scripts\run_slot.bat"
$jitter = 60

function Register-DailySlot {
    param([string]$Name, [string]$Slot, [string]$At)
    $action = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$bat`" $Slot --jitter $jitter"
    $trigger = New-ScheduledTaskTrigger -Daily -At $At
    Register-ScheduledTask -TaskName $Name -Action $action -Trigger $trigger -Force | Out-Null
    Write-Host "registered $Name $At -> $Slot"
}

Register-DailySlot "RiskMonitorSessionCheck" "session" "00:15"
Register-DailySlot "RiskMonitorAiqicha" "aiqicha" "00:30"
Register-DailySlot "RiskMonitorPccz" "pccz" "01:15"
Register-DailySlot "RiskMonitorRmfygg" "rmfygg" "01:40"
Register-DailySlot "RiskMonitorTycCounts" "tyc-counts" "02:10"
Register-DailySlot "RiskMonitorRetry" "retry" "05:30"

# 月频：票交所《信用信息未披露名单》（因子 34）。每月 12 日 06:00 跑一次；脚本幂等，名单未更新时不会重复写库。
$shcpeCmd = "cmd.exe /c `"$bat`" shcpe --jitter $jitter"
& schtasks.exe /Create /SC MONTHLY /D 12 /ST 06:00 /TN "RiskMonitorShcpe" /TR $shcpeCmd /F | Out-Null
Write-Host "registered RiskMonitorShcpe monthly 12 06:00 -> shcpe"

# 08:30 diff-card：计数 diff 观测(--no-t3) → 核验 → 补采 → T1 主源收口 → registrar 唯一重建合并 T3 → 每日唯一一张卡片
$daily = Get-ScheduledTask -TaskName "RiskMonitorDaily" -ErrorAction SilentlyContinue
if ($daily) {
    $newAction = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$bat`" diff-card --jitter $jitter"
    Set-ScheduledTask -TaskName "RiskMonitorDaily" -Action $newAction | Out-Null
    Write-Host "updated RiskMonitorDaily -> diff-card (08:30)"
} else {
    Register-DailySlot "RiskMonitorDaily" "diff-card" "08:30"
}

# 清理旧版 13 任务方案留下的多余定时任务（防止继续直写 T2 或重复提醒）
$obsolete = @(
    "RiskMonitorTycBasic",
    "RiskMonitorTycDetails",
    "RiskMonitorQixin",
    "RiskMonitorRunReport",
    "RiskMonitorManualReminder"
)
foreach ($name in $obsolete) {
    $old = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($old) {
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        Write-Host "unregistered obsolete task: $name"
    }
}
Write-Host "done. run_slot.bat = $bat"
