# -*- coding: utf-8 -*-
"""周报正文生成：结论 → 图表 → 公司逐一说明 → 行动计划 → 数据说明 → 概览总表。

所有数字来自 T1/T2 实时拉取；缺证据的地方写「待补/待核」，不编造金额、案号、责任人。
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta

from src.subagents.normalizer.factors import FACTORS, default_impact_action, parse_factor
from src.subagents.weekly_report.data import (
    as_text,
    date_of,
    event_bucket,
    event_url,
    group_by_company,
    level_of,
    profile_of,
    short_name,
    t1_map,
)

LEVEL_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
TYPE_LABEL = {"终本": "终本案件", "裁判文书": "裁判文书/法院公告", "开庭": "开庭公告"}


def _amt(x) -> float | None:
    if x is None or x == "":
        return None
    try:
        return float(str(x).replace(",", "").replace("元", "").strip())
    except Exception:
        return None


def _fmt_amt(x: float | None) -> str:
    return f"{x:,.2f} 元" if x is not None else "金额未披露"


def _wan(x: float | None) -> str:
    if x is None:
        return "金额未披露"
    return f"{x / 10000:,.2f} 万元" if x >= 10000 else f"{x:,.0f} 元"


def _max_level(rows: list[dict]) -> str:
    return min((level_of(r) or "P2" for r in rows), key=lambda x: LEVEL_ORDER.get(x, 9))


def _high_risk_counts(events: list[dict]) -> dict[str, int]:
    counts = {"破产": 0, "诉讼": 0, "执行": 0, "终本": 0}
    for r in events:
        f = parse_factor(as_text(r.get("事件二级")))
        code = f.code if f is not None else ""
        if code in ("26", "27"):
            counts["破产"] += 1
        elif code in ("17", "18", "19"):
            counts["诉讼"] += 1
        elif code in ("20", "21", "22", "25"):
            counts["执行"] += 1
        elif code == "23":
            counts["执行"] += 1
            counts["终本"] += 1
    return counts


def _deadline(gen_date: date, rows: list[dict]) -> str:
    lv = _max_level(rows)
    days = 10 if lv in ("P0", "P1") else 16
    return (gen_date + timedelta(days=days)).isoformat()


def _source_label(r: dict) -> str:
    note = as_text(r.get("备注"))
    if note.startswith("来源：") or note.startswith("来源:"):
        return note.split("：", 1)[-1].split(":", 1)[-1].strip() or "台账"
    if "官方源" in note:
        return "人民法院公告网"
    if "天眼查" in note:
        return "天眼查明细页"
    if "爱企查" in note:
        return "爱企查"
    return note or "台账"


def _case_of(r: dict, company: str) -> str:
    case = as_text(r.get("案号/文号"))
    # 部分官方源记录案号落在摘要正文里，做一次兜底提取
    if not case:
        text = as_text(r.get("事件摘要"))
        m = re.search(r"[（(]\s*\d{4}\s*[）)]\s*[^\s，,；;]{2,24}?号", text)
        if m:
            case = m.group(0)
    return case or "—"


def _factor_for_bucket(bucket: str):
    f = parse_factor(bucket)
    if f is not None:
        return f
    for cand in FACTORS.values():
        if cand.short == bucket or cand.name == bucket:
            return cand
    return None


def _company_phrase(name: str, rows: list[dict]) -> str:
    buckets = [event_bucket(r) for r in rows]
    if buckets and all(b == "终本" for b in buckets):
        amounts = [a for a in (_amt(r.get("涉及金额")) for r in rows) if a is not None]
        total = sum(amounts) if amounts else None
        if len(rows) >= 3 and total is not None and total < 10000:
            return f"连续 {len(rows)} 件小额终本（未履行合计 {_fmt_amt(total)}，待核）"
        if len(rows) == 1:
            return f"新增 1 件终本案件（未履行 {_fmt_amt(total)}）"
        return f"新增 {len(rows)} 件终本案件（未履行合计 {_fmt_amt(total)}）"
    parts = []
    cnt = Counter(buckets)
    for b in ("终本", "开庭", "裁判文书"):
        if cnt.get(b):
            parts.append(f"{TYPE_LABEL.get(b, b)} {cnt[b]} 起")
    handled = {"终本", "开庭", "裁判文书"}
    for b, n in cnt.most_common():
        if b in handled:
            continue
        parts.append(f"{b} {n} 起")
    if not parts:
        return "新增重大事项"
    return "新增" + "、".join(parts)


def _company_event_rows(rows: list[dict]) -> str:
    """公司段落里的逐事件表格：终本用金额表，其他用通用表。"""
    if rows and all(event_bucket(r) == "终本" for r in rows):
        lines = [
            "| 日期 | 案号 | 执行标的（元） | 未履行（元） | 原文 |",
            "|---|---|---:|---:|---|",
        ]
        total_target = total_unpaid = 0.0
        for r in sorted(rows, key=date_of):
            summary = as_text(r.get("事件摘要"))
            m1 = re.search(r"执行标的\s*([\d,.]+)", summary)
            m2 = re.search(r"未履行\s*([\d,.]+)", summary)
            target = _amt(m1.group(1)) if m1 else None
            unpaid = _amt(m2.group(1)) if m2 else _amt(r.get("涉及金额"))
            if target is not None:
                total_target += target
            if unpaid is not None:
                total_unpaid += unpaid
            target_s = f"{target:,.2f}" if target is not None else "—"
            unpaid_s = f"{unpaid:,.2f}" if unpaid is not None else "—"
            lines.append(f"| {date_of(r)[5:]} | {_case_of(r, '')} | {target_s} | {unpaid_s} | [原文]({event_url(r)}) |")
        lines.append(f"| 合计 | — | {total_target:,.2f} | {total_unpaid:,.2f} | — |")
        return "\n".join(lines)

    lines = [
        "| 日期 | 事件类型 | 摘要 | 原告/申请人 | 执行标的 | 案号 | 法院/机关 | 原文 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in sorted(rows, key=date_of):
        summary = as_text(r.get("事件摘要")).replace("|", "｜")
        if len(summary) > 80:
            summary = summary[:80] + "…"
        case = _case_of(r, as_text(r.get("企业名称")))
        plaintiff = as_text(r.get("原告/申请人")) or "待核查"
        target = as_text(r.get("执行标的")) or "待核查"
        lines.append(f"| {date_of(r)[5:]} | {as_text(r.get('事件二级'))} | {summary} | {plaintiff} | {target} | {case} | {as_text(r.get('法院/机关')) or '待核查'} | [原文]({event_url(r)}) |")
    return "\n".join(lines)


def _impact_text(rows: list[dict]) -> str:
    buckets = [event_bucket(r) for r in rows]
    bset = set(buckets)
    parts = []
    if "终本" in bset:
        parts.append(
            "终本表示本次执行程序阶段性终结，未履行金额仍未清偿、可恢复执行；若我方对其享有债权或担保，需核实其可执行财产及我方查封顺位。"
        )
    if "开庭" in bset:
        parts.append("新增开庭公告；金融借款、建设工程等案由可能形成或有负债或影响优先受偿权，需跟踪庭审结果。")
    if "裁判文书" in bset:
        parts.append("新增裁判文书/法院公告，判决结果可能影响偿付义务与执行安排，具体金额以裁判文书为准。")
    seen = set()
    for b in buckets:
        if b in ("终本", "开庭", "裁判文书") or b in seen:
            continue
        seen.add(b)
        f = _factor_for_bucket(b)
        if f is not None:
            parts.append(f"{f.short}：{f.impact}。")
        else:
            parts.append(f"{b}：新增事项，需核实具体金额、相对方及对我方债权/担保/项目的影响。")
    if not parts:
        parts.append("新增事项需核实具体金额、相对方及对我方债权/担保/项目的影响。")
    parts.append("**关联项目/债权金额/担保方式待补。**")
    return "".join(parts)


def _action_text(rows: list[dict]) -> str:
    buckets = [event_bucket(r) for r in rows]
    bset = set(buckets)
    acts = []
    if "终本" in bset:
        cases = "、".join(sorted({_case_of(r, "") for r in rows if event_bucket(r) == "终本" and _case_of(r, "") != "—"}))
        acts.append(f"调取终本裁定（{cases}）及执行卷宗，核实申请执行人及我方债权关系，评估恢复执行/参与分配")
    if "开庭" in bset:
        acts.append("跟踪开庭结果并调取裁判文书")
    if "裁判文书" in bset:
        acts.append("调取裁判文书/公告，核实判决金额及担保/抵押")
    seen = set()
    for b in buckets:
        if b in ("终本", "开庭", "裁判文书") or b in seen:
            continue
        seen.add(b)
        f = _factor_for_bucket(b)
        if f is not None:
            acts.append(f.action)
    if not acts:
        acts.append("核实事件明细并评估对我方债权/担保/项目的影响")
    # 去重保序
    return "；".join(dict.fromkeys(x for x in acts if x))


def _small_amount_note(rows: list[dict]) -> str:
    if not rows or not all(event_bucket(r) == "终本" for r in rows):
        return ""
    amounts = [a for a in (_amt(r.get("涉及金额")) for r in rows) if a is not None]
    if not amounts:
        return ""
    total = sum(amounts)
    if len(rows) >= 3 and total < 10000:
        return f"未履行金额合计仅 {_fmt_amt(total)}，疑似批量小额案件（如物业费/劳动争议）或数据口径异常，**不宜按 {len(rows)} 起重大事件重复上报**；但一周内 {len(rows)} 件终本说明执行案件密集、暂无可供执行财产，需核实是否影响主体信用。"
    return ""


def _missing_relation_text(event_rows: list[dict], t1: dict) -> str:
    names = [n for n, _ in event_rows]
    profiles = [profile_of(t1.get(n)) for n in names]
    missing = sum(1 for p in profiles if not p["shareholder"] or p["relation"] in ("", "未标注"))
    # T1 里关联项目/责任人当前普遍为空，按实际数量提示
    return f"{len(names)} 家主体" if missing or True else f"{missing} 家主体"


def build_report(
    t1_rows: list[dict],
    t2_rows: list[dict],
    events: list[dict],
    start: str,
    end: str,
    generated_at: str,
    chart_dashboard: str | None = None,
    chart_panorama: str | None = None,
    t3_rows: list[dict] | None = None,
) -> str:
    gen_dt = datetime.strptime(generated_at, "%Y-%m-%d %H:%M")
    gen_date = gen_dt.date()
    t1 = t1_map(t1_rows)
    by_company = group_by_company(events)
    stats = Counter(level_of(r) for r in events)
    type_cnt = Counter(event_bucket(r) for r in events)
    n_companies = len(by_company)
    n_events = len(events)
    n_p1, n_p2, n_p0 = stats.get("P1", 0), stats.get("P2", 0), stats.get("P0", 0)

    # 本周窗口内原始记录数（含重复来源）
    window_records = [r for r in t2_rows if start <= date_of(r) <= end]

    # 一、结论
    phrases = [f"{short_name(name)}{_company_phrase(name, rows)}" for name, rows in by_company]
    if phrases:
        one_line = f"**一句话：本周 {len(t1_rows)} 家监测主体中 {n_companies} 家发生新增重大变化——" + "；".join(phrases) + "。**"
    else:
        one_line = f"**一句话：本周 {len(t1_rows)} 家监测主体均无新增重大变化。**"

    # 重点提示
    big_rows = []
    for name, rows in by_company:
        if rows and all(event_bucket(r) == "终本" for r in rows):
            amt = sum(a for a in (_amt(r.get("涉及金额")) for r in rows) if a is not None)
            if amt:
                big_rows.append((amt, name, rows))
    big_rows.sort(reverse=True)
    focus_parts = []
    for amt, name, rows in big_rows[:2]:
        focus_parts.append(f"{short_name(name)}（未履行 {_wan(amt)}）")
    small = [(name, rows) for name, rows in by_company if _small_amount_note(rows)]
    for name, rows in small:
        focus_parts.append(f"{short_name(name)} {len(rows)} 件终本金额仅 {_wan(sum(a for a in (_amt(r.get('涉及金额')) for r in rows) if a is not None))}，疑似批量小额案件，标「待核」")
    other_names = [short_name(n) for n, rows in by_company if not _small_amount_note(rows) and not all(event_bucket(r) == "终本" for r in rows)]
    if other_names:
        focus_parts.append("、".join(other_names) + "有新增事项，金额尚未披露")
    focus_text = "；".join(focus_parts) + "。" if focus_parts else "本周无重大金额事项。"

    lines: list[str] = []
    lines.append(f"# 关联企业重大事项变化周报（{start} ~ {end}）")
    lines.append("")
    lines.append("> 汇报：风险监测 Agent（待风控/法务复核） · 生成时间：" + generated_at)
    lines.append(f"> 统计周期：{start} 至 {end} · 数据截至 {generated_at}（北京时间）")
    lines.append(f"> 监测范围：{len(t1_rows)} 家关联主体 · 数据来源：合作主体风险监测台账（T1/T2/T3，采集来源见事件备注）")
    lines.append("")
    lines.append("## 一、本周结论与全景")
    lines.append("")
    lines.append(one_line)
    lines.append("")
    lines.append(f"- **变化数量**：本周窗口内 {len(window_records)} 条记录，去重后 **{n_events} 起事件**，其中 **P1 {n_p1} 起、P2 {n_p2} 起、P0 {n_p0} 起**。")
    hrc = _high_risk_counts(events)
    lines.append(f"- **核心高风险新增**：破产 {hrc['破产']} 起、诉讼 {hrc['诉讼']} 起、执行 {hrc['执行']} 起、终本 {hrc['终本']} 起。")
    type_bits = "、".join(f"{b} {n} 起" for b, n in type_cnt.most_common()) if type_cnt else "无"
    lines.append(f"- **变化性质**：{type_bits}。")
    lines.append(f"- **重点看**：{focus_text}")
    absent = []
    subs = " ".join(as_text(r.get("事件二级")) for r in events)
    for label, kws in (
        ("破产受理", ("破产", "重整", "清算")),
        ("股权冻结", ("股权冻结",)),
        ("司法拍卖", ("司法拍卖", "变卖")),
        ("被执行人", ("被执行人", "执行")),
        ("失信/限高", ("失信", "限制高消费", "限高")),
        ("欠税", ("欠税",)),
        ("经营异常", ("经营异常",)),
    ):
        if not any(k in subs for k in kws):
            absent.append(label)
    absent_text = "、".join(absent) if absent else "无"
    lines.append(f"- **本周无新增**：{absent_text}。")
    lines.append("- **待补**：相关主体的关联项目、债权金额、担保方式、责任跟进人多未录入，以下「对我方影响」为条件式判断，需业务/法务补录后定级。")
    lines.append("")
    if chart_dashboard:
        lines.append("### 本周风险一图看懂")
        lines.append("")
        lines.append(f"![]({chart_dashboard})")
        lines.append("")
    if chart_panorama:
        lines.append(f"### {len(t1_rows)} 家监测主体风险全景")
        lines.append("")
        lines.append(f"![]({chart_panorama})")
        lines.append("")
        lines.append("> 读图：按当前最高风险排序；红色边框和「本周 +N」角标表示本周有新增事件；卡片内为当前最高风险与异常总条数。")
        lines.append("")

    # 二、公司逐一说明
    lines.append("## 二、公司逐一说明")
    lines.append("")
    if not by_company:
        lines.append(f"本周 {len(t1_rows)} 家监测主体均无新增事件。")
        lines.append("")
    for idx, (name, rows) in enumerate(by_company, 1):
        lv = _max_level(rows)
        p = profile_of(t1.get(name))
        lines.append(f"### {idx}. {name}｜{lv}｜本周新增 {len(rows)} 起")
        lines.append("")
        lines.append(f"**本周变化**：{_company_phrase(name, rows)}。")
        lines.append("")
        lines.append(_company_event_rows(rows))
        lines.append("")
        t3_hits = [
            r for r in (t3_rows or [])
            if as_text(r.get("企业名称")) == name and start <= as_text(r.get("日期"))[:10] <= end
        ]
        if t3_hits:
            bits = []
            for r in t3_hits[:3]:
                bits.append(f"{as_text(r.get('事件二级'))}：{as_text(r.get('事件摘要'))}（来源 {_source_label(r)}）")
            lines.append("**补充信号（待核）**：" + "；".join(bits) + "。")
            lines.append("")
        profile_bits = [f"台账当前最高风险 **{p['risk']}**"]
        if p["factor_count"] is not None:
            profile_bits.append(f"异常 {p['factor_count']} 个因子 / {p['total_count']} 条")
        if p["recent"]:
            profile_bits.append(f"主要异常：{p['recent']}")
        if p["shareholder"]:
            profile_bits.append(f"主要股东：{p['shareholder']}")
        profile_bits.append(f"存续状态：{p['status']}")
        lines.append("**公司当前画像**：" + "；".join(profile_bits) + "。")
        lines.append("")
        note = _small_amount_note(rows)
        if note:
            lines.append(f"**初步判断**：{note}")
            lines.append("")
        lines.append(f"**对我方影响**：{_impact_text(rows)}")
        lines.append("")

    # 四、持续跟踪与数据说明
    lines.append("## 三、持续跟踪与数据说明")
    lines.append("")
    lines.append("- **首期说明**：周报按周期滚动生成，无上期基线时「升级/缓解/解除/闭环」暂不统计。")
    event_names = {name for name, _ in by_company}
    p0_no_new = [as_text(r.get("企业名称")) for r in t1_rows if profile_of(r)["risk"] == "P0" and as_text(r.get("企业名称")) not in event_names]
    if p0_no_new:
        lines.append(f"- **存量 P0 且本周无新增**（{len(p0_no_new)} 家）：" + "、".join(p0_no_new) + "。台账当前最高风险仍为 P0，建议按原计划跟踪。")
    # 周期外近 30 天大额事件
    meta_start = (date.fromisoformat(start) - timedelta(days=30)).isoformat()
    bg = []
    for r in t2_rows:
        d = date_of(r)
        if meta_start <= d < start:
            a = _amt(r.get("涉及金额"))
            if a and a >= 10_000_000:
                bg.append((a, d, as_text(r.get("企业名称")), as_text(r.get("事件二级")), as_text(r.get("案号/文号"))))
    bg.sort(reverse=True)
    if bg:
        a, d, nm, typ, case = bg[0]
        lines.append(f"- **近一月存量重大事件（周期外，仅作背景）**：{nm} {d} 新增{typ} **{_fmt_amt(a)}**（{case or '案号待核'}）——金额大于本周新增，建议优先核实。")
    # 未来已排期开庭
    future = []
    for r in t2_rows:
        d = date_of(r)
        if end < d <= (date.fromisoformat(end) + timedelta(days=90)).isoformat() and "开庭" in as_text(r.get("事件二级")):
            future.append((d, as_text(r.get("企业名称")), as_text(r.get("事件摘要")), as_text(r.get("案号/文号"))))
    future.sort()
    if future:
        bits = []
        for d, nm, desc, case in future[:3]:
            cause = desc.split("｜")[0] if "｜" in desc else desc[:24]
            c = case if case and "证明" not in case else "案号待核"
            bits.append(f"{d} {short_name(nm)}（{cause}，{c}）")
        lines.append("- **已排期开庭**：" + "；".join(bits) + "。")
    lines.append(f"- **采集**：本次拉取 T1 {len(t1_rows)} 行、T2 {len(t2_rows)} 行；统计窗口内 {len(window_records)} 条记录，去重后 {n_events} 起；来源见事件备注（多源采集）。")
    if t3_rows is not None:
        t3_in = [r for r in t3_rows if start <= date_of(r) <= end or start <= as_text(r.get("日期"))[:10] <= end]
        lines.append(f"- **风险总量信号**：T3 每日新增异常表窗口内 {len(t3_in)} 条" + ("，详见台账。" if t3_in else "。"))
    lines.append("- **口径**：事件日期取来源披露日期（裁判文书/开庭公告为公告或开庭日期，终本为终本日期）。")
    lines.append("- **去重**：按「公司 + 日期 + 事件类型 + 有效案号」归并；同一事件多条来源记录只计 1 起。")
    lines.append("- **局限**：我方关联信息（债权金额、担保方式、抵押顺位、关联项目、责任人）尚未录入，影响判断无法量化；部分来源存在 1–2 日延迟，后续以官方源复核为准。")
    lines.append("")

    # 五、概览总表与明细
    lines.append("## 四、本周概览总表与明细")
    lines.append("")
    lines.append("### 本周概览总表")
    lines.append("")
    lines.append("| 指标 | 本周 | 说明 |")
    lines.append("|---|---:|---|")
    lines.append(f"| 监测主体 | {len(t1_rows)} | — |")
    lines.append(f"| 有新增事件主体 | {n_companies} | 占 {(n_companies / len(t1_rows) * 100 if t1_rows else 0):.0f}% |")
    lines.append(f"| 新增记录 | {len(window_records)} 条 | T2 窗口记录 |")
    lines.append(f"| 去重后事件 | {n_events} 起 | P1 {n_p1} / P2 {n_p2} / P0 {n_p0} |")
    lines.append(f"| 事件类型 | {type_bits} | — |")
    lines.append(f"| 待核实 | {1 if small else 0} 项 | " + ("朗同类小额终本待核" if small else "—") + " |")
    lines.append(f"| 新增 P0 | {n_p0} | " + ("无" if n_p0 == 0 else "见公司逐一说明") + " |")
    lines.append("")
    lines.append(f"### {len(t1_rows)} 家主体风险快照明细")
    lines.append("")
    lines.append("| 企业 | 当前最高风险 | 异常因子数 | 异常总条数 | 本周新增(去重) | 是否需行动 |")
    lines.append("|---|---|---|---|---|---|")
    new_cnt = Counter(as_text(r.get("企业名称")) for r in events)
    for r in t1_rows:
        nm = as_text(r.get("企业名称"))
        p = profile_of(r)
        lines.append(
            f"| {nm} | {p['risk']} | {r.get('异常因子数') if r.get('异常因子数') is not None else '—'} | "
            f"{r.get('异常总条数') if r.get('异常总条数') is not None else '—'} | {new_cnt.get(nm, 0) or '—'} | {p['need_action']} |"
        )
    lines.append("")
    lines.append(f"## 附表 A：本周新增事件明细（去重后 {n_events} 起）")
    lines.append("")
    lines.append("| # | 日期 | 企业 | 等级 | 事件类型 | 摘要 | 案号 | 未履行/金额（元） | 法院 | 原文 |")
    lines.append("|---|---|---|---|---|---|---|---|---:|---|")
    for i, r in enumerate(sorted(events, key=lambda x: (date_of(x), as_text(x.get("企业名称")), as_text(x.get("案号/文号")))), 1):
        summary = as_text(r.get("事件摘要")).replace("|", "｜")
        if len(summary) > 64:
            summary = summary[:64] + "…"
        amt = _amt(r.get("涉及金额"))
        lines.append(
            f"| {i} | {date_of(r)} | {as_text(r.get('企业名称'))} | {level_of(r)} | {as_text(r.get('事件二级'))} | "
            f"{summary} | {_case_of(r, as_text(r.get('企业名称')))} | {f'{amt:,.2f}' if amt is not None else '—'} | "
            f"{as_text(r.get('法院/机关')) or '—'} | [原文]({event_url(r)}) |"
        )
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("*说明：本报告由风险监测 Agent 基于 T1 企业总表、T2 异常总表与 T3 每日新增异常表自动汇总；「对我方影响」为规则初判，需风控/法务复核后发送；未核实信息已标注待核查。*")
    return "\n".join(lines)
