# -*- coding: utf-8 -*-
"""事件置信度规则。

原则（按 12-29 会议口径）：
- 官方平台（pccz/rmfygg/执行网等人工核验）最高；
- 多源可交叉的明细接口（爱企查免费明细、企查查 MCP）次之；
- 天眼查/启信宝等商业页面计数再次；
- 爱企查 selfIntelData 只有变更提示、无案号金额，最低。
最终以事件字段 `extra.confidence` / `extra.source_tier` 可覆盖。
"""
from __future__ import annotations

SOURCE_CONFIDENCE = {
    "pccz": 95,
    "bankruptcy": 95,
    "rmfygg": 90,
    "auction": 90,
    "manual_zxgk": 98,
    "manual_credit": 98,
    "manual_gsxt": 98,
    "manual_wenshu": 95,
    "manual_zhongdeng": 95,
    "aiqicha": 80,
    "aiqicha_detail": 80,
    "qcc": 82,
    "qcc_mcp": 82,
    "qixin": 70,
    "qcc_page": 65,
    "tyc": 70,
    "tyc_detail": 75,
    "tyc_basic": 75,
    "manual_other": 80,
}
DEFAULT_CONFIDENCE = 60


def score_event(ev: dict) -> int:
    detail = ev.get("detail") or {}
    extra = (detail.get("extra") or {}) if isinstance(detail, dict) else {}
    explicit = extra.get("confidence")
    if explicit is not None:
        try:
            return max(0, min(100, int(float(explicit))))
        except (TypeError, ValueError):
            pass
    if extra.get("change_type") == "risk_intel":
        return 55
    src = str(ev.get("source") or "")
    base = SOURCE_CONFIDENCE.get(src, DEFAULT_CONFIDENCE)
    # 有案号/法院/官方链接的明细略增；纯提示动态不再上调
    if extra.get("change_type") != "risk_intel":
        if ev.get("case_no"):
            base = min(100, base + 3)
        if ev.get("court"):
            base = min(100, base + 2)
    return int(base)


def level_label(score: int) -> str:
    if score >= 90:
        return "高"
    if score >= 70:
        return "中"
    return "低"
