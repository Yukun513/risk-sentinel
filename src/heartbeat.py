# -*- coding: utf-8 -*-
"""风控哨兵·心跳自检（每日 08:30）。

检查昨日各渠道 runs 成功率与信号产出：
- 轮询渠道（pccz）昨日无成功 run → 告警
- 查询渠道（rmfygg）昨日无成功 run → 告警
- 连续 2 天失败 → 强告警
- 静默原则：一切正常时不发消息（不骚扰）
运行：python -X utf8 heartbeat.py
"""
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from bootstrap import get_conn  # noqa: E402
import notifier  # noqa: E402

CONFIG_PATH = Path(r"D:\risk-sentinel\config.json")


def channel_day_status(conn, channel: str, day: str) -> dict:
    rows = conn.execute(
        "SELECT status, COUNT(*) n, SUM(companies_error) errs, SUM(new_signals) sigs "
        "FROM runs WHERE channel=? AND started_at LIKE ? GROUP BY status",
        (channel, day + "%")).fetchall()
    d = {r["status"]: r["n"] for r in rows}
    return {
        "ok_runs": d.get("ok", 0) + d.get("partial", 0),
        "fail_runs": d.get("failed", 0),
        "errors": sum(r["errs"] or 0 for r in rows),
        "new_signals": sum(r["sigs"] or 0 for r in rows),
    }


def run() -> dict:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    conn = get_conn(cfg["db_path"])
    today = datetime.now().strftime("%Y-%m-%d")
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    problems = []
    for ch in ("pccz", "rmfygg"):
        y = channel_day_status(conn, ch, yesterday)
        t = channel_day_status(conn, ch, today)
        # 「昨日+今日凌晨」合并判断：夜间无任务计划，昨日 ok 即视为健康
        if y["ok_runs"] == 0 and t["ok_runs"] == 0:
            days_down = 0
            for i in range(2, 6):
                dd = (datetime.now() - timedelta(days=i)).strftime("%Y-%m-%d")
                if channel_day_status(conn, ch, dd)["ok_runs"] > 0:
                    break
                days_down += 1
            problems.append(f"{ch}: 近 {days_down + 1} 天无成功运行（应跑窗口见频率表）")
    total = conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
    active = conn.execute("SELECT COUNT(*) FROM companies WHERE status='active'").fetchone()[0]
    conn.close()
    report = {
        "date": today, "problems": problems, "total_signals": total,
        "active_companies": active,
    }
    if problems:
        ok = notifier.send_text(
            "⚠️ 风控哨兵心跳告警\n" + "\n".join(problems) +
            f"\n\n在库信号 {total} 条｜监控企业 {active} 家\n请检查 logs/sentinel.log")
        report["alerted"] = ok
    else:
        report["alerted"] = False  # 静默：一切正常不发消息
    notifier.log(f"heartbeat: {json.dumps(report, ensure_ascii=False)}")
    return report


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False))
