# -*- coding: utf-8 -*-
"""登记数据子 Agent：对采集到的事件做研判（摘要/影响/动作）并写入台账。

职责边界：
- 输入：主 Agent 采集并归一化后的 events（或任意来源的事件 dict）；
- 研判：35 因子规则 + 可选 LLM 润色（analyst.analyze_event）；
- 填表：SQLite events、飞书 T2 异常总表、T3 每日新增异常表、T1 企业总表 35 因子列、T6 查询留痕。
不负责网络采集，也不负责卡片/周报发布（由产出子 Agent 负责）。
"""
from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

from src.common import db as dbm
from src.common.timeutil import now_cst, now_iso

from . import analyst, confidence


def _entity_map(conn, entities: list[dict] | None = None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if entities:
        for e in entities:
            if e.get("name"):
                out[e["name"]] = e
    try:
        for row in conn.execute("SELECT * FROM entities"):
            d = dict(row)
            out.setdefault(d["name"], d)
    except Exception:  # noqa: BLE001
        pass
    return out


def _row_to_event(r: dict) -> dict:
    ev = dict(r)
    try:
        ev["detail"] = json.loads(ev.get("detail_json") or "{}")
    except Exception:  # noqa: BLE001
        ev["detail"] = {}
    return ev


def enrich_event(ev: dict, ent: dict | None, cfg: dict | None) -> dict:
    """研判单个事件：补 detail.analysis（summary/impact/action）与合法严重度。"""
    ev = dict(ev)
    ev["detail"] = dict(ev.get("detail") or {})
    ana = analyst.analyze_event(ev, ent, cfg)
    if ev.get("level") not in analyst.VALID_LEVELS:
        ev["level"] = "P2"
    ev["detail"]["analysis"] = ana
    extra = ((ev.get("detail") or {}).get("extra") or {})
    code = ""
    try:
        from ..normalizer.factors import parse_factor
        pf = parse_factor(ev.get("subcategory") or "")
        code = pf.code if pf is not None else ""
    except Exception:  # noqa: BLE001
        code = ""
    ev["detail"]["summary_quality"] = analyst.summary_completeness(code, ana.get("summary") or "", extra)
    ev["confidence"] = confidence.score_event(ev)
    ev["detail"]["confidence_level"] = confidence.level_label(int(ev["confidence"]))
    return ev


def _persist(conn, ev: dict) -> bool:
    """插入或更新事件（保证研判结果写进 detail_json 供填表使用）。返回是否新插入。"""
    inserted = dbm.insert_event(conn, ev)
    if not inserted:
        try:
            conn.execute(
                """UPDATE events SET title=?, category=?, subcategory=?, level=?, confidence=?,
                     detail_json=?, updated_at=? WHERE norm_key=?""",
                (
                    ev.get("title") or "", ev.get("category") or "", ev.get("subcategory") or "",
                    ev.get("level") or "P2", int(ev.get("confidence", 100)),
                    json.dumps(ev.get("detail") or {}, ensure_ascii=False), now_iso(), ev["norm_key"],
                ),
            )
        except Exception:  # noqa: BLE001
            pass
    return inserted


def _fresh_for_daily(events: list[dict], day: str, max_age_days: int = 7) -> list[dict]:
    """只保留适合进入“每日新增”的事件：有事件日期的，保留最近 N 天及未来排期；无日期的保留（计数 diff 等）。"""
    try:
        cutoff = (date.fromisoformat(day) - timedelta(days=max(0, int(max_age_days)))).isoformat()
    except Exception:  # noqa: BLE001
        return events
    out = []
    for ev in events:
        d = str(ev.get("occur_date") or "")[:10]
        if not d or d >= cutoff:
            out.append(ev)
    return out


def _today_events(conn, day: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM events WHERE substr(found_at,1,10)=? ORDER BY created_at",
        (day,),
    ).fetchall()
    return [_row_to_event(dict(r)) for r in rows]


def load_count_diff_items(cfg: dict, day: str) -> list[dict]:
    """读取 daily_diff（--no-t3 模式）落盘的当日计数/快照 diff 条目；仅当日期匹配时合并，防跨天污染。"""
    from pathlib import Path
    raw_dir = cfg.get("raw_dir") or ""
    candidates = []
    if raw_dir:
        candidates.append(Path(raw_dir).parent / "today_count_diff.json")
    candidates.append(Path(__file__).resolve().parents[3] / "data" / "today_count_diff.json")
    for p in candidates:
        try:
            if p.exists():
                data = json.loads(p.read_text(encoding="utf-8"))
                if data.get("day") == day and isinstance(data.get("items"), list):
                    return data["items"]
        except Exception:  # noqa: BLE001
            continue
    return []


def register_events(
    conn,
    cfg: dict,
    events: list[dict],
    run_id: str = "",
    day: str = "",
    entities: list[dict] | None = None,
    sources_ok: list[str] | None = None,
    stats: dict | None = None,
    started: str = "",
    ended: str = "",
    write_t2: bool = True,
    write_t3: bool = True,
    write_t1: bool = True,
    log_t6: bool = True,
    dry_run: bool = False,
) -> dict:
    """研判 events 并登记到本地库与飞书台账。单步失败记录到 errors，不阻断其他步骤。"""
    from src.subagents.notifier import feishu
    from src.subagents.notifier import t1 as t1_mod

    day = day or now_cst().strftime("%Y-%m-%d")
    emap = _entity_map(conn, entities)
    errors: list[str] = []
    enriched: list[dict] = []
    new_n = 0
    for raw in events or []:
        ev = enrich_event(raw, emap.get(raw.get("entity_name") or ""), cfg)
        enriched.append(ev)
        if not dry_run:
            try:
                if _persist(conn, ev):
                    new_n += 1
            except Exception as e:  # noqa: BLE001
                errors.append(f"persist: {e}")
    if not dry_run:
        try:
            conn.commit()
        except Exception:  # noqa: BLE001
            pass

    result: dict[str, Any] = {
        "ok": True, "day": day, "processed": len(enriched), "new_events": new_n,
        "t2": None, "t3": None, "t1": None, "t6": None, "errors": errors,
    }
    if dry_run:
        return result

    if write_t2:
        try:
            # 只同步本轮传入事件，避免全局扫描把本库历史积压未同步事件冲刷进 T2
            result["t2"] = feishu.sync_events(
                conn, cfg, to="t2",
                only_norm_keys=[ev["norm_key"] for ev in enriched if ev.get("norm_key")],
                limit=max(len(enriched), 200),
            )
        except Exception as e:  # noqa: BLE001
            errors.append(f"t2: {e}")
    if write_t3:
        try:
            today = _today_events(conn, day)
            if not today and enriched:
                today = enriched
            # 每日新增只展示“最近 N 天/未来排期”的事件；历史上首次补采的旧文书仍保留在 T2，不混入当日新增
            today = _fresh_for_daily(today, day, int(cfg.get("t3_max_age_days", 7)))
            extra_items = load_count_diff_items(cfg, day)
            result["t3"] = feishu.replace_daily_t3(cfg, day, today, emap, extra_items=extra_items)
        except Exception as e:  # noqa: BLE001
            errors.append(f"t3: {e}")
    if write_t1:
        try:
            result["t1"] = t1_mod.sync_t1(
                conn, cfg, sources=sources_ok, dry_run=False,
                baseline_cutoff=started or None, respect_primary=True,
            )
        except Exception as e:  # noqa: BLE001
            errors.append(f"t1: {e}")
    if log_t6 and stats:
        try:
            result["t6"] = feishu.log_collect(
                conn, cfg, run_id or f"register-{day}", stats,
                started or now_iso(), ended or now_iso(), entities=len(emap),
            )
        except Exception as e:  # noqa: BLE001
            errors.append(f"t6: {e}")
    result["ok"] = not errors
    return result
