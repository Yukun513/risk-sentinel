# -*- coding: utf-8 -*-
"""主 Agent：串行调度子 Agent，负责 run_id、闸门、统计与留痕。

适配器分两类，签名不同，由 ADAPTERS 的 kind 明确区分：
  - db   ：只读本地爬虫库，collect(db_path, since_days) → CollectResult
  - live ：在线采集，collect(cfg, entities, pace, conn, today) → CollectResult

两类都只产出 RawItem，不判级、不写 T3——判级在 normalizer，落库在本层。
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime
from pathlib import Path

from src.common import db as dbm
from src.common.pace import PaceState, touch_source_state
from src.common.runtime import load_config
from src.common.timeutil import now_cst, now_iso
from src.subagents.collector import (
    aiqicha_adapter,
    auction_adapter,
    bankruptcy_adapter,
    pccz_adapter,
    rmfygg_adapter,
)
from src.subagents.normalizer.events import build_events
from src.subagents.rules.engine import apply_rules
from src.subagents.verifier import workflow as verifier_workflow


class _LiveAdapter:
    """在线适配器统一入口：把 (cfg, entities, pace, conn, today) 收敛为一个调用。"""

    def __init__(self, fn):
        self.fn = fn

    def collect(self, cfg, entities, pace, conn, today):
        return self.fn(cfg, entities, pace, conn=conn, today=today)


ADAPTERS: dict[str, dict] = {
    "pccz": {"kind": "live", "fn": pccz_adapter.collect},
    "rmfygg": {"kind": "live", "fn": rmfygg_adapter.collect},
    "aiqicha": {"kind": "live", "fn": aiqicha_adapter.collect},
    "bankruptcy": {"kind": "db", "fn": bankruptcy_adapter.collect},
    "auction": {"kind": "db", "fn": auction_adapter.collect},
}

# 默认跑哪些源：在线三源为主，两个本地库适配器默认不启用（源库缺失）
DEFAULT_SOURCES = ["pccz", "rmfygg", "aiqicha"]


def load_entities(path: str) -> list[dict]:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"主体清单不存在: {p}")
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("主体清单必须是 JSON 数组")
    return data


def _evidence_path(cfg: dict, norm_key: str) -> str:
    d = Path(cfg["evidence_dir"])
    d.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha1(norm_key.encode("utf-8")).hexdigest()[:16]
    return str(d / f"{h}.json")


def _write_evidence(cfg: dict, event: dict, item_title: str) -> str:
    p = _evidence_path(cfg, event["norm_key"])
    Path(p).write_text(
        json.dumps(
            {
                "norm_key": event["norm_key"],
                "title": item_title,
                "source": event["source"],
                "source_url": event.get("source_url"),
                "occur_date": event.get("occur_date"),
                "case_no": event.get("case_no"),
                "court": event.get("court"),
                "captured_at": now_iso(),
                "detail": event.get("detail"),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return p


def _pace_from_cfg(cfg: dict, conn=None, today: str = "") -> PaceState:
    p = cfg.get("pace") or {}
    return PaceState(
        interval_sec=float(p.get("query_interval_sec", 20)),
        max_consecutive_invalid=int(p.get("stop_after_consecutive_invalid", 2)),
        daily_limit=int(p.get("daily_limit", 60)),
        conn=conn,
        day=today,
        interval_overrides={k: float(v) for k, v in (p.get("interval_overrides_sec") or {}).items()},
        limit_overrides={k: int(v) for k, v in (p.get("daily_limit_overrides") or {}).items()},
    )


def run(
    mode: str = "dry-run",
    sources: list[str] | None = None,
    cfg_path: str | None = None,
    limit_entities: int | None = None,
    entity_names: list[str] | None = None,
) -> dict:
    cfg = load_config(cfg_path)
    entities = load_entities(cfg["watchlist_path"])
    if entity_names:
        wanted = {n.strip() for n in entity_names if n and n.strip()}
        entities = [e for e in entities if e.get("name") in wanted]
    if limit_entities:
        entities = entities[:limit_entities]
    conn = dbm.connect(cfg["db_path"])
    for ent in entities:
        dbm.upsert_entity(conn, ent)
    conn.commit()

    run_id = f"run-{now_cst().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    started = now_iso()
    conn.execute(
        "INSERT INTO runs(run_id, mode, started_at, status, stats_json) VALUES(?,?,?,?,?)",
        (run_id, mode, started, "running", "{}"),
    )
    conn.commit()

    picked = sources or DEFAULT_SOURCES
    stats: dict[str, dict] = {}
    all_events: list[dict] = []
    new_events: list[dict] = []
    today = started[:10]

    for name in picked:
        spec = ADAPTERS.get(name)
        if not spec:
            stats[name] = {"status": "skipped", "reason": "unknown adapter"}
            continue
        pace = _pace_from_cfg(cfg, conn=conn, today=today)
        try:
            if spec["kind"] == "live":
                res = spec["fn"](cfg, entities, pace, conn=conn, today=today)
            else:
                db_key = f"{name}_db"
                db_path = (cfg.get("sources") or {}).get(db_key)
                if not db_path:
                    stats[name] = {"status": "skipped", "reason": f"未配置 sources.{db_key}"}
                    continue
                res = spec["fn"](db_path, since_days=int(cfg.get("since_days", 400)))
        except Exception as e:  # noqa: BLE001  单源异常不拖垮整轮
            stats[name] = {"status": "failed", "error": str(e), "items": 0,
                           "matched": 0, "new_events": 0, "duplicates": 0}
            touch_source_state(conn, name, "failed", str(e), 0)
            continue

        events = build_events(res.items, entities, cfg)
        new_n = 0
        for ev in events:
            ent = next((e for e in entities if e["name"] == ev["entity_name"]), {})
            ev = apply_rules(ev, ent, cfg)
            ev["evidence_path"] = _write_evidence(cfg, ev, ev["title"])
            if dbm.insert_event(conn, ev):
                new_n += 1
                all_events.append(ev)
                new_events.append(ev)
        stats[name] = {
            "status": res.status,
            "error": res.error,
            "items": len(res.items),
            "matched": len(events),
            "new_events": new_n,
            "duplicates": len(events) - new_n,
            "pace": pace.notes(name),
        }
        # 多源核验：记录本轮观测，变动/冲突/新事件自动进入核验队列；核验失败不阻断采集
        try:
            verifier_workflow.record_events(conn, events, run_id=run_id, day=today, cfg=cfg)
            stats[name]["verification"] = "ok"
        except Exception as e:  # noqa: BLE001
            stats[name]["verification"] = f"error: {e}"
        touch_source_state(conn, name, res.status, res.error, len(res.items))
        conn.commit()

    try:
        ids = verifier_workflow.record_new_events(conn, new_events, run_id=run_id, day=today, cfg=cfg)
        verif_meta = {"new_event_tasks": len(ids)}
    except Exception as e:  # noqa: BLE001
        verif_meta = {"error": str(e)}
    conn.commit()

    ended = now_iso()
    total_new = sum(s.get("new_events", 0) for s in stats.values())
    conn.execute(
        "UPDATE runs SET ended_at=?, status=?, stats_json=? WHERE run_id=?",
        (ended, "ok", json.dumps(stats, ensure_ascii=False), run_id),
    )
    conn.commit()
    conn.close()

    return {
        "run_id": run_id,
        "mode": mode,
        "started_at": started,
        "ended_at": ended,
        "entities": len(entities),
        "stats": stats,
        "total_new": total_new,
        "events": all_events,
        "verification": verif_meta,
    }


def run_daily_flow(
    mode: str = "production",
    sources: list[str] | None = None,
    cfg_path: str | None = None,
    limit_entities: int | None = None,
    publish_card: bool = True,
    write_tables: bool = True,
    dry_run: bool = False,
) -> dict:
    """主 Agent 生产日流程：采集 → 登记子 Agent（研判+填表）→ 产出子 Agent（每日卡片）。"""
    from src.subagents.output import agent as output_agent
    from src.subagents.registrar import agent as registrar_agent

    cfg = load_config(cfg_path)
    r = run(mode=mode, sources=sources, cfg_path=cfg_path, limit_entities=limit_entities)
    day = (r.get("started_at") or "")[:10]
    conn = dbm.connect(cfg["db_path"])
    try:
        entities = load_entities(cfg["watchlist_path"])
        stats = r.get("stats") or {}
        ok_sources = [k for k, v in stats.items() if isinstance(v, dict) and v.get("status") in ("ok", "partial")]
        reg = registrar_agent.register_events(
            conn, cfg, r.get("events") or [], run_id=r["run_id"], day=day,
            entities=entities, sources_ok=ok_sources, stats=stats,
            started=r.get("started_at", ""), ended=r.get("ended_at", ""),
            write_t2=write_tables, write_t3=write_tables, write_t1=write_tables, log_t6=write_tables,
            dry_run=dry_run or not write_tables,
        )
    finally:
        conn.close()
    card = None
    if publish_card and not dry_run and write_tables:
        card = output_agent.send_daily_card(cfg, day=day)
    return {"run": r, "register": reg, "card": card}


def run_weekly(week: str | None = None, start: str | None = None, end: str | None = None,
               publish: bool = False, send: bool = False, offline: bool = False,
               cfg_path: str | None = None) -> dict:
    """产出子 Agent 的周报入口（懒加载 weekly_report，避免日常采集依赖 matplotlib）。"""
    from src.subagents.output import agent as output_agent

    return output_agent.run_weekly(
        week=week, start=start, end=end, publish=publish, send=send,
        offline=offline, cfg_path=cfg_path,
    )
