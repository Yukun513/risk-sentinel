# -*- coding: utf-8 -*-
"""风控哨兵·每日卡片+文档（18:00，用户拍板的日报形态）。

流程：
1. 从 SQLite 取当日新增信号，按类型分组
2. 渲染固定文档「风控哨兵·每日详情」并 overwrite（结构：类型分节→企业列表）
3. 备份：当日内容导出为 docx 存入云文件夹「哨兵日报备份」（哨兵日报-YYYYMMDD）
4. 推送交互卡片到群：红(P0)/黄(P1P2或异常)/绿(零新增)，卡身只放增量计数+两个按钮

卡片颜色规则（用户拍板）：
- 红：当日有 P0
- 黄：当日只有 P1/P2
- 绿：当日零新增（平安声明也是信息）
运行：python -X utf8 daily_digest.py [--test]
"""
import json
import subprocess
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from bootstrap import get_conn  # noqa: E402
import notifier  # noqa: E402
from signal_engine import TYPE_LABEL  # noqa: E402

CONFIG_PATH = Path(r"D:\risk-sentinel\config.json")
NODE = ["node", r"C:\Users\ljadmin\AppData\Roaming\npm\node_modules\@larksuite\cli\scripts\run.js"]
WORK = Path(r"D:\risk-sentinel\logs")

# 类型展示顺序（重的在前）
TYPE_ORDER = ["bankruptcy", "court_meeting", "investor_recruit", "executed",
              "shixin", "zhongben", "limit_high", "equity_freeze",
              "tax_violation", "penalty_large", "penalty", "litigation",
              "change_record", "business_abnormal",
              "status_change", "risk_change"]
TYPE_DOC_LABEL = {**TYPE_LABEL, "bankruptcy": "破产（含申请/审查/受理）",
                  "litigation": "涉诉公告（起诉/开庭/送达）"}


def _node(args: list[str], stdin_text: str | None = None) -> dict:
    r = subprocess.run(NODE + args, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=180,
                       input=stdin_text)
    out = (r.stdout or "").strip()
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"ok": False, "raw": out[:300] or (r.stderr or "")[:300]}


def collect_today(conn) -> dict:
    today = datetime.now().strftime("%Y-%m-%d")
    rows = conn.execute(
        "SELECT company_name, signal_type, severity, case_no, detail, sources "
        "FROM signals WHERE first_seen >= ? ORDER BY severity, signal_type, company_name",
        (today,)).fetchall()
    groups: dict[str, list] = defaultdict(list)
    for r in rows:
        groups[r["signal_type"]].append(dict(r))
    return {"rows": [dict(r) for r in rows], "groups": groups}


def build_doc_md(data: dict, cfg: dict, day: str) -> str:
    sev_count = defaultdict(int)
    for r in data["rows"]:
        sev_count[r["severity"]] += 1
    lines = [f"# 风控哨兵·每日详情（{day[5:]}）", ""]
    if not data["rows"]:
        lines.append("**今日无新增信号**（平安声明，不等于历史风险消失）。")
    else:
        lines.append(f"**今日新增 {len(data['rows'])} 条**：P0 {sev_count['P0']}｜"
                     f"P1 {sev_count['P1']}｜P2 {sev_count['P2']}")
        lines.append("")
    for stype in TYPE_ORDER:
        items = data["groups"].get(stype) or []
        if not items:
            continue
        label = TYPE_DOC_LABEL.get(stype, TYPE_LABEL.get(stype, stype))
        comp_count = len({r["company_name"] for r in items})
        lines.append(f"## {label}（{len(items)} 条 / {comp_count} 家）")
        lines.append("")
        by_comp = defaultdict(list)
        for r in items:
            by_comp[r["company_name"]].append(r)
        for comp, rs in by_comp.items():
            refs = "、".join(r["case_no"] or "?" for r in rs)
            sev_tag = "/".join(sorted({r["severity"] for r in rs}))
            lines.append(f"- **{comp}**（{len(rs)} 条，{sev_tag}）：{refs}")
        lines.append("")
    lines.append("---")
    lines.append(f"清单维护：{cfg['base_url']}")
    lines.append(f"历史备份（云文件夹，按日归档）：{cfg['backup_folder_url']}")
    lines.append("")
    lines.append("*本档每日 18:00 整体刷新；历史在「哨兵日报备份」云文件夹按日期留存。*")
    return "\n".join(lines)


