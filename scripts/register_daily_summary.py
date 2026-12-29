# -*- coding: utf-8 -*-
"""每日 T3 收口重建（registrar 唯一写 T3 的最终步骤，08:30 卡片前调用）。

读取本地 SQLite 当日全部事件 + daily_diff 落盘的当日计数 diff（today_count_diff.json），
由 registrar 合并重建当日 T3（每公司一行、无新增一行汇总），不触碰 T2/T1/T6、不发卡片。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.common import db as dbm  # noqa: E402
from src.common.runtime import load_config  # noqa: E402
from src.common.timeutil import now_cst  # noqa: E402
from src.main_agent import orchestrator  # noqa: E402
from src.subagents.registrar import agent as registrar_agent  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="由 registrar 唯一重建合并当日 T3")
    ap.add_argument("--config", default=None)
    ap.add_argument("--day", default="")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    cfg = load_config(args.config)
    day = args.day or now_cst().strftime("%Y-%m-%d")
    conn = dbm.connect(cfg["db_path"])
    try:
        res = registrar_agent.register_events(
            conn, cfg, [], run_id=f"t3-finalize-{day}", day=day,
            entities=orchestrator.load_entities(cfg["watchlist_path"]),
            sources_ok=[], stats={},
            write_t2=False, write_t3=True, write_t1=False, log_t6=False,
            dry_run=args.dry_run,
        )
    finally:
        conn.close()
    print(f"[register_daily_summary] day={day} t3={res.get('t3')} errors={res.get('errors')} dry_run={args.dry_run}")
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
