# -*- coding: utf-8 -*-
"""统一配置加载（fail-closed）。

- 默认读取仓库根目录 config/runtime.json
- 相对路径按仓库根目录解析
- 必填项缺失直接抛 ConfigError，不静默降级
"""
from __future__ import annotations

import json
import os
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
    # 仅解析本地路径类配置；URL（如 cdp_url）或 Cookie 字符串等敏感串原样保留
    def _is_plain_value(k: str, v) -> bool:
        s = str(v)
        return (not v or "://" in s or k.endswith("_cookie") or k.endswith("_url")
                or "=" in s[:40] or Path(s).is_absolute())

    cfg["sources"] = {
        k: (v if _is_plain_value(k, v) else str((REPO_ROOT / v).resolve()))
        for k, v in cfg["sources"].items()
    }

    # 合并独立 secrets 文件（不入库），避免 Cookie 明文写入 runtime.json。
    # 优先级：环境变量 RISK_SECRETS_PATH > 配置文件 secrets_path > 配置文件同目录 secrets.json。
    sec_env = os.environ.get("RISK_SECRETS_PATH") or cfg.get("secrets_path")
    if sec_env:
        sec_path = Path(sec_env)
        if not sec_path.is_absolute():
            sec_path = (REPO_ROOT / sec_path).resolve()
    else:
        sec_path = p.parent / "secrets.json"
    if sec_path.exists():
        try:
            sec = json.loads(sec_path.read_text(encoding="utf-8")) or {}
        except Exception as e:
            raise ConfigError(f"secrets 文件解析失败: {sec_path}: {e}") from e
        sec_sources = sec.get("sources") if isinstance(sec.get("sources"), dict) else {}
        ck = sec.get("aiqicha_cookie") or sec_sources.get("aiqicha_cookie")
        if ck and str(ck).strip():
            cfg["sources"]["aiqicha_cookie"] = str(ck).strip()
    return cfg
