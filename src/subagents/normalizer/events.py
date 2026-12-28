# -*- coding: utf-8 -*-
"""归一化：主体匹配 + 事件分类 + 幂等键。"""
from __future__ import annotations

from typing import Iterable

from ..collector.base import RawItem


def _norm(s: str) -> str:
    return (s or "").strip().replace(" ", "")


def match_entity(title: str, entities: list[dict]) -> dict | None:
    """按名称/别名做子串匹配，取最长命中；名称长度 <4 不参与。"""
    t = _norm(title)
    if not t:
        return None
    best = None
    best_len = 0
    for ent in entities:
        if (ent.get("status") or "active") != "active":
            continue
        needles = [ent.get("name", "")] + list(ent.get("aliases") or [])
        for n in needles:
            n = _norm(n)
            if len(n) < 4:
                continue
            if n in t and len(n) > best_len:
                best = ent
                best_len = len(n)
    return best


def classify_bankruptcy(title: str, ann_type: str = "") -> tuple[str, str]:
    """返回 (subcategory, level)。默认 P0 为程序性关键节点。"""
    t = title or ""
    if "债权申报" in t:
        return "债权申报公告", "P0"
    if "管理人" in t and ("指定" in t or "招募" in t):
        return "管理人指定", "P0"
    if "宣告破产" in t:
        return "破产宣告", "P0"
    if "受理" in t:
        return "破产受理", "P0"
    if "重整" in t:
        return "重整", "P0"
    if "和解" in t:
        return "和解", "P0"
    if "终结" in t:
        return "破产终结", "P1"
    if any(k in t for k in ("分配", "拍卖", "处置", "变卖")) and "招募" not in t:
        return "破产财产处置", "P1"
    if "清算" in t:
        if "申请" in t or "审查" in t:
            return "破产申请审查", "P0"
        if "招募" in t:
            return "破产财产处置", "P1"
        return "清算", "P0"
    if "破产申请" in t or "破申" in t or "申请审查" in t:
        return "破产申请审查", "P0"
    if "破产" in t or "清算" in (ann_type or ""):
        return "破产程序公告", "P1"
    return "破产程序公告", "P1"


def classify_auction(title: str) -> tuple[str, str]:
    t = title or ""
    if "流拍" in t:
        return "司法拍卖流拍", "P2"
    if "股权" in t:
        return "股权司法拍卖", "P1"
    if "变卖" in t:
        return "司法变卖", "P1"
    if "二拍" in t or "重新拍卖" in t:
        return "司法拍卖二拍", "P1"
    return "司法拍卖上拍", "P1"


CORE_ASSET_KEYWORDS = ("不动产", "土地", "房产", "房地产", "在建工程", "厂房", "商业")


def build_event(item: RawItem, entity: dict, cfg: dict | None = None) -> dict:
    title = item.title or ""
    if item.source == "bankruptcy":
        category = "破产"
        sub, level = classify_bankruptcy(title, (item.extra or {}).get("announcement_type", ""))
    elif item.source == "auction":
        category = "司法诉讼执行"
        sub, level = classify_auction(title)
        if sub in ("司法拍卖上拍", "司法拍卖二拍", "司法变卖") and any(k in title for k in CORE_ASSET_KEYWORDS):
            level = "P0" if entity.get("is_core") else "P1"
    else:
        category = "其他"
        sub, level = "未分类", "P2"

    norm_key = f"{entity['name']}|{item.source}|{item.source_id}"
    return {
        "norm_key": norm_key,
        "entity_name": entity["name"],
        "credit_code": entity.get("credit_code") or "",
        "category": category,
        "subcategory": sub,
        "title": title,
        "occur_date": item.occur_date,
        "amount": item.amount,
        "case_no": item.case_no,
        "court": item.court,
        "source": item.source,
        "source_url": item.url,
        "level": level,
        "confidence": 100,
        "detail": {
            "source_id": item.source_id,
            "extra": item.extra or {},
        },
    }


def build_events(items: Iterable[RawItem], entities: list[dict], cfg: dict | None = None) -> list[dict]:
    out = []
    for it in items:
        ent = match_entity(it.title, entities)
        if not ent:
            continue
        out.append(build_event(it, ent, cfg))
    return out
