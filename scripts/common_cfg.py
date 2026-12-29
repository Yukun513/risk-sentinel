# -*- coding: utf-8 -*-
"""scripts/ 公共配置入口：统一从 config/runtime.json 读取，消除硬编码与 CWD 依赖。

- Base token / 表 ID / 身份：config/runtime.json 的 feishu 段（可用环境变量 RISK_BASE_TOKEN 覆盖 token）
- CDP 地址：config/runtime.json 的 sources.cdp_url，或环境变量 RISK_CDP_URL
- 临时产物路径：coverage_raw_path / snapshots_dir（默认 ROOT/data/ 下，相对路径按仓库根目录解析）
- 旧 Base 删除：只有显式设置环境变量 RISK_OLD_BASE_TOKEN 才会删，绝不默认指向当前生产 Base
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.common.runtime import load_config  # noqa: E402

DEFAULT_CDP_URL = "http://127.0.0.1:9222"


def _under_root(val: str | Path) -> Path:
    p = Path(val)
    return p if p.is_absolute() else (ROOT / p).resolve()


def settings(config_path: str | Path | None = None) -> dict:
    cfg = load_config(config_path or os.environ.get("RISK_CONFIG"))
    fs = cfg.get("feishu") or {}
    src = cfg.get("sources") or {}
    return {
        "cfg": cfg,
        "base_token": os.environ.get("RISK_BASE_TOKEN") or fs.get("base_token") or "",
        "tables": fs.get("tables") or {},
        "identity": fs.get("identity") or "user",
        "base_url": fs.get("base_url") or "",
        "db_path": cfg["db_path"],
        "watchlist_path": Path(cfg["watchlist_path"]),
        "cdp_url": src.get("cdp_url") or os.environ.get("RISK_CDP_URL") or DEFAULT_CDP_URL,
        "raw_path": _under_root(cfg.get("coverage_raw_path") or "data/coverage_raw.json"),
        "snap_dir": _under_root(cfg.get("snapshots_dir") or "data/snapshots"),
    }


def require_base_token(s: dict) -> str:
    t = s["base_token"]
    if not t:
        raise SystemExit("未配置 feishu.base_token（请在 config/runtime.json 或环境变量 RISK_BASE_TOKEN 设置）")
    return t


def require_table(s: dict, key: str, override: str = "") -> str:
    tid = override or (s["tables"] or {}).get(key)
    if not tid:
        raise SystemExit(f"未配置飞书表 tables.{key}（请在 config/runtime.json 的 feishu.tables 或命令行参数中指定）")
    return tid


def base_url_for(s: dict, new_base_token: str) -> str:
    m = re.match(r"^(https?://[^/]+)", s.get("base_url") or "")
    return f"{m.group(1) if m else ''}/base/{new_base_token}"
