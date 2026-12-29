# -*- coding: utf-8 -*-
"""爱企查多因子纯采集入口（只负责采集，不写任何飞书表）。

职责边界（与写表子 Agent 分工）：
- 本脚本只做「读源 + 本地落库 + 导出采集交接包」，绝不调用 feishu / T1 / T2 / T6 写入接口；
- 明细事件经 aiqicha_adapter → normalizer/orchestrator 落本地 SQLite `events` 表（按 norm_key 去重）；
- 存量计数观测落本地 `aqc_factor_base`，并合并回本地 `data/coverage_raw.json`
  （兼容 daily_diff.py / verify_daily.py 读取的键位，同时附完整 `factor_totals`）；
- 交接给写表子 Agent 的产物：
    1) 本地 SQLite `events` 表中 norm_key ∈ 交接包 `new_norm_keys` 的新事件；
    2) 交接包 `factor_totals`（各主体各因子爱企查存量 total 观测值，由写表方决定覆盖/max/累加策略）；
    3) `data/collect_handoff/aiqicha_<run_id>.json`（或用 --result-file 指定路径）。

能力口径（共覆盖 22 个因子编号）：
- 01–10 工商字段/名单/经营状态快照 diff；
- 11 经营异常、24 股权冻结、28 股权出质明细新增 + 存量 total；
- 17 立案（filinginfoAjax）、18 开庭（opennoticeAjax）免费明细 + 存量 total；
- 32 对外投资存量总数；
- selfIntelData 风险动态：20 被执行、21 失信、22 限高、23 终本、26 破产申请、27 破产受理重整
  （首扫建基线不倒灌历史，后续新增产 RawItem，extra 带 factor_code 与 caliber_note）。

登录态：make_session 优先级——CDP 9222 已登录 Chrome → 本地 chrome-profiles/aiqicha 新鲜 Cookie →
config 的 aiqicha_cookie / 环境变量 AIQICHA_COOKIE 静态兜底；搜索失败时用 CDP 浏览器搜索兜底。

定位说明：
- 日常定时 aiqicha 槽位走主 Agent 生产流程 `cli daily --sources aiqicha`（run_daily_flow → registrar 写表 → output 发卡）；
- 本脚本保留给「定向补采 / 离线交接包导出」等纯采集场景；如需立即写表，用 `--register` 显式委托 registrar 子 Agent（T1 默认不写）。

用法：
    python -X utf8 scripts/collect_aiqicha_factors.py                          # 全量纯采集（不写飞书，导出交接包）
    python -X utf8 scripts/collect_aiqicha_factors.py --entities 甲公司,乙公司 --result-file data/last.json
    python -X utf8 scripts/collect_aiqicha_factors.py --register              # 采后委托 registrar 写 T2/T3/T6（--register-t1 才写 T1）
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
from src.common.runtime import load_config  # noqa: E402
from src.main_agent import orchestrator  # noqa: E402

STOCK_EP = {
    "11": "abnormalAjax", "24": "stockFreezeAjax", "28": "equityPledgeAjax",
    "17": "filinginfoAjax", "18": "opennoticeAjax",
}


def load_factor_totals(conn, entity_names: list[str]) -> dict[str, dict[str, int]]:
    """从本地 aqc_factor_base 读取最新存量计数观测 {企业名: {因子编号: total}}。"""
    out: dict[str, dict[str, int]] = {n: {} for n in entity_names}
    for name in entity_names:
        for code, total in conn.execute(
            "SELECT factor_code, stock_total FROM aqc_factor_base WHERE entity_name=?",
            (name,),
        ).fetchall():
            out[name][str(code)] = int(total or 0)
    return out


def write_back_coverage_raw(raw_path: Path, conn, totals_by_ent: dict[str, dict[str, int]]) -> int:
    """合并写回本地 coverage_raw.json（保留其他源字段，供本地 diff/核验脚本读取）。"""
    raw: dict = {}
    if raw_path.exists():
        try:
            raw = json.loads(raw_path.read_text(encoding="utf-8"))
        except Exception:
            raw = {}
    updated = 0
    for name, ft in totals_by_ent.items():
        rec = raw.setdefault(name, {})
        aq = rec.setdefault("aiqicha", {})
        snap = conn.execute(
            "SELECT open_status, pid, self_risk, union_risk FROM aqc_snapshot WHERE entity_name=?",
            (name,),
        ).fetchone()
        if snap:
            if snap[0]:
                aq["status"] = snap[0]
            if snap[1] and not aq.get("pid"):
                aq["pid"] = snap[1]
            aq["self_risk"] = snap[2]
            aq["union_risk"] = snap[3]
        aq["factor_totals"] = dict(ft)
        det = rec.setdefault("aiqicha_details", {})
        for code, ep in STOCK_EP.items():
            if code in ft:
                det[ep] = {"total": int(ft[code]), "list_len": -1, "source": "aqc_adapter"}
        updated += 1
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    return updated


def collect_and_export(
    cfg_path: str | None = None,
    entity_names: list[str] | None = None,
    limit_entities: int | None = None,
    handoff_dir: Path | None = None,
    result_file: Path | None = None,
    register: bool = False,
    register_write_t1: bool = False,
) -> dict:
    cfg = load_config(cfg_path)
    st = settings(cfg_path)
    r = orchestrator.run(
        mode="collect",
        sources=["aiqicha"],
        cfg_path=cfg_path,
        limit_entities=limit_entities,
        entity_names=entity_names,
    )
    src_stat = r["stats"].get("aiqicha") or {}

    conn = dbm.connect(cfg["db_path"])
    try:
        names = entity_names or [row[0] for row in conn.execute("SELECT name FROM entities").fetchall()]
        totals_by_ent = load_factor_totals(conn, names)
        write_back_coverage_raw(st["raw_path"], conn, totals_by_ent)
    finally:
        conn.close()

    new_norm_keys = [ev["norm_key"] for ev in (r.get("events") or []) if ev.get("norm_key")]
    summary = {
        "source": "aiqicha",
        "run_id": r["run_id"],
        "started_at": r["started_at"],
        "ended_at": r["ended_at"],
        "status": src_stat.get("status"),
        "error": src_stat.get("error"),
        "entities": r["entities"],
        "items": src_stat.get("items") or 0,
        "new_events": r["total_new"],
        "new_norm_keys": new_norm_keys,
        "events": r.get("events") or [],
        "factor_totals": totals_by_ent,
        "feishu_written": False,
        "registrar_result": None,
        "note": "默认纯采集产出；写表统一交给紫怡登记子 Agent（registrar_agent.register_events）",
    }

    if register:
        # 写表动作完全委托给紫怡的登记子 Agent（本模块不直接调用任何飞书写入接口）
        from src.subagents.registrar import agent as registrar_agent
        conn = dbm.connect(cfg["db_path"])
        try:
            day = (r.get("started_at") or "")[:10]
            reg = registrar_agent.register_events(
                conn, cfg, summary["events"],
                run_id=r["run_id"], day=day,
                entities=orchestrator.load_entities(cfg["watchlist_path"]),
                sources_ok=["aiqicha"] if src_stat.get("status") in ("ok", "partial") else [],
                stats=r.get("stats") or {},
                started=r.get("started_at", ""), ended=r.get("ended_at", ""),
                write_t2=True, write_t3=True,
                write_t1=register_write_t1, log_t6=True,
                dry_run=False,
            )
        finally:
            conn.close()
        summary["registrar_result"] = reg
        summary["feishu_written"] = True

    hdir = handoff_dir or (ROOT / "data" / "collect_handoff")
    hdir.mkdir(parents=True, exist_ok=True)
    hfile = hdir / f"aiqicha_{r['run_id']}.json"
    hfile.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if result_file:
        result_file.parent.mkdir(parents=True, exist_ok=True)
        result_file.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[aiqicha-collect] run_id={r['run_id']} entities={r['entities']} status={src_stat.get('status')} "
          f"items={src_stat.get('items')} new_events={r['total_new']} handoff={hfile}")
    print("RESULT_JSON=" + json.dumps(summary, ensure_ascii=False))
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description="爱企查纯采集入口（不写飞书表）")
    ap.add_argument("--config", default=None)
    ap.add_argument("--entities", default="", help="只采这些企业（逗号分隔全称），空=全部")
    ap.add_argument("--limit-entities", type=int, default=0, help="只采前 N 家（联调用）")
    ap.add_argument("--result-file", default=None, help="把交接摘要额外写到指定 JSON 路径")
    ap.add_argument("--register", action="store_true", help="采完后交由登记子 Agent（registrar）写表；默认不写表")
    ap.add_argument("--register-t1", action="store_true", help="配合 --register 允许登记子 Agent 更新 T1（由其 sync_t1 默认策略控制）")
    args = ap.parse_args()
    entity_names = [s.strip() for s in args.entities.split(",") if s.strip()] or None
    res = collect_and_export(
        cfg_path=args.config,
        entity_names=entity_names,
        limit_entities=args.limit_entities or None,
        result_file=Path(args.result_file) if args.result_file else None,
        register=args.register,
        register_write_t1=args.register_t1,
    )
    return 0 if res["status"] in ("ok", "partial") else 2


if __name__ == "__main__":
    raise SystemExit(main())
