# -*- coding: utf-8 -*-
"""爱企查多因子生产采集入口（供定时槽位与触发式定向补采调用，直接复用 aiqicha_adapter）。

能力口径 = 第三版 16 因子 + selfIntelData 风险动态补充（共覆盖 22 个因子编号）：
- 01–09 工商字段/名单快照 diff + 10 经营状态 openStatus diff（T1 默认白名单累加）；
- 11 经营异常、24 股权冻结、28 股权出质明细新增 + 存量计数（T1 按 stock_policy=max 更新）；
- 17 立案（filinginfoAjax）、18 开庭（opennoticeAjax）免费明细增量：写 T2 明细与 T6，
  默认不累加 T1 的 17/18 计数（T1 已有天眼查基数，防重复；明细总数写 aqc_factor_base 备查）；
- 32 对外投资存量总数（T1 按 stock_policy=max 更新）；
- selfIntelData 风险变更动态补充：20 被执行、21 失信、22 限高、23 终本、26 破产申请、27 破产受理重整。
  首扫只建基线不倒灌历史，后续新增写 T2 明细（默认不累加 T1，避免与天眼查/pccz 基数重复）。

登录态：沿用原适配器 make_session（优先 config 里的 aiqicha_cookie / 环境变量 AIQICHA_COOKIE，
未配置则自动从本机 chrome-profiles/aiqicha 导出已登录 Cookie），Cookie 过期时可用
scripts/refresh_aiqicha_cookie.py 扫码刷新。

替代旧定时链的 collect_commercial.py --sites aiqicha + collect_aiqicha_details.py
（旧脚本只把 total 写本地 coverage_raw.json，明细丢弃、不写飞书，补采结果恒为 no_data）。

本脚本额外把本轮爱企查 11/24/28 存量与经营状态回写 coverage_raw.json 对应字段（保留其他源字段），
使 daily_diff.py（T3 兜底）与 verify_daily.py（aiqicha_detail 观测/交叉核验）拿到真实新数据。

用法：
    python -X utf8 scripts/collect_aiqicha_factors.py --feishu                 # 全量 31 家写台账
    python -X utf8 scripts/collect_aiqicha_factors.py --entities 甲公司,乙公司 --feishu
    python -X utf8 scripts/collect_aiqicha_factors.py                          # 只本地落库预览，不写飞书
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
from src.subagents.notifier import feishu, t1 as t1_mod  # noqa: E402

STOCK_EP = {"11": "abnormalAjax", "24": "stockFreezeAjax", "28": "equityPledgeAjax"}


def write_back_coverage_raw(raw_path: Path, conn, entity_names: list[str]) -> int:
    """把 aqc_factor_base / aqc_snapshot 的最新值合并回 coverage_raw.json，返回更新主体数。"""
    raw: dict = {}
    if raw_path.exists():
        try:
            raw = json.loads(raw_path.read_text(encoding="utf-8"))
        except Exception:
            raw = {}
    updated = 0
    for name in entity_names:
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
        det = rec.setdefault("aiqicha_details", {})
        for code, ep in STOCK_EP.items():
            row = conn.execute(
                "SELECT stock_total FROM aqc_factor_base WHERE entity_name=? AND factor_code=?",
                (name, code),
            ).fetchone()
            if row is not None:
                det[ep] = {"total": int(row[0] or 0), "list_len": -1, "source": "aqc_adapter_16"}
        updated += 1
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    return updated


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--entities", default="", help="只采这些企业（逗号分隔全称），空=全部")
    ap.add_argument("--limit-entities", type=int, default=0, help="只采前 N 家（联调用）")
    ap.add_argument("--feishu", action="store_true", help="写飞书 T2 明细 + T1 因子列 + T6 留痕；默认只落本地库")
    ap.add_argument("--no-t1", action="store_true", help="--feishu 时不更新 T1")
    ap.add_argument("--t1-stock-policy", choices=["max", "overwrite"], default=None)
    ap.add_argument("--t1-accumulate-codes", default=None,
                    help="覆盖 T1 累加白名单，默认 01-10（支持 '01-10,17' 写法）")
    ap.add_argument("--result-file", default=None, help="将本轮 JSON 摘要写入指定路径（供补采器读取）")
    args = ap.parse_args()

    cfg = load_config(args.config)
    st = settings(args.config)
    entity_names = [s.strip() for s in args.entities.split(",") if s.strip()] or None

    r = orchestrator.run(
        mode="feishu" if args.feishu else "dry-run",
        sources=["aiqicha"],
        cfg_path=args.config,
        limit_entities=args.limit_entities or None,
        entity_names=entity_names,
    )
    src_stat = r["stats"].get("aiqicha") or {}
    print(f"[aiqicha-factors] run_id={r['run_id']} entities={r['entities']} status={src_stat.get('status')} "
          f"items={src_stat.get('items')} new={r['total_new']}")

    summary = {
        "run_id": r["run_id"],
        "status": src_stat.get("status"),
        "error": src_stat.get("error"),
        "entities": r["entities"],
        "items": src_stat.get("items") or 0,
        "new_events": r["total_new"],
        "t2_created": 0,
        "t1_updated": 0,
        "feishu": bool(args.feishu),
    }

    cfg = load_config(args.config)
    conn = dbm.connect(cfg["db_path"])
    try:
        # 本地已建基线/存量，回写 coverage_raw.json（飞书失败也不丢本地兼容数据）
        names = entity_names
        if not names:
            names = [row[0] for row in conn.execute("SELECT name FROM entities").fetchall()]
        write_back_coverage_raw(st["raw_path"], conn, names)

        if args.feishu:
            if src_stat.get("status") not in ("ok", "partial"):
                print(f"[aiqicha-factors] 采集 status={src_stat.get('status')}，本轮不写飞书，防失败污染台账")
            else:
                # 只同步本轮新入库的事件（orchestrator 返回的 events 即本轮新插入项），绝不全局冲刷历史未同步积压
                run_norm_keys = {ev["norm_key"] for ev in (r.get("events") or []) if ev.get("norm_key")}
                fs = feishu.sync_events(conn, cfg, to="t2", only_norm_keys=run_norm_keys)
                summary["t2_created"] = fs.get("created") or 0
                print(f"feishu sync -> t2: created={fs.get('created')} deduped={fs.get('deduped', 0)}")
                if not args.no_t1:
                    ok_sources = ["aiqicha"]
                    # 默认累加白名单严格保持 01–10（工商/状态快照增量），与主链 t1.py 默认规则一致；
                    # 11/24/28/32 走存量 max；17/18 及 selfIntelData 的 20/21/22/23/26/27 只写 T2 明细与交叉核验，
                    # 不累加 T1（T1 这些列已有天眼查/官方源基数），避免跨源重复计数。可用 --t1-accumulate-codes 显式覆盖。
                    acc_codes = {f"{i:02d}" for i in range(1, 11)}
                    if args.t1_accumulate_codes:
                        from src.main_agent.cli import _parse_codes
                        acc_codes = _parse_codes(args.t1_accumulate_codes)
                    t1 = t1_mod.sync_t1(
                        conn, cfg, mode="accumulate",
                        stock_policy=args.t1_stock_policy or cfg.get("feishu", {}).get("t1_stock_policy", "max"),
                        sources=ok_sources, dry_run=False,
                        baseline_cutoff=r["started_at"],
                        accumulate_codes=acc_codes,
                    )
                    summary["t1_updated"] = t1.get("updated") or 0
                    print(f"feishu sync -> t1: updated={t1.get('updated')} planned={t1.get('planned')}")
                t6 = feishu.log_collect(
                    conn, cfg, r["run_id"], r["stats"],
                    r["started_at"], r["ended_at"], entities=r["entities"],
                )
                print(f"feishu T6 logged: {t6.get('created')}")
        conn.commit()
    finally:
        conn.close()

    if args.result_file:
        Path(args.result_file).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("RESULT_JSON=" + json.dumps(summary, ensure_ascii=False))
    return 0 if src_stat.get("status") in ("ok", "partial") else 2


if __name__ == "__main__":
    raise SystemExit(main())
