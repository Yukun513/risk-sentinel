# -*- coding: utf-8 -*-
"""登记侧读取采集层只读视图（v_t3_daily / v_source_observations）并登记到 T3/T2。

- 采集层只写 SQLite 三表与视图，不写飞书；
- 本模块把视图映射为 event dict 交给 registrar，并由 registrar 写 T2/T3/T1；
- T3 按「因子增量行 + 事件明细行」两层登记，按企业→因子折叠。
"""
from __future__ import annotations

import json
from typing import Any

from src.common import db as dbm

from . import agent as registrar_agent
from ..normalizer.factors import FACTORS, parse_factor


def _has_table(conn, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name=?", (name,)
    ).fetchone()
    return row is not None


def fetch_factor_rows(conn, day: str) -> list[dict]:
    if not _has_table(conn, "v_t3_daily"):
        return []
    rows = conn.execute("SELECT * FROM v_t3_daily WHERE 采集日=?", (day,)).fetchall()
    return [dict(r) for r in rows]


def fetch_observations(conn, day: str) -> list[dict]:
    if not _has_table(conn, "v_source_observations"):
        return []
    rows = conn.execute(
        "SELECT * FROM v_source_observations WHERE collected_date=?", (day,)
    ).fetchall()
    return [dict(r) for r in rows]


def _clean(v: Any) -> str:
    return "" if v is None else str(v).strip()


def observation_to_event(obs: dict, cfg: dict | None = None) -> dict | None:
    code = str(obs.get("factor_code") or "").zfill(2)
    f = FACTORS.get(code)
    name = _clean(obs.get("entity_name"))
    if f is None or not name:
        return None
    src = _clean(obs.get("source")) or "unknown"
    sid = _clean(obs.get("source_id")) or _clean(obs.get("case_no")) or _clean(obs.get("url"))
    content = _clean(obs.get("content") or obs.get("title"))
    amount = obs.get("amount")
    extra = {
        "plaintiff": _clean(obs.get("plaintiff")),
        "defendant": _clean(obs.get("defendant")),
        "execution_target": _clean(obs.get("execution_target")),
        "asset": _clean(obs.get("asset")),
        "related_persons": _clean(obs.get("persons")),
        "is_latest": _clean(obs.get("is_latest")) or "待核",
        "caliber": _clean(obs.get("caliber")),
        "notice_type": _clean(obs.get("notice_type")),
        "data_status": _clean(obs.get("data_status")),
        "amount": amount,
    }
    ev = {
        "norm_key": f"{name}|{src}|{sid}",
        "entity_name": name,
        "credit_code": _clean(obs.get("credit_code")),
        "category": f.category,
        "subcategory": f.name,
        "title": content[:500],
        "occur_date": _clean(obs.get("publish_date"))[:10],
        "amount": amount,
        "case_no": _clean(obs.get("case_no")),
        "court": _clean(obs.get("court")),
        "source": src,
        "source_url": _clean(obs.get("url")),
        "level": f.level,
        "status": "待确认",
        "confidence": int(obs.get("confidence") or 75),
        "detail": {
            "factor_code": code,
            "extra": extra,
        },
    }
    return ev


