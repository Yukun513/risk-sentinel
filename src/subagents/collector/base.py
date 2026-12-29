# -*- coding: utf-8 -*-
"""采集适配器公共结构。

约定：adapter 只负责「读源 + 产出 RawItem」，不判断风险等级、不写 T3。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class RawItem:
    source: str            # bankruptcy / auction / pccz / rmfygg / aiqicha ...
    source_id: str         # 源内唯一 ID（公告ID / 标的ID / 文书ID）
    title: str
    occur_date: str = ""   # YYYY-MM-DD
    url: str = ""
    amount: float | None = None
    case_no: str = ""
    court: str = ""
    raw_text: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class CollectResult:
    source: str
    items: list[RawItem]
    status: str = "ok"     # ok / partial / failed / skipped
    error: str = ""
