# -*- coding: utf-8 -*-
"""风控哨兵·周报生成（每周五 17:00）。

内容：本周新信号按类型/等级汇总、在库信号总览、监控清单状态、未查成标注。
推送：哨兵 bot → 「风控哨兵」群。失败 → 私信告警。
运行：python -X utf8 weekly_report.py
"""
import json
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from bootstrap import get_conn  # noqa: E402
import notifier  # noqa: E402
from signal_engine import TYPE_LABEL  # noqa: E402

CONFIG_PATH = Path(r"D:\risk-sentinel\config.json")
LARK_CLI = r"C:\Users\ljadmin\AppData\Roaming\npm\lark-cli.cmd"


def lark_send_group(chat_id: str, text: str) -> bool:
    """群推送走 notifier（node 直调，多行安全）。"""
    import notifier
    return notifier.send_group(chat_id, text)


def run() -> dict:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    conn = get_conn(cfg["db_path"])
    now = datetime.now()
    week_ago = (now - timedelta(days=7)).strftime("%Y-%m-%d")
    week_key = f"{week_ago}~{now.strftime('%Y-%m-%d')}"

    new_rows = conn.execute(
        "SELECT company_name, signal_type, severity, case_no, court, sources "
        "FROM signals WHERE first_seen >= ? ORDER BY severity, company_name",
        (week_ago,)).fetchall()
    by_type = Counter((r["severity"], r["signal_type"]) for r in new_rows)
    by_company = Counter(r["company_name"] for r in new_rows)
    active = conn.execute("SELECT COUNT(*) FROM companies WHERE status='active'").fetchone()[0]
    total = conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
    pending_confirm = conn.execute(
        "SELECT COUNT(*) FROM signals WHERE confirmed=0 AND severity IN ('P0','P1')").fetchone()[0]

    lines = [f"📋 风控哨兵周报（{week_key}）", ""]
    lines.append(f"监控企业 {active} 家｜在库信号 {total} 条｜本周新增 {len(new_rows)} 条")
    lines.append(f"P0/P1 待确认 {pending_confirm} 条")
    lines.append("")
    if new_rows:
        lines.append("▍本周新信号（按等级）")
        for (sev, stype), n in sorted(by_type.items()):
            label = TYPE_LABEL.get(stype, stype)
            lines.append(f"  {sev} {label} ×{n}")
        top = ", ".join(f"{c}×{n}" for c, n in by_company.most_common(5))
        lines.append(f"  涉及企业 Top5：{top}")
    else:
        lines.append("▍本周无新增信号（注意：这不等于无风险，以各渠道「未查成」台账为准）")
    un = conn.execute(
        "SELECT c.name FROM companies c LEFT JOIN scan_state s "
        "ON s.company_id=c.id AND s.channel='rmfygg' "
        "WHERE c.status='active' AND (s.last_ok_date IS NULL OR s.last_ok_date < ?) LIMIT 10",
        (week_ago,)).fetchall()
    if un:
        lines.append("")
        lines.append(f"▍超 7 天未成功查询的企业（{len(un)} 家，仅为示例前10）：")
        for r in un:
            lines.append(f"  - {r['name']}")
    lines.append("")
    lines.append(f"清单维护：{cfg['base_url']}")

    text = "\n".join(lines)
    chat = cfg.get("notify_group_chat_id")
    ok = lark_send_group(chat, text) if chat else False
    if not ok:
        ok = notifier.send_text(text)  # 群失败→私信兜底
        if not ok:
            notifier.send_text("⚠️ 风控哨兵周报推送失败（群+私信均失败），请查看 logs/sentinel.log 与 D:\\risk-sentinel\\logs\\weekly_last.md")
    out = Path(r"D:\risk-sentinel\logs\weekly_last.md")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    conn.close()
    notifier.log(f"weekly: pushed={ok} new={len(new_rows)}")
    return {"pushed": ok, "new_signals": len(new_rows), "total": total}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False))
