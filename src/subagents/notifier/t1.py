# -*- coding: utf-8 -*-
"""T1 企业总表 35 个因子列与汇总列同步。

设计原则（保护现网存量基数）：
- T1 现网 35 个数字列来自早期天眼查汇总行导入（如朗基地产异常总条数=149），不能被在线源局部计数直接清空。
- accumulate（默认，白名单安全累加）：
  * 非存量因子：默认只累加 DEFAULT_ACCUMULATE_CODES（01–10 工商基线后增量），避免把 rmfygg 公告事件加到天眼查 17/18/19 等基数上造成重复；
    可通过 accumulate_codes / --t1-accumulate-codes 显式指定允许累加的列；
    用 SQLite t1_applied(norm_key) 记录已计入事件，重跑绝不重复累加。
  * 存量因子（11 经营异常 / 24 股权冻结 / 28 股权出质 / 32 对外投资）：
    读取爱企查适配器写入的 aqc_factor_base.stock_total，按 stock_policy 更新：
      max（默认）= max(T1现有值, 平台当前总数)，只增不减防抹掉历史口径差；
      overwrite = 直接用平台当前总数覆盖该列。
  * 未被本轮成功运行源覆盖的因子列一律不动（避免拿 0 覆盖天眼查历史值）。
- local_count：显式指定时，将「本轮成功源所覆盖的」非存量因子列直接重算为本地事件去重条数（慎用）。

汇总列随 35 列结果重算：
- 异常因子数 = 35 列中 >0 的个数
- 异常总条数 = 35 列数值之和
- 当前最高风险 = max(现有 T1 风险等级, 本地事件最高等级)
- 最近重大事件 = 按条数取前 3 个非零因子，格式「短名N；短名N」（与现网一致）
- 近期重大事项变化 / 是否需行动：依据本轮新计入事件的严重度更新
"""
from __future__ import annotations

import json
from pathlib import Path

from src.common.timeutil import now_iso
from src.common import weights as weight_mod
from src.subagents.normalizer.factors import (
    DEFAULT_ACCUMULATE_CODES,
    FACTORS,
    STOCK_FACTOR_CODES,
    parse_factor,
)
from src.subagents.notifier import feishu

# 源 → 能覆盖的因子 code 集合（local_count 只覆盖这些列，防止没跑的源把列刷成 0）
SOURCE_COVERED_CODES: dict[str, set[str]] = {
    "pccz": {"26", "27"},
    "bankruptcy": {"26", "27"},
    "rmfygg": {"17", "18", "19", "20", "25", "26", "27"},
    "aiqicha": {"01", "02", "03", "04", "05", "06", "07", "08", "09", "10",
                "11", "17", "18", "24", "28", "32"},
    "auction": {"25"},
}

_LEVEL_RANK = {"P0": 4, "P1": 3, "P2": 2, "P3": 1, "无": 0, "": 0}
_RANK_LEVEL = {4: "P0", 3: "P1", 2: "P2", 1: "P3", 0: "无"}


def _one(v):
    if isinstance(v, list):
        return v[0] if v else None
    return v


def _num(v) -> int:
    if isinstance(v, (int, float)):
        return int(v)
    try:
        return int(float(v))
    except Exception:  # noqa: BLE001
        return 0


def _today_str() -> str:
    from src.common.timeutil import now_cst
    return now_cst().strftime("%Y-%m-%d")


def _norm_case_no(v) -> str:
    s = str(v or "").strip()
    s = "".join(s.split())
    return s.replace("（", "(").replace("）", ")")


def fetch_t1_records(cfg: dict) -> list[dict]:
    """分页读取 T1 现网全部记录，返回 [{'record_id', 'fields'}]。"""
    fs = cfg["feishu"]
    tid = (fs.get("tables") or {}).get("t1")
    if not tid:
        raise feishu.LarkError("未配置 feishu.tables.t1")
    out: list[dict] = []
    offset = 0
    while True:
        d = feishu._run([
            "base", "+record-list",
            "--base-token", fs["base_token"],
            "--table-id", tid,
            "--as", fs.get("identity", "user"),
            "--limit", "200",
            "--offset", str(offset),
            "--json",
        ])["data"]
        cols = d.get("fields") or []
        rows = d.get("data") or []
        rids = d.get("record_id_list") or []
        for i, row in enumerate(rows):
            rid = rids[i] if i < len(rids) else (row.get("_record_id") if isinstance(row, dict) else None)
            if rid:
                out.append({"record_id": rid, "fields": dict(zip(cols, row))})
        if not d.get("has_more") or not rows:
            break
        offset += len(rows)
    return out


