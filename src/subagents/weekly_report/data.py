# -*- coding: utf-8 -*-
"""周报数据层：拉取 T1/T2、时间窗口过滤、事件去重与字段归一。"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from src.common.runtime import REPO_ROOT
from src.subagents.normalizer.factors import parse_factor
from src.subagents.weekly_report import lark

FACTOR_TOP_N = 3


# ---------- 字段归一 ----------
def as_text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, list):
        return "、".join(as_text(x) for x in v if x not in (None, ""))
    if isinstance(v, dict):
        return str(v.get("text") or v.get("name") or v.get("value") or "")
    return str(v)


def level_of(r: dict) -> str:
    v = r.get("严重度")
    if isinstance(v, list):
        return str(v[0]) if v else ""
    return str(v or "")


def date_of(r: dict) -> str:
    v = r.get("事件日期")
    if isinstance(v, list):
        v = v[0] if v else None
    if isinstance(v, dict):
        v = v.get("value") or v.get("text")
    if isinstance(v, str) and len(v) >= 10:
        return v[:10]
    return ""


def first(v, default: str = "") -> str:
    if isinstance(v, list):
        return as_text(v[0]) if v else default
    return as_text(v) or default


# ---------- 拉取 ----------
def fetch_table(cfg: dict, key: str, out_path: Path) -> list[dict]:
    """从飞书 Base 拉取整表并导出 ndjson，返回记录列表。"""
    fs = cfg["feishu"]
    tables = fs["tables"]
    table_id = tables.get(key) or tables.get(key.upper()) or tables.get(key.lower())
    if not table_id:
        raise lark.LarkError(f"配置缺少飞书表 {key}")
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        rel = out_path.resolve().relative_to(REPO_ROOT)
    except ValueError:
        rel = out_path
    lark.run(
        [
            "base", "+record-list",
            "--base-token", fs["base_token"],
            "--table-id", table_id,
            "--as", fs.get("identity", "user"),
            "--format", "ndjson",
            "--output", str(rel),
            "--overwrite",
        ],
        cwd=REPO_ROOT,
        require_ok=False,
    )
    rows = []
    with out_path.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def load_cached(path: Path) -> list[dict]:
    rows = []
    with Path(path).open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


# ---------- 事件去重 ----------
def valid_case(text: str) -> str:
    """提取有效案号；过滤「不动产证明」等非案号字段。"""
    text = as_text(text)
    if not text:
        return ""
    m = re.search(r"[（(]\s*(\d{4})\s*[）)]\s*([^\s，,；;]{2,24}?号)", text)
    if not m:
        return ""
    body = m.group(2)
    if "证明" in body:
        return ""
    return f"{m.group(1)}{body}"


def event_bucket(r: dict) -> str:
    t = as_text(r.get("事件二级"))
    if "终本" in t:
        return "终本"
    if "开庭" in t:
        return "开庭"
    if "裁判文书" in t or "法院公告" in t:
        return "裁判文书"
    f = parse_factor(t)
    if f is not None:
        return f.short
    return t or "其他"


def dedupe(rows: list[dict]) -> list[dict]:
    """按 公司+日期+事件类型 归并；同组有效案号>=2 时保留多个案件，否则合并为一条。"""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        groups[(as_text(r.get("企业名称")), date_of(r), event_bucket(r))].append(r)

    out: list[dict] = []
    for _, recs in groups.items():
        by_case: dict[str, dict] = {}
        no_case: list[dict] = []
        for r in recs:
            c = valid_case(r.get("案号/文号")) or valid_case(r.get("事件摘要"))
            if c:
                by_case.setdefault(c, r)
            else:
                no_case.append(r)
        if len(by_case) >= 2:
            out.extend(by_case.values())
        elif len(by_case) == 1:
            out.append(next(iter(by_case.values())))
        else:
            out.append(no_case[0])
    return out


def filter_window(rows: list[dict], start: str, end: str) -> list[dict]:
    return [r for r in rows if start <= date_of(r) <= end]


def sort_events(events: list[dict]) -> list[dict]:
    return sorted(events, key=lambda r: (date_of(r), as_text(r.get("企业名称")), as_text(r.get("案号/文号"))))


def _amount_of(r: dict) -> float:
    try:
        return float(str(r.get("涉及金额")).replace(",", "")) if r.get("涉及金额") not in (None, "") else 0.0
    except Exception:
        return 0.0


def company_sort_key(name: str, events: list[dict]) -> tuple:
    order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
    mine = [r for r in events if as_text(r.get("企业名称")) == name]
    lv = min((order.get(level_of(r), 9) for r in mine), default=9)
    amount = sum(_amount_of(r) for r in mine)
    return (lv, -amount, -len(mine), name)


def group_by_company(events: list[dict]) -> list[tuple[str, list[dict]]]:
    groups = defaultdict(list)
    for r in events:
        groups[as_text(r.get("企业名称"))].append(r)
    return [(name, sorted(rows, key=lambda r: (level_of(r), date_of(r)))) for name, rows in sorted(groups.items(), key=lambda kv: company_sort_key(kv[0], events))]


# ---------- T1 画像 ----------
def t1_map(t1_rows: list[dict]) -> dict[str, dict]:
    return {as_text(r.get("企业名称")): r for r in t1_rows if as_text(r.get("企业名称"))}


def profile_of(t1_row: dict | None) -> dict:
    r = t1_row or {}
    recent = as_text(r.get("最近重大事件"))
    items = [x.strip() for x in recent.split("；") if x.strip()] if recent and recent != "暂无异常" else []
    return {
        "risk": first(r.get("当前最高风险"), "无"),
        "factor_count": r.get("异常因子数"),
        "total_count": r.get("异常总条数"),
        "recent": "、".join(items[:FACTOR_TOP_N]),
        "shareholder": as_text(r.get("主要股东")),
        "status": as_text(r.get("当前存续状态")) or "—",
        "relation": first(r.get("与我方关系"), "未标注"),
        "need_action": first(r.get("是否需行动"), "—"),
    }


SHORT = {
    "朗基地产集团有限公司": "朗基地产集团",
    "成都朗博企业管理有限公司": "成都朗博",
    "成都中电投资管理有限公司": "成都中电投资",
    "成都朗基恒兴建设集团有限公司": "成都朗基恒兴建设",
    "成都市望锦汇地产有限公司": "成都市望锦汇地产",
    "成都朗基恒泰商业管理有限公司": "成都朗基恒泰商管",
    "成都朗淮企业管理有限公司": "成都朗淮",
    "成都朗吉企业管理有限公司": "成都朗吉",
    "陕西大江置业有限公司": "陕西大江置业",
    "成都创享朗鸿企业管理中心（有限合伙）": "成都创享朗鸿",
    "成都奥源投资管理有限公司": "成都奥源投资",
    "四川朗鸿房地产开发有限公司": "四川朗鸿房地产",
    "宁波远懿昌邦投资管理合伙企业（有限合伙）": "宁波远懿昌邦",
    "宁波梅山保税港区桓志企业管理咨询有限公司": "宁波梅山桓志",
    "深圳忠瑞投资发展有限公司": "深圳忠瑞投资",
    "西安百益实业有限公司": "西安百益实业",
    "西安百益兴东置业有限公司": "西安百益兴东置业",
    "深圳市中鼎实业有限公司": "深圳市中鼎实业",
    "上海协信小镇建设发展有限公司": "上海协信小镇",
    "重庆嘉源企业管理咨询有限公司": "重庆嘉源企管",
    "佛澳城置业（佛山）有限公司": "佛澳城置业(佛山)",
    "佛澳城开发建设（佛山）有限公司": "佛澳城开发建设(佛山)",
    "重庆协信控股集团阿卡迪亚房地产开发有限公司": "重庆协信阿卡迪亚",
    "重庆远沃房地产开发有限公司": "重庆远沃房地产",
    "成都达悦实业有限公司": "成都达悦实业",
    "重庆朗同房地产开发有限公司": "重庆朗同房地产",
    "四川荃森实业股份有限公司": "四川荃森实业",
    "宁波远吉朗融投资管理合伙企业（有限合伙）": "宁波远吉朗融",
    "宁波梅山保税港区远灏企业管理咨询有限公司": "宁波梅山远灏",
    "重庆正弘朗源置业发展有限公司": "重庆正弘朗源置业",
    "成都市朗源房地产开发有限公司": "成都市朗源房地产",
}


def short_name(name: str) -> str:
    if name in SHORT:
        return SHORT[name]
    return re.sub(r"(股份有限公司|有限责任公司|有限公司|集团有限公司)$", "", name)


def event_url(r: dict) -> str:
    s = as_text(r.get("原文链接"))
    m = re.search(r"\]\((https?://[^)]+)\)", s)
    return m.group(1) if m else s


def summarize(events: list[dict], t1_rows: list[dict]) -> dict:
    levels = Counter(level_of(r) for r in events)
    types = Counter(event_bucket(r) for r in events)
    companies = {as_text(r.get("企业名称")) for r in events}
    return {
        "entities": len(t1_rows),
        "companies": len(companies),
        "events": len(events),
        "levels": dict(levels),
        "types": dict(types),
        "p1": levels.get("P1", 0),
        "p2": levels.get("P2", 0),
        "p0": levels.get("P0", 0),
    }
