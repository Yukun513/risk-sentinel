# -*- coding: utf-8 -*-
"""注册风控哨兵的全部 schtasks 计划任务（幂等，/f 覆盖）。

任务清单（2026-12-28 修订：aiqicha 按 300 家/日容量设计）：
- SentinelPccz0930/1330/1730  破产网每日 3 轮（P0 破产延迟 ≤4h）
- SentinelRmfygg1030          法院公告网日批 10:30（逐企业搜）
- SentinelAiqicha1130/1500    爱企查日批 300 家：11:30 主批 + 15:00 当天未查补齐
- SentinelStartupCatchUp      开机/登录兜底补跑
后续阶段追加：SentinelZxgkBatch / SentinelCreditchinaBatch / SentinelGsxtCheck /
SentinelEveningPush(18:00) / SentinelWeekly(周五17:00) / SentinelHeartbeat(08:30)

运行：python -X utf8 register_tasks.py [--remove]
"""
import subprocess
import sys

PYTHON = sys.executable  # 当前解释器绝对路径
SRC = r"D:\risk-sentinel\src\run_task.py"

TASKS = [
    ("SentinelPccz0930", "09:30", "pccz"),
    ("SentinelPccz1330", "13:30", "pccz"),
    ("SentinelPccz1730", "17:30", "pccz"),
    ("SentinelRmfygg1030", "10:30", "rmfygg"),
    ("SentinelAiqicha1130", "11:30", "aiqicha"),
    ("SentinelAiqicha1500", "15:00", "aiqicha"),
    ("SentinelDailyDigest", "18:00", "daily"),
    ("SentinelHeartbeat0830", "08:30", "heartbeat"),
    ("SentinelWeeklyFri1700", "17:00", "weekly"),
]
WEEKLY = {"SentinelWeeklyFri1700": "FRI"}  # 周任务：/sc weekly /d FRI


def run(cmd: list[str]) -> tuple[int, str]:
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=60)
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def register():
    ok, fail = 0, 0
    for name, t, ch in TASKS:
        cmd = ["schtasks", "/create", "/f", "/tn", name,
               "/tr", f'"{PYTHON}" -X utf8 "{SRC}" {ch}', "/st", t]
        if name in WEEKLY:
            cmd += ["/sc", "weekly", "/d", WEEKLY[name]]
        else:
            cmd += ["/sc", "daily"]
        rc, out = run(cmd)
        print(("[OK] " if rc == 0 else "[FAIL] ") + name, t, out.strip()[:80])
        ok += rc == 0
        fail += rc != 0
    rc, out = run(["schtasks", "/create", "/f", "/tn", "SentinelStartupCatchUp",
                   "/tr", f'"{PYTHON}" -X utf8 "{SRC}" catchup',
                   "/sc", "onlogon", "/rl", "limited"])
    print(("[OK] " if rc == 0 else "[FAIL] ") + "SentinelStartupCatchUp onstart", out.strip()[:80])
    ok += rc == 0
    fail += rc != 0
    print(f"\nregistered ok={ok} fail={fail}")


def remove():
    for name, _, _ in TASKS + [("SentinelStartupCatchUp", "", "")]:
        rc, out = run(["schtasks", "/delete", "/f", "/tn", name])
        print(("[OK] " if rc == 0 else "[SKIP] ") + name)


if __name__ == "__main__":
    remove() if "--remove" in sys.argv else register()