def _batch_update_t1(cfg: dict, updates: dict[str, dict]) -> None:
    fs = cfg["feishu"]
    tid = (fs.get("tables") or {}).get("t1")
    work = Path(cfg["raw_dir"]).parent / "_lark_tmp"
    work.mkdir(parents=True, exist_ok=True)
    items = list(updates.items())
    for i in range(0, len(items), 50):
        chunk = dict(items[i:i + 50])
        tmp = work / f"t1_update_{now_iso().replace(':', '').replace(' ', '_')}_{i}.json"
        tmp.write_text(json.dumps({"update_records": chunk}, ensure_ascii=False), encoding="utf-8")
        try:
            feishu._run([
                "base", "+record-batch-update",
                "--base-token", fs["base_token"],
                "--table-id", tid,
                "--as", fs.get("identity", "user"),
                "--json", f"@{tmp.name}",
            ], cwd=str(work))
        finally:
            tmp.unlink(missing_ok=True)


def _stock_map(conn, entity_name: str) -> dict[str, int]:
    try:
        rows = conn.execute(
            "SELECT factor_code, stock_total FROM aqc_factor_base WHERE entity_name=?",
            (entity_name,),
        ).fetchall()
        return {r[0]: int(r[1] or 0) for r in rows}
    except Exception:  # noqa: BLE001
        return {}


SEED_SENTINEL = "__t1_baseline_seeded__"


