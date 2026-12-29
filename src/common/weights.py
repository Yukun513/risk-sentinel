# -*- coding: utf-8 -*-
"""35 因子风险权重：初始权重 + 人工覆盖 + 加权得分。

- 初始权重来自 `config/factor_weights.json`（可人工调整；权重 0 表示剔除该因子）；
- runtime `factor_weights` / `factor_weights_path` 可覆盖；
- 加权得分 = Σ(因子当前计数 × 因子权重)，供 T1「加权风险得分」列与报告使用。
"""
from __future__ import annotations

import json
from pathlib import Path

from .runtime import REPO_ROOT, load_config

DEFAULT_PATH = REPO_ROOT / "config" / "factor_weights.json"
SCORE_FIELD = "加权风险得分"


def _normalize(d: dict) -> dict[str, float]:
    out: dict[str, float] = {}
    for k, v in (d or {}).items():
        code = str(k).upper().lstrip("L").zfill(2)
        try:
            out[code] = float(v)
        except (TypeError, ValueError):
            continue
    return out


def default_weights() -> dict[str, float]:
    if DEFAULT_PATH.exists():
        try:
            data = json.loads(DEFAULT_PATH.read_text(encoding="utf-8"))
            w = _normalize(data.get("weights") if isinstance(data, dict) else data)
            if w:
                return w
        except Exception:  # noqa: BLE001
            pass
    return {f"{i:02d}": 1.0 for i in range(1, 36)}


def load_weights(cfg: dict | None = None) -> dict[str, float]:
    w = default_weights()
    cfg = cfg or {}
    path = cfg.get("factor_weights_path")
    if path:
        p = Path(path)
        if not p.is_absolute():
            p = REPO_ROOT / p
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                w.update(_normalize(data.get("weights") if isinstance(data, dict) else data))
            except Exception:  # noqa: BLE001
                pass
    if isinstance(cfg.get("factor_weights"), dict):
        w.update(_normalize(cfg["factor_weights"]))
    return w


def weighted_score(factor_values: dict[str, int | float] | None, weights: dict[str, float] | None = None) -> float:
    vals = factor_values or {}
    w = weights or default_weights()
    total = 0.0
    for code, v in vals.items():
        key = str(code)
        if key not in w:
            try:
                from src.subagents.normalizer.factors import parse_factor
                f = parse_factor(key)
                key = f.code if f is not None else key.upper().lstrip("L").zfill(2)
            except Exception:  # noqa: BLE001
                key = key.upper().lstrip("L").zfill(2)
        wt = float(w.get(key, 0) or 0)
        if wt <= 0:
            continue
        try:
            total += float(v or 0) * wt
        except (TypeError, ValueError):
            continue
    return round(total, 2)


def enabled_codes(weights: dict[str, float] | None = None) -> list[str]:
    w = weights or default_weights()
    return sorted(c for c, v in w.items() if float(v or 0) > 0)


def load_weights_for_path(config_path: str | None = None) -> dict[str, float]:
    try:
        return load_weights(load_config(config_path))
    except Exception:  # noqa: BLE001
        return default_weights()