def push_backup(cfg: dict, md: str, day: str) -> bool:
    """当日内容导入云文件夹备份（md→docx，哨兵日报-YYYYMMDD）。当天已备份则跳过。"""
    flag = WORK / f"backup_done_{day}"
    if flag.exists():
        return True
    tmp = WORK / f"daily_{day}.md"
    WORK.mkdir(parents=True, exist_ok=True)
    tmp.write_text(md, encoding="utf-8")
    old = Path.cwd()
    try:
        import os
        os.chdir(WORK)  # +import 的 --file 只收 cwd 相对路径
        r = _node(["drive", "+import", "--file", tmp.name,
                   "--name", f"哨兵日报-{day}",
                   "--folder-token", cfg["backup_folder_token"],
                   "--type", "docx",
                   "--as", "user", "--profile", "sentinel", "--json"])
    finally:
        os.chdir(old)
    if r.get("ok"):
        flag.write_text(datetime.now().strftime("%H:%M"), encoding="utf-8")
    return bool(r.get("ok"))


def build_card(data: dict, cfg: dict, day: str, doc_url: str) -> tuple[dict, str]:
    sev_count = defaultdict(int)
    for r in data["rows"]:
        sev_count[r["severity"]] += 1
    n = len(data["rows"])
    if sev_count["P0"]:
        color, emoji = "red", "🚨"
    elif n or sev_count["P1"]:
        color, emoji = "yellow", "⚠️"
    else:
        color, emoji = "green", "✅"
    mmdd = day[5:].replace("-", "/")
    counts = []
    for stype in TYPE_ORDER:
        items = data["groups"].get(stype) or []
        if items:
            counts.append(f"**{TYPE_LABEL.get(stype, stype)}** {len(items)}")
    if not counts:
        summary = "今日无新增信号，各渠道运行正常则继续监测。"
        comp_line = ""
    else:
        summary = " ｜ ".join(counts)
        n_comp = len({r["company_name"] for r in data["rows"]})
        comp_line = f"涉及企业 **{n_comp}** 家 ｜ P0 {sev_count['P0']} · P1 {sev_count['P1']} · P2 {sev_count['P2']}"
    card = {
        "config": {"wide_screen_mode": True},
        "header": {"template": color,
                   "title": {"tag": "plain_text",
                             "content": f"{emoji} 风控哨兵日报 {mmdd}｜今日新增 {n} 条"}},
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md", "content": summary}},
        ],
    }
    if comp_line:
        card["elements"].append({"tag": "div", "text": {"tag": "lark_md", "content": comp_line}})
    card["elements"].append({"tag": "hr"})
    card["elements"].append({"tag": "action", "actions": [
        {"tag": "button", "text": {"tag": "plain_text", "content": "查看今日详情"},
         "type": "primary", "url": doc_url},
        {"tag": "button", "text": {"tag": "plain_text", "content": "哨兵清单"},
         "type": "default", "url": cfg["base_url"]},
    ]})
    return card, color


def run(test: bool = False) -> dict:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    conn = get_conn(cfg["db_path"])
    data = collect_today(conn)
    conn.close()
    day = datetime.now().strftime("%Y-%m-%d")

    md = build_doc_md(data, cfg, day)
    doc_id = cfg["daily_doc_id"]
    r_upd = _node(["docs", "+update", "--doc", doc_id, "--command", "overwrite",
                   "--content", "-", "--doc-format", "markdown",
                   "--as", "user", "--profile", "sentinel", "--json"], stdin_text=md)
    doc_ok = bool(r_upd.get("ok"))
    backup_ok = push_backup(cfg, md, day)
    card, color = build_card(data, cfg, day, cfg["daily_doc_url"])
    chat = cfg["notify_group_chat_id"]
    r_card = _node(["im", "+messages-send", "--chat-id", chat,
                    "--msg-type", "interactive",
                    "--content", json.dumps(card, ensure_ascii=False),
                    "--as", "bot", "--profile", "sentinel", "--json"])
    card_ok = bool(r_card.get("ok"))
    result = {"doc": doc_ok, "backup": backup_ok, "card": card_ok,
              "color": color, "today_signals": len(data["rows"])}
    if not all([doc_ok, backup_ok, card_ok]):
        notifier.log(f"daily_digest partial: {json.dumps(result, ensure_ascii=False)} "
                     f"upd={json.dumps(r_upd)[:200]} card={json.dumps(r_card)[:200]}")
        if not card_ok:
            notifier.send_text("⚠️ 风控哨兵日报卡片推送失败，请查 logs/sentinel.log（文档与备份不受影响）")
    else:
        notifier.log(f"daily_digest ok: {json.dumps(result, ensure_ascii=False)}")
    if test:
        (WORK / "daily_last.md").write_text(md, encoding="utf-8")
    return result


if __name__ == "__main__":
    print(json.dumps(run(test="--test" in sys.argv), ensure_ascii=False))