def plan_t1_updates(
    conn,
    records: list[dict],
    mode: str = "accumulate",
    stock_policy: str = "max",
    sources: list[str] | None = None,
    local_entities: list[dict] | None = None,
    seed_existing: bool = False,
    baseline_cutoff: str | None = None,
    accumulate_codes: set[str] | None = None,
    respect_primary: bool = False,
    cfg: dict | None = None,
    primary_counts: dict[str, dict[str, int]] | None = None,
    factor_weights: dict[str, float] | None = None,
) -> tuple[dict[str, dict], dict[str, list[tuple]], list[dict], set[str]]:
    """纯计算生成 T1 更新计划。

    返回 (updates_by_rid, applied_events_by_rid, details, baseline_keys)。
    baseline_keys 为首次同步需标记为「基线前已存在」的历史事件 norm_key（不含本轮 cutoff 后新入库事件）。
    """
    # 本地实体（credit_code → 名称 映射用于改名后关联）
    if local_entities is None:
        local_entities = [dict(r) for r in conn.execute("SELECT name, credit_code FROM entities").fetchall()]
    cc_to_name = {(e.get("credit_code") or "").strip(): e["name"] for e in local_entities if e.get("credit_code")}

    # 本地事件（按来源过滤）
    sql = "SELECT norm_key, entity_name, credit_code, subcategory, level, source, case_no, created_at, occur_date FROM events"
    ev_rows = [dict(r) for r in conn.execute(sql).fetchall()]
    if sources is not None:
        src_set = set(sources)
        ev_rows = [r for r in ev_rows if r["source"] in src_set]

    applied_keys = {
        r[0] for r in conn.execute("SELECT norm_key FROM t1_applied").fetchall()
        if r[0] != SEED_SENTINEL
    }
    # 首次 T1 同步且未显式 seed_existing：把基线截止前已存在的本地历史事件视为“基线前已存在”，
    # 不重复加到 T1 天眼查基数上；baseline_cutoff 之后新入库的事件仍正常累加。
    already_seeded = conn.execute(
        "SELECT 1 FROM t1_applied WHERE norm_key=?", (SEED_SENTINEL,)
    ).fetchone() is not None
    baseline_keys: set[str] = set()
    if not seed_existing and not already_seeded:
        baseline_keys = {
            r["norm_key"] for r in ev_rows
            if baseline_cutoff is None or (r.get("created_at") or "") < baseline_cutoff
        }
        applied_keys |= baseline_keys

    # 本实体全部可识别事件（按 entity_name 或 credit_code 索引）
    events_by_name: dict[str, list[dict]] = {}
    for r in ev_rows:
        f = parse_factor(r["subcategory"])
        if f is None:
            continue
        r["_factor_code"] = f.code
        events_by_name.setdefault(r["entity_name"], []).append(r)
        if r.get("credit_code") and r["credit_code"] in cc_to_name:
            canon_name = cc_to_name[r["credit_code"]]
            if canon_name != r["entity_name"]:
                events_by_name.setdefault(canon_name, []).append(r)

    covered_codes: set[str] = set()
    if sources is not None:
        for s in sources:
            covered_codes |= SOURCE_COVERED_CODES.get(s, set())
    else:
        covered_codes = set(FACTORS.keys())

    include_stock = sources is None or "aiqicha" in sources

    # 主源口径保护（方案 B）：routing.primary 决定 T1 由谁写，交叉源只做 T2 核验/提示不混加 T1 数字列
    primary_of: dict[str, str] = {}
    if respect_primary:
        from src.subagents.verifier import routing as _rt
        for _c, _r in _rt.merged_routes(cfg).items():
            _p = _r.get("primary") or []
            primary_of[_c] = str(_p[0]) if _p else ""
        # 仅主源为商业源爱企查（提供存量 total）时才写 aiqicha stock_total，不再多源 max 混写
        if not any(primary_of.get(c) in ("aiqicha", "aiqicha_detail") for c in STOCK_FACTOR_CODES):
            include_stock = False
    primary_counts = primary_counts or {}
    ent_primary_counts: dict[str, int] = {}

    updates: dict[str, dict] = {}
    applied_by_rid: dict[str, list[tuple]] = {}
    details: list[dict] = []

    for rec in records:
        rid = rec["record_id"]
        fields = rec["fields"]
        t1_name = fields.get("企业名称") or ""
        t1_cc = (fields.get("统一社会信用代码") or "").strip()
        ent_name = cc_to_name.get(t1_cc) or t1_name

        cur_vals = {code: _num(fields.get(f.name)) for code, f in FACTORS.items()}
        new_vals = dict(cur_vals)
        ent_events = events_by_name.get(ent_name, []) or events_by_name.get(t1_name, [])

        # 本轮新计入的累加事件（非存量因子、在允许累加白名单内、属于本轮覆盖因子、且未在 t1_applied 中）
        # 不在白名单的非存量事件（如 rmfygg 17/18/19）不累加到天眼查基数上，也不标记为已累加。
        allowed_acc = set(DEFAULT_ACCUMULATE_CODES) if accumulate_codes is None else set(accumulate_codes)
        pending_acc = [
            r for r in ent_events
            if r["_factor_code"] not in STOCK_FACTOR_CODES
            and r["_factor_code"] in allowed_acc
            and r["norm_key"] not in applied_keys
            and (sources is None or r["_factor_code"] in covered_codes)
        ]
        if respect_primary:
            # 主源为 aiqicha 的因子只累加 aiqicha 事件；主源为 pccz 的事件流主源因子只累加 pccz 增量；
            # 主源为 tyc/rmfygg/manual 的因子不走事件累加（tyc 由 primary_counts 当前在册总数覆盖）。
            ent_primary_counts = primary_counts.get(ent_name) or primary_counts.get(t1_name) or {}

            def _is_primary_ev(r: dict) -> bool:
                code = r["_factor_code"]
                p0 = primary_of.get(code, "")
                src = r.get("source") or ""
                if p0 in ("aiqicha", "aiqicha_detail"):
                    return src == "aiqicha"
                if p0 == "pccz":
                    # 只累加本轮新入库的 pccz 事件（按 created_at 基线判断）；历史召回事件由 t1_applied 防倒灌
                    if src != "pccz":
                        return False
                    if baseline_cutoff and str(r.get("created_at") or "") < baseline_cutoff:
                        return False
                    return True
                return False

            # pccz 事件流主源因子的允许累加集合不受 DEFAULT_ACCUMULATE_CODES(01–10) 限制
            if primary_of:
                pccz_codes = {c for c, p0 in primary_of.items() if p0 == "pccz"}
                for r in ent_events:
                    if (r["_factor_code"] in pccz_codes and r["_factor_code"] not in STOCK_FACTOR_CODES
                            and r["norm_key"] not in applied_keys and _is_primary_ev(r)
                            and r not in pending_acc
                            and (sources is None or r["_factor_code"] in covered_codes)):
                        pending_acc.append(r)
            pending_acc = [r for r in pending_acc if _is_primary_ev(r)]

        if mode == "accumulate":
            # 同企业同因子同案号跨源去重（如 rmfygg 公告与爱企查开庭/立案明细指同一案件只计 1 次）；
            # 被去重的同案 norm_key 仍写入 applied_by_rid 标记为已处理，避免下轮被单独补加。
            seen_case_keys: set[tuple] = set()
            for r in pending_acc:
                code = r["_factor_code"]
                cn = _norm_case_no(r.get("case_no"))
                gkey = ("case", code, cn) if len(cn) >= 6 else ("nk", r["norm_key"])
                if gkey in seen_case_keys:
                    continue
                seen_case_keys.add(gkey)
                if code in covered_codes or sources is None:
                    new_vals[code] = new_vals[code] + 1
            smap_all = _stock_map(conn, ent_name) or _stock_map(conn, t1_name)
            for code in STOCK_FACTOR_CODES:
                if not include_stock or (sources is not None and code not in covered_codes):
                    continue
                if respect_primary and primary_of.get(code) not in ("aiqicha", "aiqicha_detail"):
                    continue
                if code in smap_all:
                    st = smap_all[code]
                    new_vals[code] = st if stock_policy == "overwrite" else max(cur_vals[code], st)
            if respect_primary and ent_primary_counts:
                # 主源当前在册计数直接覆盖对应主源列（主源唯一口径，不再 max 或多源混合）；未抓到的不动原值
                for code, cnt in ent_primary_counts.items():
                    if code in FACTORS and primary_of.get(code) in ("tyc", "tyc_basic", "qcc", "qixin") \
                            and cnt is not None and int(cnt) >= 0:
                        new_vals[code] = int(cnt)
        elif mode == "local_count":
            for code in covered_codes - STOCK_FACTOR_CODES:
                new_vals[code] = sum(1 for r in ent_events if r["_factor_code"] == code)
            if include_stock:
                smap = _stock_map(conn, ent_name) or _stock_map(conn, t1_name)
                for code in STOCK_FACTOR_CODES & covered_codes:
                    if code in smap and (stock_policy == "overwrite" or smap[code] > 0):
                        new_vals[code] = smap[code] if stock_policy == "overwrite" else max(cur_vals[code], smap[code])
        else:
            raise ValueError(f"未知 T1 更新模式: {mode}")

        upd: dict = {}
        changed_factors: dict[str, int] = {}
        for code, f in FACTORS.items():
            if new_vals[code] != cur_vals[code]:
                upd[f.name] = int(new_vals[code])
                changed_factors[code] = new_vals[code]

        # ---- 汇总列 ----
        abn_factor_n = sum(1 for v in new_vals.values() if v > 0)
        abn_total = sum(new_vals.values())
        if abn_factor_n != _num(fields.get("异常因子数")):
            upd["异常因子数"] = abn_factor_n
        if abn_total != _num(fields.get("异常总条数")):
            upd["异常总条数"] = abn_total

        score = weight_mod.weighted_score(new_vals, factor_weights)
        if score != _num(fields.get(weight_mod.SCORE_FIELD)) or weight_mod.SCORE_FIELD not in fields:
            upd[weight_mod.SCORE_FIELD] = score

        best_rank = _LEVEL_RANK.get(str(_one(fields.get("当前最高风险")) or ""), 0)
        # 风险等级只跟随实际计入 T1 的事件，避免未累加的公告事件把 T1 风险等级拉高
        for r in (pending_acc if mode == "accumulate" else ent_events):
            best_rank = max(best_rank, _LEVEL_RANK.get(r.get("level") or "", 0))
        best_level = _RANK_LEVEL.get(best_rank, "无")
        if best_level != (_one(fields.get("当前最高风险")) or ""):
            upd["当前最高风险"] = best_level

        top3 = sorted(
            [(c, v) for c, v in new_vals.items() if v > 0],
            key=lambda kv: (-kv[1], kv[0]),
        )[:3]
        recent_txt = "；".join(f"{FACTORS[c].short}{v}" for c, v in top3)
        if recent_txt and recent_txt != (fields.get("最近重大事件") or ""):
            upd["最近重大事件"] = recent_txt

        # 近期重大事项变化 / 是否需行动：参考本地未忽略的新事件严重度
        new_levels = [r.get("level") for r in pending_acc]
        if any(l in ("P0", "P1") for l in new_levels):
            if _one(fields.get("近期重大事项变化")) != "是":
                upd["近期重大事项变化"] = "是"
        elif fields.get("近期重大事项变化") is None:
            upd["近期重大事项变化"] = "否"

        cur_action = _one(fields.get("是否需行动"))
        if "P0" in new_levels and cur_action != "是":
            upd["是否需行动"] = "是"
        elif any(l in ("P1", "P2") for l in new_levels) and cur_action in (None, "", "否"):
            upd["是否需行动"] = "待核"

        if upd:
            updates[rid] = upd
            applied_by_rid[rid] = [
                (r["norm_key"], ent_name, r["_factor_code"], r.get("level") or "")
                for r in pending_acc
            ] if mode == "accumulate" else []
            details.append({
                "record_id": rid,
                "entity_name": t1_name,
                "changed_factor_count": len(changed_factors),
                "add_fields": len(upd),
                "异常因子数": abn_factor_n,
                "异常总条数": abn_total,
                "最近重大事件": recent_txt,
                "sample_changes": dict(list(changed_factors.items())[:6]),
                "summary_changes": {k: upd[k] for k in upd if not k[:2].isdigit()},
            })

    return updates, applied_by_rid, details, baseline_keys


