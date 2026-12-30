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
from .factors import FACTORS, parse_factor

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
    "shcpe": "上海票据交易所",
    "aiqicha": "爱企查",
}

# 数据源层级：官方源 vs 商业推导
SOURCE_TIER = {
    "bankruptcy": "L1 官方",
    "auction": "L1 官方",
    "pccz": "L1 官方",
    "rmfygg": "L1 官方",
    "shcpe": "L1 官方",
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


_LITIGATION_TO_FACTOR = {
    "开庭公告": "18",
    "立案信息": "17",
    "裁判文书": "19",
    "被执行人": "20",
    "司法拍卖": "25",
}


def _is_core_auction(text: str, entity: dict) -> bool:
    return bool(entity.get("is_core")) and any(k in (text or "") for k in CORE_ASSET_KEYWORDS)


def build_event(item: RawItem, entity: dict, cfg: dict | None = None) -> dict | None:
    """把 RawItem 归一化为事件；二级统一为 T1 的 35 个标准因子名。

    无法归入 35 因子（如爱企查无法归因明细的风险总数变动、公示催告等）返回 None。
    """
    title = item.title or ""
    extra = item.extra or {}
    nt = extra.get("announcement_type", "")
    sub_type = ""  # 更细颗粒度的原始节点/事项，保存在 detail.sub_type 供追溯

    if item.source == "pccz" and extra.get("factor_code") in ("26", "27"):
        # 公开案件库结构化类型直接指定（1 破产审查→26，2 破产案件→27）
        factor = parse_factor(extra["factor_code"])
        level = factor.level
        sub_type = extra.get("sub_type") or nt or factor.short
    elif item.source in ("bankruptcy", "pccz"):
        sub_type, level = classify_bankruptcy(title, nt)
        factor = parse_factor("26" if sub_type == "破产申请审查" else "27")
    elif item.source == "rmfygg":
        group = extra.get("group") or (
            "bankruptcy" if nt in ("破产文书", "清算公告", "破产公告", "债权人会议") else "litigation"
        )
        if group == "bankruptcy":
            sub_type, level = classify_bankruptcy(title, nt)
            factor = parse_factor("26" if sub_type == "破产申请审查" else "27")
        elif nt in ("拍卖公告", "变卖公告"):
            factor = parse_factor("25")
            sub_type = "变卖" if "变卖" in nt else "拍卖"
            level = "P0" if _is_core_auction(title + (item.raw_text or ""), entity) else "P1"
        else:
            sub_type, level = classify_litigation(title, nt)
            code = _LITIGATION_TO_FACTOR.get(sub_type)
            if not code:
                return None
            factor = FACTORS[code]
    elif item.source == "auction":
        sub_type, _lv = classify_auction(title)
        factor = parse_factor("25")
        level = "P0" if _is_core_auction(title + (item.raw_text or ""), entity) and sub_type != "司法拍卖流拍" else "P1"
    elif item.source == "aiqicha":
        ct = extra.get("change_type", "")
        if ct == "status_change":
            factor, level = parse_factor("10"), "P0"
            sub_type = "存续状态变更"
        elif ct in ("biz_change", "list_add", "stock_delta", "risk_intel"):
            factor = parse_factor(extra.get("factor_code") or nt)
            if not factor:
                return None
            level = factor.level
            sub_type = extra.get("sub_type") or factor.short
        else:
            # risk_change 等无法归因到单一因子的总量信号不落 35 因子事件
            return None
    else:
        # 未知源：带合法 factor_code 的直接归入对应 35 因子；否则仅在能识别为破产类时归入 27
        explicit = parse_factor(str(extra.get("factor_code") or "")) if extra.get("factor_code") else None
        if explicit is not None:
            factor = explicit
            level = str(extra.get("level") or "").upper() if str(extra.get("level") or "").upper() in ("P0", "P1", "P2", "P3") else explicit.level
            sub_type = extra.get("sub_type") or nt or explicit.short
        elif "破产" in title or "破" in nt:
            factor, sub_type, level = parse_factor("27"), nt or "破产公告", "P1"
        else:
            return None

    if item.source == "rmfygg":
        if factor.code == "20":
            note = ("近似口径：来源人民法院公告网执行类公告（执行文书/执行公告）映射为20被执行人，"
                    "非执行信息公开网被执行人全量明细，与天眼查计数存在重叠/口径差")
        else:
            note = "口径说明：来源人民法院公告网公告，非对应因子官方全量明细，与天眼查计数/明细可能存在重叠"
        extra = {**extra, "caliber_note": note}
    elif item.source == "shcpe":
        note = ("口径说明：来源上海票据交易所《信用信息未披露名单》（月频发布，官方名单），"
                "对象为当月有承兑业务/逾期/月末承兑余额但未在规定期限完整披露信用信息的承兑人；"
                "原「承兑人逾期名单」「持续逾期名单」已于 2026-02 起停发，"
                "本名单不等同于旧「持续逾期」口径，亦无逾期票据金额/持续天数")
        extra = {**extra, "caliber_note": note}

    norm_key = f"{entity['name']}|{item.source}|{item.source_id}"
    return {
        "norm_key": norm_key,
        "entity_name": entity["name"],
        "credit_code": entity.get("credit_code") or "",
        "category": factor.category,
        "subcategory": factor.name,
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
            "factor_id": factor.id,
            "factor_code": factor.code,
            "sub_type": sub_type,
            "source_id": item.source_id,
            "raw_text": item.raw_text[:2000] if item.raw_text else "",
            "extra": extra,
        },
    }


def build_events(
    items: Iterable[RawItem], entities: list[dict], cfg: dict | None = None
) -> list[dict]:
    """标题/当事人命中主体 → 生成事件。命中不到主体或无法归入 35 因子的条目丢弃（不猜）。"""
    out = []
    for it in items:
        haystack = " ".join(
            [it.title or "", (it.extra or {}).get("tosend_people", "") or ""]
        )
        # 优先用信用代码精确绑定主体，文本匹配只做兜底（欠税/冻结等明细标题常无公司全名）
        cc = str((it.extra or {}).get("entity_credit_code") or (it.extra or {}).get("credit_code") or "").strip().upper()
        ent = None
        if cc:
            ent = next((e for e in entities if str(e.get("credit_code") or "").strip().upper() == cc), None)
        ent = ent or match_entity(haystack, entities) or match_entity(it.raw_text, entities)
        if not ent:
            continue
        ev = build_event(it, ent, cfg)
        if ev is not None:
            out.append(ev)
    return out
