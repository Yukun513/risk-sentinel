# -*- coding: utf-8 -*-
"""会话体检：检查 Chrome CDP 是否在线（登录态需人工确认时只告警不重试）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from common_cfg import settings  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--cdp", default=None)
    args = ap.parse_args()
    s = settings(args.config)
    url = (args.cdp or s["cdp_url"]).rstrip("/") + "/json/version"
    try:
        r = requests.get(url, timeout=8)
        d = r.json() if r.ok else {}
        browser = d.get("Browser") or "unknown"
        print(f"session check: CDP OK {url} browser={browser}")
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"session check: CDP FAIL {url} error={str(e)[:160]}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
