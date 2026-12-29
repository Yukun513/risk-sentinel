# -*- coding: utf-8 -*-
"""24 个自动源因子的 T1 统一对齐脚本（在采集槽位之后运行，幂等、不重复累加）。

T1 更新分工（24 个有自动源的列全覆盖）：
1. 01–10 工商/状态变更：由 aiqicha 槽位 collect_aiqicha_factors.py 做快照 diff 累加，本脚本不动，防重复。
2. 11/24/28/32 存量（4 列）+ 17/18 立案开庭（2 列）：
   爱企查 aqc_factor_base 存量 total 与商业源 counts 取候选值，按 max 对齐 T1（只升不降、重跑幂等）。
3. 19/20/21/22/23/25/27（7 列）：
   取商业源（tyc → qixin → qcc）本轮采集 counts 做 max 对齐 T1；本轮没采到（None）则不碰该列。
4. 26 破产申请（1 列）：
   pccz 官方公告按唯一公告 id 生成稳定 norm_key 落本地 events（预写 feishu_sync 标记，避免与
   collect_official_details.py 直写 T2 的记录重复写 T2），仅对本轮新出现的 pccz 26 事件累加进 T1。
   已在本地存在的历史事件预先登记进 t1_applied，绝不倒灌历史基数。

默认 dry-run（只打印计划，不写飞书不改本地库）；加 --feishu 实际写飞书 T1 并持久化本地标记。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

from common_cfg import settings  # noqa: E402
from src.common import db as dbm  # noqa: E402
from src.common.timeutil import now_iso  # noqa: E402
from src.main_agent.orchestrator import load_entities  # noqa: E402
from src.subagents.collector.base import RawItem  # noqa: E402
from src.subagents.normalizer.events import build_event  # noqa: E402
from src.subagents.notifier import t1 as t1_mod  # noqa: E402

COMMERCIAL_MAX_CODES = ("19", "20", "21", "22", "23", "25", "27")
AQC_AND_COMMERCIAL_STOCK_CODES = ("11", "17", "18", "24", "28", "32")


def commercial_count(rec: dict, code: str) -> int | None:
    """按 tyc → qixin → qcc 优先级取商业源页面计数（对应键为 Lxx）；未采到返回 None。"""
    lid = f"L{code}"
    for src in ("tyc", "qixin", "qcc"):
        node = rec.get(src) or {}
        counts = node.get("counts")
        if isinstance(counts, dict) and counts.get(lid) is not None:
            try:
                return int(counts[lid])
            except (TypeError, ValueError):
                continue
    return None


def build_extra_stock(conn, raw: dict, entity_names: list[str]) -> dict[str, dict[str, int]]:
    """汇总各实体可用于 T1 max 对齐的当前存量下界（不含 01–10 增量列与 26）。"""
    out: dict[str, dict[str, int]] = {}
    for name in entity_names:
        aqc_rows = {
            r[0]: int(r[1] or 0)
            for r in conn.execute(
                "SELECT factor_code, stock_total FROM aqc_factor_base WHERE entity_name=?",
                (name,),
            ).fetchall()
        }
        rec = raw.get(name) or {}
        col_vals: dict[str, list[int]] = {}
        for code in AQC_AND_COMMERCIAL_STOCK_CODES:
            if code in aqc_rows:
                col_vals.setdefault(code, []).append(aqc_rows[code])
            cv = commercial_count(rec, code)
            if cv is not None:
                col_vals.setdefault(code, []).append(cv)
        for code in COMMERCIAL_MAX_CODES:
            cv = commercial_count(rec, code)
            if cv is not None:
                col_vals.setdefault(code, []).append(cv)
        if col_vals:
            out[name] = {code: max(vals) for code, vals in col_vals.items() if vals}
    return out


def _is_pccz_apply(row: dict) -> bool:
    s = f"{row.get('type') or ''} {row.get('title') or ''}"
    return ("申请" in s) or ("审查" in s) or ("破申" in s)


def fetch_pccz_apply_events(name: str, fetcher=None) -> list:
    """抓取某主体 pccz 破产申请类公告，转为标准 26 因子事件对象（幂等 source_id=公告 id）。"""
    if fetcher is None:
        from collect_official_details import pccz_search as fetcher  # noqa: PLC0415
    out = []
    for row in fetcher(name) or []:
        if not row.get("id") or not _is_pccz_apply(row):
            continue
        sid = f"pccz_{row['id']}"
        item = RawItem(
            source="pccz",
            source_id=sid,
            title=f"{row.get('title') or '破产申请公告'}｜{name}",
            occur_date=(row.get("date") or "")[:10],
            url=row.get("url") or "",
            raw_text=row.get("title") or "",
            extra={"factor_code": "26", "announcement_type": row.get("type") or ""},
        )
        out.append(item)
    return out


def align_pccz26(conn, cfg: dict, entities: list[dict], write_db: bool, fetcher=None) -> dict:
    """把 pccz 26 新公告写入本地 events 并只累加本轮新增部分到 T1 26 列。"""
    t2_table = (cfg.get("feishu", {}).get("tables") or {}).get("t2", "")
    # 本轮开始前本地已有的全部 pccz 事件，一律视为历史基线不累加
    pre_pccz_keys: set[str] = {
        r[0] for r in conn.execute("SELECT norm_key FROM events WHERE source='pccz'").fetchall()
    }
    items_by_ent: dict[str, list] = {}
    errs = 0
    for ent in entities:
        name = ent["name"]
        try:
            raws = fetch_pccz_apply_events(name, fetcher=fetcher)
        except Exception as e:  # noqa: BLE001
            errs += 1
            print(f"[sync_t1_auto] pccz {name} 查询异常: {str(e)[:120]}")
            continue
        evs = []
        for item in raws:
            ev = build_event(item, ent)
            if not ev or not str(ev.get("subcategory") or "").startswith("26"):
                continue
            # 以公告唯一 id 生成 norm_key，按公告维度去重防重复累加
            ev["case_no"] = ""
            evs.append(ev)
        items_by_ent[name] = evs

    if not write_db:
        new_count = sum(
            1 for evs in items_by_ent.values() for ev in evs
            if ev["norm_key"] not in pre_pccz_keys
        )
        return {"pccz_new_events": new_count, "pccz_t1_updated": 0, "pccz_errors": errs}

    now = now_iso()
    for ent in entities:
        dbm.upsert_entity(conn, ent)
    for nk in pre_pccz_keys:
        conn.execute(
            "INSERT OR IGNORE INTO t1_applied(norm_key, entity_name, factor_code, level, applied_at) VALUES(?,?,?,?,?)",
            (nk, "", "26", "", now),
        )
    inserted_new = 0
    for evs in items_by_ent.values():
        for ev in evs:
            is_new = dbm.insert_event(conn, ev)
            # 无论新旧都标记 T2 已由 collect_official_details.py 直写，防 sync_events 二次写 T2
            conn.execute(
                "INSERT OR IGNORE INTO feishu_sync(norm_key, record_id, table_name, synced_at) VALUES(?,?,?,?)",
                (ev["norm_key"], "external_official_t2", t2_table, now),
            )
            if is_new and ev["norm_key"] not in pre_pccz_keys:
                inserted_new += 1
    conn.commit()

    # 历史事件已在上文按 norm_key 显式写入 t1_applied，这里 seed_existing=True 防止自动基线逻辑把本轮新事件一并标记
    t1_pccz = t1_mod.sync_t1(
        conn, cfg, mode="accumulate", sources=["pccz"],
        accumulate_codes={"26"}, seed_existing=True, dry_run=False,
    )
    return {
        "pccz_new_events": inserted_new,
        "pccz_t1_updated": t1_pccz.get("updated") or 0,
        "pccz_t1_planned": t1_pccz.get("planned") or 0,
        "pccz_errors": errs,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--entities", default="", help="只处理这些企业（逗号分隔全称），空=名单全部")
    ap.add_argument("--feishu", action="store_true", help="实际写飞书 T1 并落库标记；默认仅 dry-run")
    ap.add_argument("--skip-pccz", action="store_true", help="跳过 pccz 查询，只做存量类列对齐")
    args = ap.parse_args()

    st = settings(args.config)
    cfg = st["cfg"]
    entities = load_entities(cfg["watchlist_path"])
    if args.entities:
        wanted = {x.strip() for x in args.entities.replace("，", ",").split(",") if x.strip()}
        entities = [e for e in entities if e.get("name") in wanted]
    names = [e["name"] for e in entities]

    raw = {}
    if Path(st["raw_path"]).exists():
        raw = json.loads(Path(st["raw_path"]).read_text(encoding="utf-8"))

    conn = dbm.connect(st["db_path"])
    summary: dict = {"feishu": bool(args.feishu), "entities": len(entities)}
    try:
        extra_stock = build_extra_stock(conn, raw, names)
        summary["extra_stock_entities"] = len(extra_stock)

        if args.skip_pccz:
            summary.update({"pccz_new_events": 0, "pccz_t1_updated": 0})
        else:
            summary.update(align_pccz26(conn, cfg, entities, write_db=bool(args.feishu)))

        # 存量 max 对齐：sources 传占位值使本地事件不参与累加，accumulate_codes 置空双保险；
        # 仅 extra_stock 里列出的因子列按 max 写入，其余列（含 01–10）完全不动。
        t1_stock = t1_mod.sync_t1(
            conn, cfg, mode="accumulate", stock_policy="max",
            sources=["__extra_stock_only__"], accumulate_codes=set(),
            extra_stock=extra_stock, dry_run=not args.feishu,
        )
        summary["stock_t1_planned"] = t1_stock.get("planned") or 0
        summary["stock_t1_updated"] = t1_stock.get("updated") or 0
        summary["sample_plans"] = (t1_stock.get("details") or [])[:5]
        conn.commit()
    finally:
        conn.close()

    summary["total_t1_updated"] = summary.get("pccz_t1_updated", 0) + summary.get("stock_t1_updated", 0)
    print("RESULT_JSON=" + json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
