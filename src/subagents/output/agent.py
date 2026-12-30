# -*- coding: utf-8 -*-
"""产出子 Agent：每日风险卡片 + 周报生成/发布/发群。

输入：飞书 T3（每日新增异常）+ T1/T2（周报数据）；
产出：风控哨兵群每日卡片、周报 Markdown/图表/飞书文档/群链接。
"""
from __future__ import annotations

import json
import re
from datetime import date

from src.common.timeutil import now_cst
from src.subagents.weekly_report import agent as weekly_agent
from src.subagents.weekly_report import lark


def _as_text(v) -> str:
    if isinstance(v, list):
        return "、".join(_as_text(x) for x in v if x not in (None, ""))
    if v is None:
        return ""
    return str(v)


def fetch_t3_today(cfg: dict, day: str | None = None) -> list[dict]:
    fs = cfg["feishu"]
    tables = fs.get("tables") or {}
    tid = tables.get("t3") or tables.get("T3")
    if not tid:
        raise lark.LarkError("未配置 tables.t3")
    day = day or now_cst().strftime("%Y-%m-%d")
    out: list[dict] = []
    offset = 0
    while True:
        d = lark.run([
            "base", "+record-list", "--base-token", fs["base_token"], "--table-id", tid,
            "--as", fs.get("identity", "user"), "--limit", "200", "--offset", str(offset),
            "--format", "json",
        ], timeout=120).get("data") or {}
        cols = d.get("fields") or []
        rows = d.get("data") or []
        if not rows:
            break
        for row in rows:
            out.append({c: row[i] for i, c in enumerate(cols)})
        if len(rows) < 200:
            break
        offset += len(rows)
    return [r for r in out if _as_text(r.get("日期"))[:10] == day]


def _clean_summary(summary: str, factor: str) -> str:
    s = (summary or "").strip()
    for prefix in (f"{factor} 新增", factor):
        if s.startswith(prefix):
            s = s[len(prefix):].lstrip(" ：:，,")
            break
    s = re.sub(r"^\d+\s*条\s*[:：]?\s*", "", s)
    if "明细待补" in s:
        return "明细待补，已触发补采"
    return s


def _first_url(s: str) -> str:
    s = (s or "").strip().split("；")[0].split(";")[0]
    m = re.search(r"\((https?://[^)\s]+)\)", s)
    if m:
        return m.group(1)
    m = re.search(r"https?://[^\s；;，,]+", s)
    return m.group(0) if m else ""


def _rows_by_factor(items: list[dict]) -> list[tuple[tuple[str, str], list[dict]]]:
    """按公司内「因子」聚合，保持首次出现顺序；用于把因子增量行和事件明细行合成一张卡片。"""
    groups: dict[tuple[str, str], list[dict]] = {}
    for r in items:
        code = _as_text(r.get("因子编号")).strip()
        factor = _as_text(r.get("事件二级")) or code or "异常因子"
        key = (code, factor)
        groups.setdefault(key, []).append(r)
    return list(groups.items())


def _factor_detail_lines(rows: list[dict], factor: str) -> list[str]:
    lines: list[str] = []
    for r in rows:
        summary = _clean_summary(_as_text(r.get("事件摘要")), factor)
        if summary:
            lines.append(f"  摘要：{summary}")
        link = _first_url(_as_text(r.get("原文链接")))
        if link:
            lines.append(f"  [原文]({link})")
    return lines


def build_daily_card(rows: list[dict], day: str | None = None, ledger_url: str = "") -> dict:
    day = day or now_cst().strftime("%Y-%m-%d")
    news = [r for r in rows if "有新增" in _as_text(r.get("今日状态"))]
    if news:
        groups: dict[str, list[dict]] = {}
        for r in news:
            groups.setdefault(_as_text(r.get("企业名称")) or "未识别企业", []).append(r)
        blocks = []
        for company, items in groups.items():
            lines = [f"**{company}**"]
            for (code, factor), fits in _rows_by_factor(items):
                inc_rows = [r for r in fits if _as_text(r.get("记录类型")) == "因子增量"]
                det_rows = [r for r in fits if _as_text(r.get("记录类型")) == "事件明细"]
                # 旧格式（无记录类型）兼容：整体当因子增量行展示
                if not inc_rows and not det_rows:
                    inc_rows = list(fits)
                delta = ""
                for r in inc_rows + fits:
                    d = _as_text(r.get("今日新增数"))
                    if d and d != "0":
                        delta = d
                        break
                head = f"- 因子：{factor}" + (f"（+{delta}）" if delta else "")
                lines.append(head)
                if det_rows:
                    # 有事件明细时只展示明细（含当事人/金额/标的等），不再重复因子增量行摘要
                    lines.extend(_factor_detail_lines(det_rows, factor))
                else:
                    lines.extend(_factor_detail_lines(inc_rows, factor))
            blocks.append("\n".join(lines))
        md = "\n\n".join(blocks)
        title = f"企业风险日报 · {day}｜{len(groups)} 家公司有新增"
        template = "red"
        companies = len(groups)
    else:
        md = "今日无任何公司新增。"
        title = f"企业风险日报 · {day}"
        template = "green"
        companies = 0
    if ledger_url:
        md = f"{md}\n\n[查看完整台账]({ledger_url})"
    card = {
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": title}, "template": template},
        "elements": [{"tag": "markdown", "content": md}],
    }
    return {"title": title, "markdown": md, "card": card, "companies": companies,
            "no_new": not news, "day": day, "ledger_url": ledger_url}

def send_daily_card(cfg: dict, day: str | None = None, dry_run: bool = False) -> dict:
    day = day or date.today().isoformat()
    rows = fetch_t3_today(cfg, day)
    ledger_url = (cfg.get("feishu") or {}).get("base_url") or ""
    payload = build_daily_card(rows, day, ledger_url=ledger_url)
    if dry_run:
        return {"ok": True, "dry_run": True, **{k: payload[k] for k in ("title", "markdown", "companies", "no_new", "day", "ledger_url")}}
    fs = cfg["feishu"]
    target = (["--chat-id", fs["report_chat_id"]] if fs.get("report_chat_id")
              else ["--user-id", fs["report_user_id"]])
    identity = fs.get("identity", "user")
    try:
        r = lark.run([
            "im", "+messages-send", *target, "--as", identity,
            "--msg-type", "interactive", "--content", json.dumps(payload["card"], ensure_ascii=False),
        ], timeout=120)
        mid = ((r.get("data") or {}).get("message_id") or "")
        return {"ok": True, "message_id": mid, "mode": "interactive", **{k: payload[k] for k in ("title", "markdown", "companies", "no_new", "day")}}
    except Exception:  # noqa: BLE001  interactive 失败回退 markdown
        r = lark.run([
            "im", "+messages-send", *target, "--as", identity, "--markdown",
            f"**{payload['title']}**\n\n{payload['markdown']}",
        ], timeout=120)
        mid = ((r.get("data") or {}).get("message_id") or "")
        return {"ok": True, "message_id": mid, "mode": "markdown", **{k: payload[k] for k in ("title", "markdown", "companies", "no_new", "day")}}


def run_weekly(**kwargs) -> dict:
    """产出子 Agent 的周报入口：委托 weekly_report 子 Agent 生成/发布/发群。"""
    return weekly_agent.run(**kwargs)


def record_output(kind: str, result: dict) -> None:
    """可选：记录产出日志（不做失败阻断）。"""
    print(f"[output:{kind}] {json.dumps({k: result.get(k) for k in ('ok', 'message_id', 'doc_url', 'companies', 'no_new', 'day')}, ensure_ascii=False)}")
