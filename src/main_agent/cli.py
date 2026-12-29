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
from src.subagents.verifier import routing as verifier_routing, workflow as verifier_workflow


def cmd_run(args) -> int:
    sources = [s.strip() for s in args.sources.split(",") if s.strip()] if args.sources else None
    entity_names = [s.strip() for s in getattr(args, "entities", "").split(",") if s.strip()] or None
    r = orchestrator.run(
        mode=args.mode,
        sources=sources,
        cfg_path=args.config,
        limit_entities=args.limit_entities or None,
        entity_names=entity_names,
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
            print(f"feishu sync -> {fs.get('table')}: created={fs.get('created')} deduped={fs.get('deduped', 0)}")
            if not args.no_t1:
                ok_sources = [s for s, st in r["stats"].items() if st.get("status") in ("ok", "partial")]
                try:
                    t1 = t1_mod.sync_t1(
                        conn, cfg, mode=args.t1_mode, stock_policy=args.t1_stock_policy,
                        sources=ok_sources, dry_run=False,
                        baseline_cutoff=r["started_at"],
                        accumulate_codes=_parse_codes(getattr(args, "t1_accumulate_codes", None)),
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


def _parse_codes(s: str | None) -> set[str] | None:
    """解析 '01-10,17,18' 形式的白名单字符串为因子 code 集合；空串/None 返回 None（走默认白名单）。"""
    if not s or not s.strip():
        return None
    out: set[str] = set()
    for part in s.replace("，", ",").split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            a, b = a.strip().zfill(2), b.strip().zfill(2)
            for n in range(int(a), int(b) + 1):
                out.add(f"{n:02d}")
        else:
            out.add(part.zfill(2))
    return out


def cmd_sync_t1(args) -> int:
    cfg = load_config(args.config)
    conn = dbm.connect(cfg["db_path"])
    sources = [s.strip() for s in args.sources.split(",") if s.strip()] if args.sources else None
    res = t1_mod.sync_t1(
        conn, cfg, mode=args.t1_mode, stock_policy=args.t1_stock_policy,
        sources=sources, dry_run=args.dry_run, seed_existing=args.seed_existing,
        accumulate_codes=_parse_codes(getattr(args, "t1_accumulate_codes", None)),
    )
    print(f"T1 sync mode={res['mode']} dry_run={res['dry_run']} planned={res['planned']} updated={res['updated']}")
    for d in res["details"][:15]:
        print(f"  {d['entity_name']}: 异常因子数={d['异常因子数']} 异常总条数={d['异常总条数']} "
              f"最近重大事件={d['最近重大事件']} 变动因子={d['sample_changes']} 汇总变动={d.get('summary_changes')}")
    conn.close()
    return 0


def cmd_daily(args) -> int:
    """主 Agent 生产日流程：采集 → 登记子 Agent（研判+填表）→ 产出子 Agent（卡片）。"""
    sources = [s.strip() for s in args.sources.split(",") if s.strip()] if args.sources else None
    r = orchestrator.run_daily_flow(
        mode=args.mode, sources=sources, cfg_path=args.config,
        limit_entities=args.limit_entities or None,
        publish_card=not args.no_card, write_tables=not args.no_tables, dry_run=args.dry_run,
    )
    run = r["run"]
    reg = r["register"]
    print(f"daily run_id={run['run_id']} mode={run['mode']} entities={run['entities']} new={run['total_new']}")
    for name, st in run["stats"].items():
        print(f"  [{name}] status={st.get('status')} items={st.get('items')} matched={st.get('matched')} new={st.get('new_events')}")
    print(f"register: processed={reg.get('processed')} new={reg.get('new_events')} "
          f"t2={reg.get('t2')} t3={reg.get('t3')} t1={(reg.get('t1') or {}).get('updated') if isinstance(reg.get('t1'), dict) else None} "
          f"t6={(reg.get('t6') or {}).get('created') if isinstance(reg.get('t6'), dict) else None} errors={reg.get('errors')}")
    if r.get("card"):
        c = r["card"]
        print(f"card: message_id={c.get('message_id')} companies={c.get('companies')} no_new={c.get('no_new')} mode={c.get('mode')}")
    return 0


def cmd_card(args) -> int:
    """产出子 Agent：单独发送每日卡片。"""
    from src.subagents.output import agent as output_agent

    cfg = load_config(args.config)
    res = output_agent.send_daily_card(cfg, day=args.day or None, dry_run=args.dry_run)
    print(f"card: day={res.get('day')} companies={res.get('companies')} no_new={res.get('no_new')} "
          f"message_id={res.get('message_id')} dry_run={res.get('dry_run', False)}")
    return 0


def cmd_weekly(args) -> int:
    r = orchestrator.run_weekly(
        week=args.week, start=args.start, end=args.end,
        publish=args.publish, send=args.send, offline=args.offline,
        cfg_path=args.config,
    )
    print(
        f"weekly {r['period_key']} {r['start']}~{r['end']} entities={r['entities']} "
        f"records={r['window_records']} events={r['events']} companies={r['companies']}"
    )
    print(f"report: {r['report_path']}")
    print(f"charts: {r['chart_dashboard']} | {r['chart_panorama']}")
    if r.get("published"):
        print(f"feishu doc ({r.get('doc_action')}): {r.get('doc_url')}")
        if r.get("message_id"):
            print(f"message_id: {r['message_id']}")
        if r.get("send_error"):
            print(f"send_error: {r['send_error']}")
    return 0


def cmd_route(args) -> int:
    cfg = load_config(args.config)
    rows = verifier_routing.matrix_rows(cfg)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    print("因子\t层级\t主源\t交叉源\t触发式补采源")
    for r in rows:
        print(f"{r['name']}\t{r['tier']}\t{','.join(r['primary']) or '-'}\t"
              f"{','.join(r['cross']) or '-'}\t{','.join(r['trigger']) or '-'}")
    problems = verifier_routing.validate_routes(verifier_routing.merged_routes(cfg))
    if problems:
        print("路由问题:", "; ".join(problems))
        return 1
    return 0


def cmd_verify(args) -> int:
    cfg = load_config(args.config)
    conn = dbm.connect(cfg["db_path"])
    try:
        if args.apply:
            tid, source, role, result = args.apply
            status = verifier_workflow.apply_check(
                conn, tid, source, role, result, value=args.value or "", note=args.note or "",
            )
            print(f"{tid}: status={status}")
            return 0
        if args.resolve:
            tid, status = args.resolve
            t = verifier_workflow.resolve_task(conn, tid, status, resolution=args.note or "")
            print(f"{tid}: status={t['status']} resolution={t['resolution']}")
            return 0
        if args.supplement:
            plan = verifier_workflow.supplement_plan(conn, status=args.status or "pending")
            print(json.dumps(plan, ensure_ascii=False, indent=2))
            return 0
        st = verifier_workflow.stats(conn)
        print(f"verification tasks: by_status={st['by_status']} by_reason={st['by_reason']}")
        tasks = verifier_workflow.list_tasks(
            conn, status=args.status or None, entity_name=args.entity or None,
            reason=args.reason or None, limit=args.limit,
        )
        for t in tasks:
            print(f"  {t['task_id']} [{t['status']}/{t['reason']}] {t['entity_name']} | "
                  f"{t['factor_code']} {t['detail'].get('factor_name', '')} | "
                  f"primary={','.join(t['primary_sources'])} cross={','.join(t['cross_sources'])} "
                  f"trigger={','.join(t['trigger_sources'])}")
        return 0
    finally:
        conn.close()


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
    r.add_argument("--entities", default="", help="只跑指定主体（逗号分隔企业全称），供定向补采使用")
    r.add_argument("--feishu", action="store_true", help="同步事件到飞书台账并写 T6")
    r.add_argument("--table", default="t2", choices=["t2", "t3"],
                   help="事件同步目标表：t2 异常总表(默认) / t3 每日新增")
    r.add_argument("--report", action="store_true", help="发送运行摘要消息并写 T7")
    r.add_argument("--no-t1", action="store_true", help="--feishu 时不更新 T1 企业总表")
    r.add_argument("--t1-mode", choices=["accumulate", "local_count"], default=None,
                   help="T1 更新策略：accumulate 增量累加(默认) / local_count 覆盖本轮源覆盖的因子列")
    r.add_argument("--t1-stock-policy", choices=["max", "overwrite"], default=None,
                   help="T1 存量因子列策略：max 取较大值(默认) / overwrite 用平台当前总数覆盖")
    r.add_argument("--t1-accumulate-codes", default=None,
                   help="允许累加进 T1 的因子编号白名单（如 01-10,17），默认 01-10 防与天眼查基数重复")
    r.set_defaults(func=cmd_run)

    t = sub.add_parser("sync-t1", help="不采集，直接用本地事件与存量基线更新飞书 T1")
    t.add_argument("--dry-run", action="store_true", help="只读飞书 T1 预览将更新的内容，不实际写入")
    t.add_argument("--seed-existing", action="store_true",
                   help="把本地库当前积压的未同步事件也累加进 T1（默认只累加基线后新入库事件，防与历史天眼查值重复）")
    t.add_argument("--sources", default="", help="限定累计哪些来源的本地事件，如 aiqicha,rmfygg")
    t.add_argument("--t1-mode", choices=["accumulate", "local_count"], default=None)
    t.add_argument("--t1-stock-policy", choices=["max", "overwrite"], default=None)
    t.add_argument("--t1-accumulate-codes", default=None,
                   help="允许累加进 T1 的因子编号白名单（如 01-10,17），默认 01-10 防与天眼查基数重复")
    t.set_defaults(func=cmd_sync_t1)

    s = sub.add_parser("stats", help="show local stats")
    s.set_defaults(func=cmd_stats)

    w = sub.add_parser("weekly", help="生成关联企业重大事项变化周报（子 Agent）")
    w.add_argument("--week", default=None, help="ISO 周，如 2026-W52；不传则默认最近 7 天")
    w.add_argument("--start", default=None, help="统计开始日期 YYYY-MM-DD")
    w.add_argument("--end", default=None, help="统计结束日期 YYYY-MM-DD")
    w.add_argument("--publish", action="store_true", help="创建/更新飞书周报文档")
    w.add_argument("--send", action="store_true", help="发布后发送飞书链接消息（需同时 --publish）")
    w.add_argument("--offline", action="store_true", help="使用本地缓存的 T1/T2 数据，不拉飞书")
    w.set_defaults(func=cmd_weekly)

    vs = sub.add_parser("verify", help="查看/登记多源核验任务与触发式补采清单")
    vs.add_argument("--status", default=None, help="按任务状态过滤：pending/verified/conflict/human_review/dismissed")
    vs.add_argument("--entity", default=None, help="按主体名称过滤")
    vs.add_argument("--reason", default=None, help="按原因过滤：daily_change/cross_discrepancy/new_event")
    vs.add_argument("--limit", type=int, default=50)
    vs.add_argument("--supplement", action="store_true", help="输出按触发源聚合的待补采清单")
    vs.add_argument("--apply", nargs=4, metavar=("TASK_ID", "SOURCE", "ROLE", "RESULT"),
                    help="登记一次核验结果：result=confirmed/no_data/mismatch/error")
    vs.add_argument("--resolve", nargs=2, metavar=("TASK_ID", "STATUS"),
                    help="人工改任务状态：verified/conflict/human_review/dismissed/pending")
    vs.add_argument("--value", default="", help="--apply 的核验值")
    vs.add_argument("--note", default="", help="--apply/--resolve 的备注")
    vs.set_defaults(func=cmd_verify)

    rt = sub.add_parser("route", help="查看 35 因子的主源/交叉源/触发式补采矩阵")
    rt.add_argument("--json", action="store_true")
    rt.set_defaults(func=cmd_route)

    d = sub.add_parser("daily", help="主 Agent 生产日流程：采集→登记子 Agent→产出子 Agent（卡片）")
    d.add_argument("--mode", default="production")
    d.add_argument("--sources", default="", help="逗号分隔采集源；空=默认适配器")
    d.add_argument("--limit-entities", type=int, default=0)
    d.add_argument("--no-card", action="store_true", help="不发每日卡片")
    d.add_argument("--no-tables", action="store_true", help="只采集研判，不写飞书台账")
    d.add_argument("--dry-run", action="store_true", help="只采集与研判，不写表不发卡片")
    d.set_defaults(func=cmd_daily)

    cd = sub.add_parser("card", help="产出子 Agent：发送每日卡片")
    cd.add_argument("--day", default="")
    cd.add_argument("--dry-run", action="store_true")
    cd.set_defaults(func=cmd_card)

    args = p.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
