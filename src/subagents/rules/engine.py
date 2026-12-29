# -*- coding: utf-8 -*-
"""规则引擎（MVP：级别兜底与组合信号占位）。"""
from __future__ import annotations


def apply_rules(event: dict, entity: dict, cfg: dict | None = None) -> dict:
    """目前只做兜底：确保 level 合法；后续组合信号在此扩展。"""
    if event.get("level") not in ("P0", "P1", "P2", "P3"):
        event["level"] = "P2"
    return event
