# -*- coding: utf-8 -*-
"""归一化：主体匹配 + 事件分类 + 幂等键。

口径原则：内部口径一律向台账现网选项对齐。
- 事件一级（T2/T3 select）：破产 / 股权变更 / 司法执行 / 主体资格 / 税务 / 信用 / 担保抵押 / 其他
  ⚠ T3 现网无「信用」选项，写 T3 时需降级为「其他」（见 feishu.T3_LEVEL_FALLBACK）
- 严重度：P0/P1/P2/P3，按事件二级（因子）重标，不按采集源
"""
from __future__ import annotations

import re
from typing import Iterable

from ..collector.base import RawItem

# ---- 事件一级（与 T2 现网 select 完全一致）----
CAT_BANKRUPTCY = "破产"
CAT_EQUITY = "股权变更"
CAT_JUDICIAL = "司法执行"
CAT_SUBJECT = "主体资格"
CAT_TAX = "税务"
CAT_CREDIT = "信用"
CAT_GUARANTEE = "担保抵押"
CAT_OTHER = "其他"

# T3 现网 select 只有 7 项，无「信用」
T3_LEVEL_FALLBACK = {CAT_CREDIT: CAT_OTHER}

SOURCE_LABEL = {
    "bankruptcy": "破产网",
    "auction": "司法拍卖平台",
    "pccz": "破产重整案件信息网",
    "rmfygg": "人民法院公告网",
    "aiqicha": "爱企查",
}

# 数据源层级：官方源 vs 商业推导
SOURCE_TIER = {
    "bankruptcy": "L1 官方",
    "auction": "L1 官方",
    "pccz": "L1 官方",
    "rmfygg": "L1 官方",
    "aiqicha": "L2 商业推导",
}


def _norm(s: str) -> str:
    return (s or "").strip().replace(" ", "")


def match_entity(text: str, entities: list[dict]) -> dict | None:
    """按名称/别名做子串匹配，取最长命中；名称长度 <4 不参与。"""
    t = _norm(text)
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
    """破产类 → (事件二级, 严重度)。程序性关键节点为 P0。"""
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
        if any(k in t for k in ("草案", "招募", "遴选", "债权人会议", "表决", "投资人")):
            return "重整", "P1"
        return "重整", "P0"
    if "和解" in t:
        return "和解", "P0"
    if "终结" in t:
        return "破产终结", "P1"
    if any(k in t for k in ("分配", "拍卖", "处置", "变卖")) and "招募" not in t:
        return "破产财产处置", "P1"
    if "清算" in t or "清算公告" in (ann_type or ""):
        if "申请" in t or "审查" in t:
            return "破产申请审查", "P0"
        if "招募" in t:
            return "破产财产处置", "P1"
        return "清算", "P0"
    if "破产申请" in t or "破申" in t or "申请审查" in t:
        return "破产申请审查", "P0"
    return "破产程序公告", "P1"


def classify_litigation(title: str, ann_type: str = "") -> tuple[str, str]:
    """诉讼/执行公告 → (事件二级, 严重度)。二级名对齐台账 T4 的因子名。"""
    t = title or ""
    nt = ann_type or ""
    key = f"{nt} {t}"
    if "拍卖" in key or "变卖" in key:
        return "司法拍卖", "P1"
    if "裁判文书" in nt or "判决" in t or "裁定" in t:
        return "裁判文书", "P2"
    if "执行" in nt or "执行" in t:
        return "被执行人", "P0"
    if "开庭" in key or "传票" in key:
        return "开庭公告", "P2"
    if "起诉状" in key or "上诉状" in key:
        return "立案信息", "P2"
    if "送达" in key:
        return "送达公告", "P2"
    if "公示催告" in key:
        return "公示催告", "P2"
    return "诉讼公告", "P2"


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


def _aiqicha_category(change_type: str) -> str:
    return CAT_SUBJECT if change_type == "status_change" else CAT_OTHER


def _auction_event(title: str, entity: dict) -> tuple[str, str, str]:
    sub, level = classify_auction(title)
    if sub in ("司法拍卖上拍", "司法拍卖二拍", "司法变卖") and any(
        k in title for k in CORE_ASSET_KEYWORDS
    ):
        level = "P0" if entity.get("is_core") else "P1"
    return CAT_JUDICIAL, sub, level


def build_event(item: RawItem, entity: dict, cfg: dict | None = None) -> dict:
    title = item.title or ""
    extra = item.extra or {}
    nt = extra.get("announcement_type", "")

    if item.source == "bankruptcy":
        category = CAT_BANKRUPTCY
        sub, level = classify_bankruptcy(title, nt)
    elif item.source == "pccz":
        category = CAT_BANKRUPTCY
        sub, level = classify_bankruptcy(title, nt)
    elif item.source == "rmfygg":
        group = extra.get("group") or (
            "bankruptcy" if nt in ("破产文书", "清算公告") else "litigation"
        )
        if group == "bankruptcy":
            category = CAT_BANKRUPTCY
            sub, level = classify_bankruptcy(title, nt)
        elif nt in ("拍卖公告", "变卖公告"):
            category, sub, level = _auction_event(title, entity)
        else:
            category = CAT_JUDICIAL
            sub, level = classify_litigation(title, nt)
    elif item.source == "auction":
        category, sub, level = _auction_event(title, entity)
    elif item.source == "aiqicha":
        ct = extra.get("change_type", "")
        category = _aiqicha_category(ct)
        if ct == "status_change":
            sub, level = "存续状态变更", "P0"
        elif ct == "risk_change":
            sub, level = "风险总量变动", "P1"
        else:
            sub, level = nt or "商业数据变动", "P2"
    else:
        category = CAT_OTHER
        sub, level = "未分类", "P2"

    # 幂等键：同一主体同一源同一源内 ID 唯一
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
        "case_no": item.case_no or "",
        "court": item.court or "",
        "source": item.source,
        "source_url": item.url,
        "level": level,
        "confidence": 100,
        "detail": {
            "source_id": item.source_id,
            "raw_text": item.raw_text[:2000] if item.raw_text else "",
            "extra": extra,
        },
    }


def build_events(
    items: Iterable[RawItem], entities: list[dict], cfg: dict | None = None
) -> list[dict]:
    """标题命中主体 → 生成事件。命中不到主体的条目丢弃（不猜）。"""
    out = []
    for it in items:
        haystack = " ".join(
            [it.title or "", (it.extra or {}).get("tosend_people", "") or ""]
        )
        ent = match_entity(haystack, entities) or match_entity(it.raw_text, entities)
        if not ent:
            continue
        out.append(build_event(it, ent, cfg))
    return out
