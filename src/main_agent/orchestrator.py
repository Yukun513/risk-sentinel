# -*- coding: utf-8 -*-
"""主 Agent：串行调度子 Agent，负责 run_id、闸门、统计与留痕。

MVP 只接通两个只读源：破产爬虫库、拍卖爬虫库。
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime
from pathlib import Path

from src.common import db as dbm
from src.common.runtime import load_config
from src.common.timeutil import now_cst, now_iso
from src.subagents.collector import auction_adapter, bankruptcy_adapter
from src.subagents.normalizer.events import build_events
from src.subagents.rules.engine import apply_rules

ADAPTERS = {
    "bankruptcy": bankruptcy_adapter.collect,
    "auction": auction_adapter.collect,
}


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
                "captured_at": now_iso(),
                "detail": event.get("detail"),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return p


def run(mode: str = "dry-run", sources: list[str] | None = None, cfg_path: str | None = None) -> dict:
    cfg = load_config(cfg_path)
    entities = load_entities(cfg["watchlist_path"])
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

    picked = sources or list(ADAPTERS.keys())
    stats: dict[str, dict] = {}
    all_events: list[dict] = []

    for name in picked:
        fn = ADAPTERS.get(name)
        if not fn:
            stats[name] = {"status": "skipped", "reason": "unknown adapter"}
            continue
        res = fn(cfg["sources"][f"{name}_db"], since_days=int(cfg.get("since_days", 400)))
        events = build_events(res.items, entities, cfg)
        new_n = 0
        for ev in events:
            ent = next((e for e in entities if e["name"] == ev["entity_name"]), {})
            ev = apply_rules(ev, ent, cfg)
            ev["evidence_path"] = _write_evidence(cfg, ev, ev["title"])
            if dbm.insert_event(conn, ev):
                new_n += 1
            all_events.append(ev)
        dup_n = len(events) - new_n
        stats[name] = {
            "status": res.status,
            "error": res.error,
            "items": len(res.items),
            "matched": len(events),
            "new_events": new_n,
            "duplicates": dup_n,
        }
        conn.execute(
            """INSERT INTO source_state(source, last_run_at, last_status, last_error, last_count)
               VALUES(?,?,?,?,?)
               ON CONFLICT(source) DO UPDATE SET
                 last_run_at=excluded.last_run_at,
                 last_status=excluded.last_status,
                 last_error=excluded.last_error,
                 last_count=excluded.last_count""",
            (name, now_iso(), res.status, res.error, len(res.items)),
        )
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
    }