def _write_seed_sentinel(conn, baseline_keys: set[str]) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO t1_applied(norm_key, entity_name, factor_code, level, applied_at) VALUES(?,?,?,?,?)",
        (SEED_SENTINEL, "", "", "", now_iso()),
    )
    # 只登记基线前已存在的历史事件，绝不可把 cutoff 后新入库事件一并标为已处理
    for nk in baseline_keys:
        conn.execute(
            "INSERT OR IGNORE INTO t1_applied(norm_key, entity_name, factor_code, level, applied_at) VALUES(?,?,?,?,?)",
            (nk, "", "", "", now_iso()),
        )
    conn.commit()


def sync_t1(
    conn,
    cfg: dict,
    mode: str | None = None,
    stock_policy: str | None = None,
    sources: list[str] | None = None,
    dry_run: bool = False,
    records: list[dict] | None = None,
    seed_existing: bool = False,
    baseline_cutoff: str | None = None,
    accumulate_codes: set[str] | None = None,
    respect_primary: bool = False,
    primary_counts: dict[str, dict[str, int]] | None = None,
    factor_weights: dict[str, float] | None = None,
) -> dict:
    """读取飞书 T1，计算并（非 dry_run 时）批量更新 35 因子列与汇总列。

    baseline_cutoff：首次同步时仅把该时间（如本轮采集 started_at）之前入库的本地事件视为基线历史，
    之后新入库的事件仍正常累加进 T1。单独调用 sync-t1 不传则视为全部为基线历史。
    """
    fs = cfg["feishu"]
    if not (fs.get("tables") or {}).get("t1"):
        raise feishu.LarkError("未配置 tables.t1")
    mode = mode or fs.get("t1_mode", "accumulate")
    stock_policy = stock_policy or fs.get("t1_stock_policy", "max")

    recs = records if records is not None else fetch_t1_records(cfg)
    updates, applied_by_rid, details, baseline_keys = plan_t1_updates(
        conn, recs, mode=mode, stock_policy=stock_policy, sources=sources,
        seed_existing=seed_existing, baseline_cutoff=baseline_cutoff,
        accumulate_codes=accumulate_codes, respect_primary=respect_primary, cfg=cfg,
        primary_counts=primary_counts,
        factor_weights=factor_weights or weight_mod.load_weights(cfg),
    )
    if dry_run or not updates:
        # 首次真实同步即使没有字段变化，也记录基线哨兵（下次起只累加新入库事件）
        if not dry_run and mode == "accumulate" and not seed_existing:
            _write_seed_sentinel(conn, baseline_keys)
        return {
            "ok": True, "table": "t1", "mode": mode, "dry_run": dry_run,
            "planned": len(updates), "updated": 0, "details": details,
        }

    items = list(updates.items())
    updated = 0
    for i in range(0, len(items), 50):
        chunk = dict(items[i:i + 50])
        _batch_update_t1(cfg, chunk)
        # 写飞书成功后立即落 t1_applied 防重复累加
        for rid in chunk:
            for norm_key, ent_name, code, level in applied_by_rid.get(rid, []):
                conn.execute(
                    "INSERT OR IGNORE INTO t1_applied(norm_key, entity_name, factor_code, level, applied_at) VALUES(?,?,?,?,?)",
                    (norm_key, ent_name, code, level, now_iso()),
                )
        conn.commit()
        updated += len(chunk)

    if mode == "accumulate" and not seed_existing:
        _write_seed_sentinel(conn, baseline_keys)

    return {
        "ok": True, "table": "t1", "mode": mode, "dry_run": False,
        "planned": len(updates), "updated": updated, "details": details,
    }
