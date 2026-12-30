# -*- coding: utf-8 -*-
"""登记入口（三层视图路径）：从 v_t3_daily / v_source_observations 登记 T2/T3/T1。

用法：
    python scripts/register_layered.py --day 2026-12-30 --dry-run
    python scripts/register_layered.py --day 2026-12-30
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from common_cfg import settings  # noqa: E402
from src.common import db as dbm  # noqa: E402
from src.subagents.registrar import source_views  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--day", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-t1", action="store_true")
    ap.add_argument("--no-t2", action="store_true")
    ap.add_argument("--no-t3", action="store_true")
    args = ap.parse_args()
    s = settings(args.config)
    cfg = s["cfg"]
    day = args.day or __import__("datetime").date.today().isoformat()
    conn = dbm.connect(s["db_path"])
    try:
        res = source_views.register_layered(
            conn, cfg, day,
            write_t2=not args.no_t2, write_t3=not args.no_t3,
            write_t1=not args.no_t1, dry_run=args.dry_run,
        )
    finally:
        conn.close()
    print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
