# -*- coding: utf-8 -*-
"""第一层：全量 35 因子存量快照采集（写入表一 factor_snapshot）。

定位：
- 每日一次，对全部主体抓「企业 × 35 因子」的当前存量数值，落当日快照；
- 该快照是 T1 覆盖更新的唯一数据源（T1 由 registrar 写，本模块只产数据）；
- 无自动源的因子写 status='no_source'，绝不写 0。

取值来源（按适配器划分）：
- aiqicha  ：01–09 工商字段/名单、10 经营状态、11/12/14/16/17/18/24/28/32 明细接口
  total（16 为抽查检查+双随机两个接口合计）、13 行政处罚 tabs 计数；
- 其余因子（15、19–23、25–27、29–31、33–35）当前主流水线无稳定适配器，
  统一标 no_source 占位，待 tyc_adapter / pccz 明细接入后在此处补 num 分支。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.common import db as dbm  # noqa: E402
from src.common.runtime import load_config  # noqa: E402
from src.common.timeutil import now_cst, now_iso  # noqa: E402
from src.subagents.collector import factor_policy as policy  # noqa: E402
from src.subagents.collector import factor_store as store  # noqa: E402
from src.subagents.verifier import routing as rt  # noqa: E402

# aqc_factor_base 的因子 → 快照取数（存量明细接口 total / tabs 计数）
# 11/24/28/32 存量类 + 17/18/12/14/16 明细 total + 13 行政处罚 tabs 计数（2026-12-30 接入）。
_AQC_STOCK_CODES = ("11", "24", "28", "32", "17", "18", "12", "13", "14", "16")

# aqc_biz_snapshot 的列 → 因子（01–09）
_BIZ_TEXT_MAP = {
    "01": "ent_name", "02": "reg_addr", "03": "scope", "04": "reg_capital",
    "05": "paidin_capital", "06": "legal_person", "09": "suspect_holder",
}


def _load_entities(cfg: dict) -> list[dict]:
    p = Path(cfg["watchlist_path"])
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


def _routes(cfg: dict) -> dict:
    return rt.merged_routes(cfg)


def _primary_of(code: str, routes: dict) -> str:
    r = routes.get(code) or {}
    prim = r.get("primary") or []
    return str(prim[0]) if prim else ""


def _self_detail_rows(conn, day: str, entity_name: str, code: str,
                      prev_value: str, curr_value: str,
                      kind: str) -> list[dict]:
    """标量/名单型因子在第一层就地生成表三明细。

    第一层本来就要读旧值与新值（否则无法判断变没变、也没法算 T1 的数字），
    因此「明细」在这里已经是现成的，直接落表三，不必再排进第二层队列空转一圈。
    """
    if not policy.is_self_detail(code):
        return []
    short = policy.factor_short(code)
    summary = store.self_change_summary(
        code, short, prev_value, curr_value, store.CHANGE_CHANGED, kind
    )
    if not summary:
        return []

    pid = store.fetch_pid(conn, entity_name)
    url = f"https://aiqicha.baidu.com/company_detail_{pid}" if pid else ""
    if not url:
        return []  # 无原链不入表三，交由第二层兜底（它可能有别的取链途径）

    queue = {
        "queue_id": store.queue_id_for(day, entity_name, code),
        "detected_date": day,
        "entity_name": entity_name,
        "factor_code": code,
        "prev_value": prev_value,
        "curr_value": curr_value,
        "change_type": store.CHANGE_CHANGED,
    }
    row = store.build_self_detail(queue, summary, url, policy.factor_level(code))
    return [row] if row else []


def _self_detail_rows_for_entity(conn, day: str, entity: dict,
                                 cur: dict[str, dict], prev: dict[tuple[str, str], dict],
                                 routes: dict) -> list[dict]:
    """为一个主体生成全部标量/名单型明细行。

    cur:  今日 {factor_code: record}
    prev: 昨日 {(entity_name, factor_code): record}，来自 factor_store.load_snapshot
    """
    name = entity.get("name") or ""
    out: list[dict] = []
    for code, rec in cur.items():
        if not policy.is_self_detail(code):
            continue
        kind = policy.detail_kind(code)
        curr_v = (rec.get("value_text") or "").strip()
        p = prev.get((name, code))
        prev_v = ((p.get("value_text") or "").strip() if p else "")
        if not curr_v and not prev_v:
            continue
        if p is not None and p.get("value_hash") == rec.get("value_hash"):
            continue  # 值未变 → 不产明细（名单型顺序差异也在此被排除）
        rows = _self_detail_rows(conn, day, name, code, prev_v, curr_v, kind)
        out.extend(rows)
    return out


def _read_upstream(conn, entity_name: str) -> tuple[dict, dict]:
    """安全读取上游 aiqicha 快照；表不存在时返回两个空 dict。

    生产环境可能是全新数据库（未跑过爱企查采集器），此时不能崩溃，
    应按「取不到值」降级，由调用方写入 failed / no_source 状态。
    """
    biz: dict = {}
    snap: dict = {}
    if store.table_exists(conn, "aqc_biz_snapshot"):
        try:
            row = conn.execute(
                "SELECT * FROM aqc_biz_snapshot WHERE entity_name=?", (entity_name,)
            ).fetchone()
            biz = dict(row) if row else {}
        except Exception:  # noqa: BLE001
            biz = {}
    if store.table_exists(conn, "aqc_snapshot"):
        try:
            row = conn.execute(
                "SELECT * FROM aqc_snapshot WHERE entity_name=?", (entity_name,)
            ).fetchone()
            snap = dict(row) if row else {}
        except Exception:  # noqa: BLE001
            snap = {}
    return biz, snap


def _snapshot_records_aiqicha(conn, entity: dict, day: str,
                              routes: dict) -> list[dict]:
    """从本地 aiqicha 快照/明细表取该主体的第一层数值。"""
    name = entity.get("name") or ""
    recs: list[dict] = []
    biz, snap = _read_upstream(conn, name)

    def _mk(code: str, value, kind: str) -> dict:
        return {
            "entity_name": name, "credit_code": entity.get("credit_code") or "",
            "factor_code": code, "value": value, "kind": kind,
            "status": store.STATUS_OK, "primary_source": _primary_of(code, routes),
            "confidence": 80,
            "source_url": (f"https://aiqicha.baidu.com/company_detail_{snap['pid']}"
                           if snap.get("pid") else ""),
        }

    def _empty(code: str, kind: str, field: str) -> dict:
        return {
            "entity_name": name, "credit_code": entity.get("credit_code") or "",
            "factor_code": code, "value": None, "kind": kind,
            "status": store.STATUS_EMPTY_SOURCE, "primary_source": _primary_of(code, routes),
            "confidence": 80,
            "source_url": (f"https://aiqicha.baidu.com/company_detail_{snap['pid']}"
                           if snap.get("pid") else ""),
            "meta": {"note": f"上游字段为空（{field}），非采集失败"},
        }

    # 01–09 文本/集合
    for code, field in _BIZ_TEXT_MAP.items():
        if not biz:
            continue
        v = biz.get(field) or ""
        if v:
            recs.append(_mk(code, v, "text"))
        else:
            recs.append(_empty(code, "text", field))
    if biz:
        try:
            directors = json.loads(biz.get("directors") or "[]")
        except Exception:
            directors = []
        if directors:
            recs.append(_mk("07", "|".join(sorted(directors)), "roster"))
        else:
            recs.append(_empty("07", "roster", "directors"))
        try:
            holders = json.loads(biz.get("shareholders") or "[]")
        except Exception:
            holders = []
        if holders:
            recs.append(_mk("08", "|".join(sorted(holders)), "roster"))
        else:
            recs.append(_empty("08", "roster", "shareholders"))

    # 10 经营状态
    if snap.get("open_status"):
        recs.append(_mk("10", snap["open_status"], "text"))

    # 11/24/28/32 存量 total + 17/18 明细 total（均落 aqc_factor_base）
    if store.table_exists(conn, "aqc_factor_base"):
        try:
            rows = conn.execute(
                "SELECT factor_code, stock_total FROM aqc_factor_base WHERE entity_name=?",
                (name,),
            ).fetchall()
        except Exception:  # noqa: BLE001
            rows = []
        for code, total in rows:
            c = str(code).zfill(2)
            if c in _AQC_STOCK_CODES:
                recs.append(_mk(c, int(total or 0), "num"))
    return recs


def _snapshot_records_shcpe(conn, entity: dict, day: str,
                           routes: dict) -> list[dict]:
    """因子 34：读本地票交所月频名单匹配结果（shcpe_issue / shcpe_entity_hit）。

    月频名单在独立任务（collect_shcpe.py / 月频槽位）整份下载并完成匹配后落库，
    每日快照只读结果：命中条数 0/1（按统一社会信用代码精确匹配）。
    期次尚未刷新或匹配未完成时返回空列表，由 collect_day 按「接了但本轮未取到」处理。
    """
    name = entity.get("name") or ""
    if not store.table_exists(conn, "shcpe_issue") or not store.table_exists(conn, "shcpe_entity_hit"):
        return []
    try:
        info = conn.execute(
            "SELECT * FROM shcpe_issue ORDER BY publish_date DESC, issue DESC LIMIT 1"
        ).fetchone()
    except Exception:  # noqa: BLE001
        return []
    if not info:
        return []
    info = dict(info)
    if not int(info.get("matched") or 0):
        return []  # 匹配未完成，不能把「没算过」当成 0
    issue = info.get("issue") or ""
    hits = int(conn.execute(
        "SELECT COUNT(*) FROM shcpe_entity_hit WHERE entity_name=? AND issue=?",
        (name, issue),
    ).fetchone()[0])
    total_rows = int(info.get("total_rows") or 0)
    note = (f"上海票据交易所《{info.get('title') or issue + ' 信用信息未披露名单'}》"
            f"（期次 {issue}，发布 {info.get('publish_date') or '待核'}，全量 {total_rows} 家）；"
            f"按统一社会信用代码匹配命中 {hits} 条；月频官方名单，口径为「信用信息未披露」")
    return [{
        "entity_name": name,
        "credit_code": entity.get("credit_code") or "",
        "factor_code": "34",
        "value": hits,
        "kind": "num",
        "status": store.STATUS_OK,
        "primary_source": "shcpe",
        "confidence": 95,
        "source_url": info.get("source_url") or "",
        "meta": {
            "note": note,
            "issue": issue,
            "article_id": info.get("article_id") or "",
            "publish_date": info.get("publish_date") or "",
            "total_rows": total_rows,
            "caliber": "未披露名单口径",
            "frequency": "monthly",
        },
    }]


# 天眼查商业页兜底：第一层 `coverage_raw.json` 已有 Lxx 计数的因子。
# 运行前由 collect_commercial.py --sites tyc（或补充采集脚本）刷新该文件。
_TYC_SUPPLEMENT_CODES = ("12", "13", "14", "15", "21", "23", "29", "30", "31")


def _load_coverage_raw(cfg: dict) -> dict:
    p = cfg.get("coverage_raw_path")
    if p:
        path = Path(p) if Path(p).is_absolute() else ROOT / p
    elif cfg.get("raw_dir"):
        path = Path(cfg["raw_dir"]).parent / "coverage_raw.json"
    else:
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _snapshot_records_tyc_supplement(entity: dict, raw: dict, routes: dict) -> list[dict]:
    """用天眼查/企查查/启信宝商业页计数补齐爱企查不覆盖的第一层因子。

    只取 coverage_raw 中已有数值；缺失不写 0，避免把「没解析到」误判成无风险。
    """
    name = entity.get("name") or ""
    rec = raw.get(name) or {}
    out: list[dict] = []
    if not isinstance(rec, dict):
        return out
    for code in _TYC_SUPPLEMENT_CODES:
        for src in ("tyc", "qcc", "qixin"):
            node = rec.get(src) or {}
            counts = node.get("counts") or {}
            v = counts.get(f"L{code}") if isinstance(counts, dict) else None
            if v is None:
                continue
            try:
                val = int(v)
            except (TypeError, ValueError):
                continue
            out.append({
                "entity_name": name,
                "credit_code": entity.get("credit_code") or "",
                "factor_code": code,
                "value": val,
                "kind": "num",
                "status": store.STATUS_OK,
                "primary_source": src,
                "confidence": 70 if src == "tyc" else 65,
                "source_url": node.get("url") or "",
                "meta": {"note": f"coverage_raw {src} 当前在册计数；商业页快照"},
            })
            break
    return out


def collect_day(cfg: dict, conn, day: str = "", dry_run: bool = False) -> dict:
    """采集当日全量快照并写表一；返回统计摘要。

    对每个主体：
    1. 按 factor_policy 列出该因子是否有源；
    2. 有源且取到值 → status=ok；
    3. 有源但本轮没取到 → status=failed（不参与次日 diff）；
    4. 无自动源 → status=no_source（value 为 NULL）。

    另外：标量 / 名单型因子（01–10、32）在第一层就地生成表三明细。
    第一层本来就要读旧值与新值，明细已现成，无需再排进第二层队列空转。
    """
    day = day or now_cst().strftime("%Y-%m-%d")
    store.ensure_schema(conn)
    created = store.ensure_upstream_tables(conn)
    routes = _routes(cfg)
    entities = [e for e in _load_entities(cfg) if (e.get("status") or "active") == "active"]

    # 是否首次（决定 baseline 标记）
    prev_day = store.prev_snapshot_date(conn, day)
    has_prev = bool(prev_day)
    prev_snap = store.load_snapshot(conn, prev_day) if prev_day else {}

    stats = {"day": day, "entities": len(entities), "ok": 0, "no_source": 0,
             "failed": 0, "empty_source": 0, "baseline": not has_prev, "written": 0,
             "self_details": 0, "prev_day": prev_day,
             "upstream_created": created, "pending_wiring": 0, "l2_only": 0}
    all_codes = sorted(policy.FACTORS)
    coverage_raw = _load_coverage_raw(cfg)

    for ent in entities:
        name = ent.get("name") or ""
        if not name:
            continue
        got = {r["factor_code"]: r for r in _snapshot_records_aiqicha(conn, ent, day, routes)}
        for r in _snapshot_records_shcpe(conn, ent, day, routes):
            got[r["factor_code"]] = r
        for r in _snapshot_records_tyc_supplement(ent, coverage_raw, routes):
            got.setdefault(r["factor_code"], r)
        records: list[dict] = []
        for code in all_codes:
            r = got.get(code)
            if r is None and not policy.has_source(code):
                # 这里包含三类，性质完全不同，必须分开计数：
                #   l2_only       —— 已接入但第一层无计数（天眼查那 6 个），
                #                    值由第二层取明细时回填，不是缺源也不是失败；
                #   pending_wiring—— 有可用通道但尚未接入，属待办；
                #   其余          —— 确实无任何自动源，只能人工。
                pending_wire = policy.is_pending_wiring(code)
                l2_only = code in policy.L2_ONLY_CODES
                if l2_only:
                    note = "第一层无计数接口，值由第二层明细回填"
                elif pending_wire:
                    note = "通道待接入，暂不采"
                else:
                    note = "当前无自动源，保留 T1 原值"
                records.append({
                    "entity_name": name, "credit_code": ent.get("credit_code") or "",
                    "factor_code": code, "value": None,
                    "kind": policy.value_mode(code),
                    "status": store.STATUS_NO_SOURCE,
                    "primary_source": _primary_of(code, routes),
                    "meta": {"note": note},
                })
                if l2_only:
                    stats["l2_only"] += 1
                elif pending_wire:
                    stats["pending_wiring"] += 1
                else:
                    stats["no_source"] += 1
                continue
            if r is None:
                # 区分「通道还挂着没接」与「接了但本轮真失败」：
                # 前者是待办，记 no_source 并单独计数；后者才记 failed，
                # 否则失败率会被未接入的因子长期占满，掩盖真实故障。
                pending_wire = policy.is_pending_wiring(code)
                records.append({
                    "entity_name": name, "credit_code": ent.get("credit_code") or "",
                    "factor_code": code, "value": None,
                    "kind": policy.value_mode(code),
                    "status": store.STATUS_NO_SOURCE if pending_wire else store.STATUS_FAILED,
                    "primary_source": _primary_of(code, routes),
                    "meta": {"note": ("通道待接入，暂不采" if pending_wire else "本轮未取到值")},
                })
                if pending_wire:
                    stats["pending_wiring"] += 1
                else:
                    stats["failed"] += 1
                continue
            if not has_prev and r.get("status") == store.STATUS_OK:
                r["status"] = store.STATUS_BASELINE
            records.append(r)
            if r.get("status") == store.STATUS_EMPTY_SOURCE:
                stats["empty_source"] += 1
            else:
                stats["ok"] += 1

        if dry_run:
            continue
        stats["written"] += store.put_snapshot_bulk(conn, day, records)

        # ---- 标量/名单型：就地生成表三明细 ----
        # 首轮是基线，没有「变动」可言，一律不产明细（否则历史值会被当成今日新增）。
        if not has_prev:
            continue
        cur_map = {r["factor_code"]: {
            "value_text": r.get("value_text") or "",
            "value_hash": "",
        } for r in records}
        # 用落库后的真实 hash 重算一次，避免手工构造遗漏
        for code in list(cur_map):
            row = conn.execute(
                "SELECT value_text, value_hash FROM factor_snapshot "
                "WHERE snapshot_date=? AND entity_name=? AND factor_code=?",
                (day, name, code),
            ).fetchone()
            if row:
                cur_map[code] = {
                    "value_text": (row[0] or ""),
                    "value_hash": (row[1] or ""),
                }
        rows = _self_detail_rows_for_entity(conn, day, ent, cur_map, prev_snap, routes)
        if rows:
            stats["self_details"] += _save_self_details(conn, day, name, rows)

    return stats


def _save_self_details(conn, day: str, entity_name: str, rows: list[dict]) -> int:
    """表三明细落库；行内已带 queue_id，按 (queue_id, source, source_item_id) 幂等覆盖。"""
    saved = 0
    for d in rows:
        qid = d.get("queue_id") or ""
        queue = {
            "queue_id": qid,
            "detected_date": d.get("occur_date") or day,
            "entity_name": entity_name,
            "credit_code": "",
            "factor_code": d.get("factor_code") or "",
        }
        try:
            saved += store.put_details(conn, queue, [d])
        except ValueError:
            continue  # 缺原链的条目已在生成阶段过滤，此处兜底不中断整批
    return saved


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="第一层：全量 35 因子存量快照 → 表一")
    ap.add_argument("--config", default=None)
    ap.add_argument("--day", default="")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    cfg = load_config(args.config)
    conn = dbm.connect(cfg["db_path"])
    try:
        st = collect_day(cfg, conn, day=args.day, dry_run=args.dry_run)
        print(json.dumps(st, ensure_ascii=False, indent=2))
        if not args.dry_run:
            print(json.dumps(store.summary(conn, st["day"]), ensure_ascii=False, indent=2))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
