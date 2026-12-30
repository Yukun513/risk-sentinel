# -*- coding: utf-8 -*-
"""月频刷新上海票据交易所《信用信息未披露名单》并匹配当下主体（因子 34 上游）。

用法：
    python scripts/collect_shcpe.py [--config config/runtime.json] [--force] [--article-id A...]

说明：
- 只下载「最新一期」全量名单 PDF（约 3400 家）落本地 shcpe_list_raw，
  再按主体统一社会信用代码一次性匹配写 shcpe_entity_hit，不逐家查询平台；
- 幂等：最新期次已入库时默认跳过下载，仅重跑匹配；--force 强制重下；
- 只写本地 SQLite，不写飞书；当月无新期次时重复运行不会产生额外请求压力。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from common_cfg import settings  # noqa: E402
from src.common import db as dbm  # noqa: E402
from src.subagents.collector import shcpe_adapter  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="票交所《信用信息未披露名单》月频刷新 + 主体匹配")
    ap.add_argument("--config", default=None)
    ap.add_argument("--article-id", default="")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()

    cfg = settings(args.config)["cfg"]
    conn = dbm.connect(cfg["db_path"])
    try:
        st = shcpe_adapter.refresh_monthly(
            cfg, conn, article_id=args.article_id, force=args.force
        )
        print(json.dumps(st, ensure_ascii=False, indent=2))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
