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
from src.subagents.notifier import feishu, t1 as t1_mod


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
            if not args.no_t1:
                ok_sources = [s for s, st in r["stats"].items() if st.get("status") in ("ok", "partial")]
                try:
                    t1 = t1_mod.sync_t1(
                        conn, cfg, mode=args.t1_mode, stock_policy=args.t1_stock_policy,
                        sources=ok_sources, dry_run=False,
                        baseline_cutoff=r["started_at"],
                    )
                    print(f"feishu sync -> t1: updated={t1.get('updated')} planned={t1.get('planned')} mode={t1.get('mode')}")
                except feishu.LarkError as e:
                    print(f"feishu T1 sync failed: {e}")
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


def cmd_sync_t1(args) -> int:
    cfg = load_config(args.config)
    conn = dbm.connect(cfg["db_path"])
    sources = [s.strip() for s in args.sources.split(",") if s.strip()] if args.sources else None
    res = t1_mod.sync_t1(
        conn, cfg, mode=args.t1_mode, stock_policy=args.t1_stock_policy,
        sources=sources, dry_run=args.dry_run, seed_existing=args.seed_existing,
    )
    print(f"T1 sync mode={res['mode']} dry_run={res['dry_run']} planned={res['planned']} updated={res['updated']}")
    for d in res["details"][:15]:
        print(f"  {d['entity_name']}: 异常因子数={d['异常因子数']} 异常总条数={d['异常总条数']} "
              f"最近重大事件={d['最近重大事件']} 变动因子={d['sample_changes']} 汇总变动={d.get('summary_changes')}")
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
    r.add_argument("--no-t1", action="store_true", help="--feishu 时不更新 T1 企业总表")
    r.add_argument("--t1-mode", choices=["accumulate", "local_count"], default=None,
                   help="T1 更新策略：accumulate 增量累加(默认) / local_count 覆盖本轮源覆盖的因子列")
    r.add_argument("--t1-stock-policy", choices=["max", "overwrite"], default=None,
                   help="T1 存量因子列策略：max 取较大值(默认) / overwrite 用平台当前总数覆盖")
    r.set_defaults(func=cmd_run)

    t = sub.add_parser("sync-t1", help="不采集，直接用本地事件与存量基线更新飞书 T1")
    t.add_argument("--dry-run", action="store_true", help="只读飞书 T1 预览将更新的内容，不实际写入")
    t.add_argument("--seed-existing", action="store_true",
                   help="把本地库当前积压的未同步事件也累加进 T1（默认只累加基线后新入库事件，防与历史天眼查值重复）")
    t.add_argument("--sources", default="", help="限定累计哪些来源的本地事件，如 aiqicha,rmfygg")
    t.add_argument("--t1-mode", choices=["accumulate", "local_count"], default=None)
    t.add_argument("--t1-stock-policy", choices=["max", "overwrite"], default=None)
    t.set_defaults(func=cmd_sync_t1)

    s = sub.add_parser("stats", help="show local stats")
    s.set_defaults(func=cmd_stats)

    args = p.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