def build_layered_t3_rows(factor_rows: list[dict], observations: list[dict],
                          cfg: dict | None, day: str) -> tuple[list[dict], list[dict]]:
    """返回 (T3 行, 事件列表)。T3 行包含因子增量行与事件明细行。"""
    from src.subagents.notifier import feishu

    pairs = []
    for o in observations:
        ev = observation_to_event(o, cfg)
        if ev:
            pairs.append((o, registrar_agent.enrich_event(ev, {}, cfg)))
    events = [ev for _, ev in pairs]
    obs_groups: dict[tuple[str, str], list[dict]] = {}
    for o, ev in pairs:
        key = (_clean(o.get("entity_name")), str(o.get("factor_code") or "").zfill(2))
        obs_groups.setdefault(key, []).append((o, ev, ev.get("detail", {}).get("analysis") or {}))

    rows: list[dict] = []
    seen_factor_keys: set[tuple[str, str]] = set()
    for fr in factor_rows:
        name = _clean(fr.get("企业名称"))
        code = str(fr.get("因子编号") or "").zfill(2)
        if not name or not code:
            continue
        seen_factor_keys.add((name, code))
        f = FACTORS.get(code)
        obs_list = obs_groups.get((name, code), [])
        factor_name = _clean(fr.get("事件二级")) or (f.name if f else code)
        delta = fr.get("今日新增数")
        if delta is None:
            delta = len(obs_list)
        try:
            delta = int(float(delta))
        except (TypeError, ValueError):
            pass
        status = _clean(fr.get("数据状态")) or ("有明细" if obs_list else "明细待补")
        if obs_list and status in ("明细待补", ""):
            status = "有明细"
        count_only = code == "13"
        if count_only:
            # 13 行政处罚：爱企查只有 tabs 计数，无明细可下钻；不能标成「明细待补/待核查」
            status = "仅计数"
        links = []
        ev_dates = []
        for o, ev, ana in obs_list:
            u = _clean(o.get("url"))
            if u:
                links.append(u)
            if ev.get("occur_date"):
                ev_dates.append(ev["occur_date"])
        summary = _clean(fr.get("事件摘要"))
        if not summary:
            summary = f"{factor_name} 新增 {delta} 条"
        if not obs_list:
            if count_only:
                summary = f"{factor_name} 新增 {delta} 条（仅平台计数，无明细）"
            else:
                summary = f"{factor_name} 新增 {delta} 条（明细待补，已进入触发式补采）"
        rows.append({
            "日期": f"{day} 00:00", "新增日期": f"{day} 00:00",
            "今日状态": ["有新增"],
            "记录类型": "因子增量",
            "数据状态": status,
            "企业名称": name,
            "统一社会信用代码": _clean(fr.get("统一社会信用代码")),
            "因子编号": code,
            "事件二级": factor_name,
            "今日新增数": delta if delta is not None else "",
            "事件摘要": summary[:900],
            "事件日期": (max(ev_dates) + " 00:00") if ev_dates else f"{day} 00:00",
            "严重度": (f.level if f else "P2"),
            "置信度": max((int(o.get("confidence") or 0) for o, _, _ in obs_list), default=""),
            "原文链接": "；".join(dict.fromkeys(links))[:1000],
            "备注": f"layered T3；来源 {_clean(fr.get('采集状态')) or 'queue'}",
        })
        for o, ev, ana in obs_list:
            ent = {"name": name, "credit_code": ev.get("credit_code") or ""}
            t3 = feishu.event_to_t3(ev, ent)
            q = ((ev.get("detail") or {}).get("summary_quality") or {})
            data_status = "有明细" if q.get("ok", True) else "摘要不完整"
            t3.update({
                "日期": f"{day} 00:00", "新增日期": f"{day} 00:00", "今日状态": ["有新增"],
                "记录类型": "事件明细", "数据状态": data_status,
                "因子编号": code, "事件二级": factor_name,
            })
            rows.append(t3)

    # 只有明细、没有因子增量行的因子（如 L2-only / 缺 queue 的明细）：补一条因子提示行
    for (name, code), items in sorted(obs_groups.items()):
        if (name, code) in seen_factor_keys:
            continue
        f = FACTORS.get(code)
        factor_name = f.name if f else code
        evs = [ev for _, ev, _ in items]
        ana = items[0][2] if items else {}
        links = [(_clean(o.get("url"))) for o, _, _ in items if _clean(o.get("url"))]
        rows.append({
            "日期": f"{day} 00:00", "新增日期": f"{day} 00:00", "今日状态": ["有新增"],
            "记录类型": "因子增量", "数据状态": "仅明细提示",
            "企业名称": name, "统一社会信用代码": _clean(evs[0].get("credit_code")) if evs else "",
            "因子编号": code, "事件二级": factor_name, "今日新增数": "",
            "事件摘要": f"{factor_name} 新增明细 {len(items)} 条（L2 仅明细，不写今日新增数）",
            "事件日期": f"{day} 00:00", "严重度": f.level if f else "P2",
            "置信度": max((int(o.get("confidence") or 0) for o, _, _ in items), default=""),
            "原文链接": "；".join(dict.fromkeys(links))[:1000],
            "备注": "layered T3；L2-only 明细提示",
        })
        for o, ev, ana in items:
            ent = {"name": name, "credit_code": ev.get("credit_code") or ""}
            t3 = feishu.event_to_t3(ev, ent)
            q = ((ev.get("detail") or {}).get("summary_quality") or {})
            data_status = "有明细" if q.get("ok", True) else "摘要不完整"
            t3.update({
                "日期": f"{day} 00:00", "新增日期": f"{day} 00:00", "今日状态": ["有新增"],
                "记录类型": "事件明细", "数据状态": data_status,
                "因子编号": code, "事件二级": factor_name,
            })
            rows.append(t3)
    return rows, events


def register_layered(conn, cfg: dict, day: str, write_t2: bool = True,
                     write_t3: bool = True, write_t1: bool = False,
                     dry_run: bool = False) -> dict:
    """从采集层视图登记：events -> T2/T1；T3 按因子增量+事件明细两层写入。"""
    from src.subagents.notifier import feishu

    f_rows = fetch_factor_rows(conn, day)
    observations = fetch_observations(conn, day)
    rows, events = build_layered_t3_rows(f_rows, observations, cfg, day)
    result = {"ok": True, "day": day, "factor_rows": len(f_rows),
              "observations": len(observations), "events": len(events),
              "t2": None, "t3": None, "errors": []}
    if dry_run:
        result["t3_rows"] = len(rows)
        return result
    if events or write_t2:
        try:
            result["t2"] = registrar_agent.register_events(
                conn, cfg, events, day=day, write_t2=write_t2, write_t3=False,
                write_t1=write_t1, log_t6=False, dry_run=dry_run,
            )
        except Exception as e:  # noqa: BLE001
            result["errors"].append(f"register_events: {e}")
    if write_t3:
        try:
            result["t3"] = feishu.replace_daily_t3_rows(cfg, day, rows)
        except Exception as e:  # noqa: BLE001
            result["errors"].append(f"t3: {e}")
    result["ok"] = not result["errors"]
    return result
