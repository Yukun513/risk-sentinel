# -*- coding: utf-8 -*-
"""统一配置加载（fail-closed）。

- 默认读取仓库根目录 config/runtime.json
- 相对路径按仓库根目录解析
- 必填项缺失直接抛 ConfigError，不静默降级
"""
from __future__ import annotations

import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = REPO_ROOT / "config" / "runtime.json"

REQUIRED_KEYS = ["db_path", "evidence_dir", "raw_dir", "watchlist_path", "sources"]


class ConfigError(RuntimeError):
    pass


def load_config(path: str | Path | None = None) -> dict:
    p = Path(path) if path else DEFAULT_CONFIG
    if not p.exists():
        raise ConfigError(f"配置文件不存在: {p}")
    try:
        cfg = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        raise ConfigError(f"配置文件解析失败: {p}: {e}") from e

    missing = [k for k in REQUIRED_KEYS if not cfg.get(k)]
    if missing:
        raise ConfigError(f"配置缺少必填项: {missing}")

    # 相对路径按仓库根目录解析
    for key in ("db_path", "evidence_dir", "raw_dir", "watchlist_path"):
        cfg[key] = str((REPO_ROOT / cfg[key]).resolve())
    # 仅解析本地路径类配置；URL（如 cdp_url）或空串原样保留
    cfg["sources"] = {
        k: (v if (not v or "://" in str(v) or Path(str(v)).is_absolute())
            else str((REPO_ROOT / v).resolve()))
        for k, v in cfg["sources"].items()
    }
    return cfg
