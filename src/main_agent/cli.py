# -*- coding: utf-8 -*-
"""命令行入口：
    python -m src.main_agent.cli run --mode dry-run
    python -m src.main_agent.cli run --sources bankruptcy,auction
    python -m src.main_agent.cli stats
"""
from __future__ import annotations

import argparse
import json
import sys

from src.common.runtime import load_config
from src.common import db as dbm
from src.main_agent import orchestrator
from src.subagents.notifier import feishu


def cmd_run(args) -> int:
    sources = [s.strip() for s in args.sources.split(",") if s.strip()] if args.sources else None
    r = orchestrator.run(
        mode=args.mode,
        sources=sources,
        cfg_path=args.config,
        limit_entities=args.limit_entities or None,
    )
    print(f"run_id={r['run_id']} mode={r['mode']} entities={r['entities']} new={r['total_new']}")
    for name, s in r["stats"].items():
        print(
            f"  [{name}] status={s.get('status')} items={s.get('items')} "
            f"matched={s.get('matched')} new={s.get('new_events')} dup={s.get('duplicates')}"
            + (f" error={s.get('error')}" if s.get("error") else "")
        )
    if args.show:
        for ev in r["events"][: args.show]:
            print(
                f"  - {ev['level']} {ev['entity_name']} | {ev['category']}/{ev['subcategory']} | "
                f"{ev.get('occur_date')} | {ev['title'][:60]}"
            )
    if args.feishu or args.report:
        cfg = load_config(args.config)
        cfg["_entities"] = r["entities"]
        conn = dbm.connect(cfg["db_path"])
        if args.feishu:
            fs = feishu.sync_events(conn, cfg, to=args.table)
            print(f"feishu sync -> {fs.get('table')}: created={fs.get('created')}")
            t6 = feishu.log_collect(
                conn, cfg, r["run_id"], r["stats"],
                r["started_at"], r["ended_at"], entities=r["entities"],
            )
            print(f"feishu T6 logged: {t6.get('created')}")
        if args.report:
            report_events = r["events"]
            if not report_events:
                rows = conn.execute(
                    "SELECT * FROM events ORDER BY created_at DESC LIMIT 10"
                ).fetchall()
                report_events = [dict(x) for x in rows]
            res = feishu.send_report(cfg, r["run_id"], r["stats"], report_events)
            print(f"report sent: message_id={res.get('message_id')}")
        conn.close()
    return 0


def cmd_stats(args) -> int:
    cfg = load_config(args.config)
    conn = dbm.connect(cfg["db_path"])
    print("runs:")
    for row in conn.execute("SELECT run_id, mode, started_at, status FROM runs ORDER BY started_at DESC LIMIT 5"):
        print(" ", dict(row))
    print("events by level/status:")
    for row in conn.execute("SELECT level, status, COUNT(*) n FROM events GROUP BY level, status ORDER BY level"):
        print(" ", dict(row))
    print("sources:")
    for row in conn.execute("SELECT source, last_status, last_count, last_run_at FROM source_state"):
        print(" ", dict(row))
    conn.close()
    return 0


def main() -> int:
    p = argparse.ArgumentParser(prog="risk-monitor")
    p.add_argument("--config", default=None, help="runtime config path")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run pipeline")
    r.add_argument("--mode", default="dry-run")
    r.add_argument("--sources", default="")
    r.add_argument("--show", type=int, default=10)
    r.add_argument("--limit-entities", type=int, default=0, help="只跑前 N 家主体，便于联调")
    r.add_argument("--feishu", action="store_true", help="同步事件到飞书台账并写 T6")
    r.add_argument("--table", default="t2", choices=["t2", "t3"],
                   help="事件同步目标表：t2 异常总表(默认) / t3 每日新增")
    r.add_argument("--report", action="store_true", help="发送运行摘要消息并写 T7")
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("stats", help="show local stats")
    s.set_defaults(func=cmd_stats)

    args = p.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
