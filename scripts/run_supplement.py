# -*- coding: utf-8 -*-
"""触发式定向补采执行器：读取 pending 核验任务，只补采任务涉及的公司/因子。

- 自动源：tyc_detail / tyc_basic / aiqicha_detail / rmfygg / pccz，调用对应采集脚本并传
  --entities（必要时 --factors），不重跑全量；
- 人工源：manual_zxgk / manual_credit / manual_gsxt / manual_wenshu / manual_zhongdeng / manual_other，
  输出 data/manual/verification_todo.json 供人工核验回灌；
- 已执行过的任务当天不重复补采（除非 --force）；补采记录以 verification_checks(role=trigger,
  result=no_data) 留痕，任务保持 pending 直到确认/裁决。

用法：
    python scripts/run_supplement.py --dry-run
    python scripts/run_supplement.py --sources tyc_detail,rmfygg,pccz
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common_cfg import settings  # noqa: E402
from src.common import db as dbm  # noqa: E402
from src.subagents.verifier import workflow  # noqa: E402

AUTO_SCRIPTS = {
    "tyc_detail": "collect_tyc_details_all.py",
    "tyc_basic": "collect_tyc_basic.py",
    "aiqicha_detail": "collect_aiqicha_factors.py",
    "rmfygg": "collect_official_details.py",
    "pccz": "collect_official_details.py",
}
MANUAL_SOURCES = {
    "manual_zxgk", "manual_credit", "manual_gsxt",
    "manual_wenshu", "manual_zhongdeng", "manual_other",
}


def _attempted(conn, task_id: str, source: str, day: str) -> bool:
    row = conn.execute(
        """SELECT 1 FROM verification_checks
           WHERE task_id=? AND source=? AND role='trigger' AND substr(checked_at,1,10)=?
           LIMIT 1""",
        (task_id, source, day),
    ).fetchone()
    return row is not None


def _cells(plan: dict) -> dict[str, dict]:
    """从 workflow.supplement_plan 结构转为 {source: {entities, factors_set, tasks}}。"""
    out: dict[str, dict] = {}
    for source, bucket in plan.items():
        out[source] = {
            "entities": list(bucket.get("entities") or []),
            "factors": {k: set(v) for k, v in (bucket.get("factors") or {}).items()},
            "tasks": list(bucket.get("tasks") or []),
        }
    return out


def _cmd_for(source: str, entities: list[str], factors: list[str], delay: float) -> list[str]:
    py = sys.executable
    script = str(ROOT / "scripts" / AUTO_SCRIPTS[source])
    base = [py, "-X", "utf8", script]
    ent_csv = ",".join(entities)
    fac_csv = ",".join(c for c in factors if c)
    if source == "tyc_detail":
        return base + ["--entities", ent_csv] + (["--factors", fac_csv] if fac_csv else [])
    if source == "tyc_basic":
        return base + ["--refresh", "--entities", ent_csv]
    if source == "aiqicha_detail":
        # 走爱企查适配器多因子采集器：定向按公司补采，真实写入 T2 明细 / T1 / T6 并记录观测
        # 注：爱企查适配器每家固定跑轻量接口组（子请求间隔 3s），不按单因子裁剪接口，一次性刷新该主体全部爱企查因子
        return base + ["--entities", ent_csv, "--feishu",
                       "--result-file", str(ROOT / "data" / "last_supplement_aiqicha.json")]
    if source in ("rmfygg", "pccz"):
        cmd = base + ["--source", source, "--entities", ent_csv]
        if delay:
            cmd += ["--delay", str(delay)]
        return cmd
    raise KeyError(source)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--day", default="")
    ap.add_argument("--sources", default="", help="只处理这些触发源（逗号分隔）；空=全部")
    ap.add_argument("--dry-run", action="store_true", help="只打印补采计划与命令，不实际执行")
    ap.add_argument("--force", action="store_true", help="忽略当天已尝试记录，重新补采")
    ap.add_argument("--delay", type=float, default=0.0, help="官方源每家公司额外间隔秒数")
    ap.add_argument("--max-entities", type=int, default=12, help="单次单源最多补采公司数（防突发流量）")
    args = ap.parse_args()

    s = settings(args.config)
    conn = dbm.connect(s["db_path"])
    day = args.day or workflow._today()
    wanted = {x.strip() for x in (args.sources or "").replace("，", ",").split(",") if x.strip()}
    try:
        plan = workflow.supplement_plan(conn, status="pending")
        pending = workflow.list_tasks(conn, status="pending", limit=1000)
        # 去掉当天已尝试过的任务/源（保留 pending 状态，仅表示“已补采待确认”）
        by_source: dict[str, dict] = {}
        for t in pending:
            for src in t.get("trigger_sources") or []:
                if wanted and src not in wanted:
                    continue
                if not args.force and _attempted(conn, t["task_id"], src, day):
                    continue
                b = by_source.setdefault(src, {"entities": [], "factors": {}, "tasks": []})
                ent = t["entity_name"]
                if ent not in b["entities"]:
                    b["entities"].append(ent)
                b["factors"].setdefault(ent, set()).add(t["factor_code"])
                if t["task_id"] not in b["tasks"]:
                    b["tasks"].append(t["task_id"])

        manual_todo = {}
        executed = 0
        for src in sorted(by_source):
            b = by_source[src]
            ents = b["entities"][: args.max_entities]
            dropped = b["entities"][args.max_entities:]
            factors: list[str] = []
            for ent, codes in b["factors"].items():
                for c in sorted(codes):
                    if c not in factors:
                        factors.append(c)
            task_ids = [t for t in b["tasks"]]  # 记录本次覆盖的所有任务
            if src in MANUAL_SOURCES:
                manual_todo[src] = {
                    "entities": ents,
                    "factors": {e: sorted(b["factors"].get(e) or []) for e in ents},
                    "tasks": task_ids,
                }
                print(f"[manual] {src}: entities={ents} factors={factors}")
                continue
            if src not in AUTO_SCRIPTS:
                print(f"[skip] 未知触发源 {src}: entities={ents} factors={factors}")
                continue
            if not ents:
                continue
            cmd = _cmd_for(src, ents, factors, args.delay)
            print(f"[supplement] {src}: entities={len(ents)} factors={factors}")
            print("  cmd:", " ".join(cmd))
            if dropped:
                print(f"  (超过 --max-entities={args.max_entities}，其余 {len(dropped)} 家留待下一轮: {dropped})")
            if args.dry_run:
                continue
            r = subprocess.run(cmd, cwd=str(ROOT))
            if r.returncode == 0:
                executed += 1
                for tid in task_ids:
                    # 只标记本次实际覆盖到的实体对应任务；记录尝试，不改变 pending/conflict 状态
                    t = workflow.get_task(conn, tid)
                    if t and t["entity_name"] in ents and src in (t.get("trigger_sources") or []) \
                            and (t.get("status") == "pending"):
                        note = f"定向补采已执行 {day}，待新事件/交叉源确认"
                        val = ""
                        if src == "aiqicha_detail":
                            rf = ROOT / "data" / "last_supplement_aiqicha.json"
                            if rf.exists():
                                try:
                                    sm = json.loads(rf.read_text(encoding="utf-8"))
                                    val = str(sm.get("new_events") or 0)
                                    note = (f"爱企查适配器补采完成：新入库事件 {sm.get('new_events')} 条、"
                                            f"写 T2 新增 {sm.get('t2_created')} 条、T1 更新 {sm.get('t1_updated')} 家；"
                                            "动态提示无案号，交叉核验确认后闭环")
                                except Exception:
                                    pass
                        workflow.apply_check(
                            conn, tid, src, "trigger", "no_data",
                            value=val, note=note,
                        )
            else:
                print(f"  [error] {src} 补采脚本退出码 {r.returncode}，不标记已尝试")
        if manual_todo:
            out = ROOT / "data" / "manual" / "verification_todo.json"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(json.dumps({"day": day, "sources": manual_todo}, ensure_ascii=False, indent=2),
                           encoding="utf-8")
            print(f"[manual] 待人工核验清单已写: {out}")
        print(f"supplement done: day={day} executed_sources={executed} dry_run={args.dry_run}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
