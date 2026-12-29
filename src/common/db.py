# -*- coding: utf-8 -*-
"""SQLite schema 与基础读写。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .timeutil import now_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS entities (
  name TEXT PRIMARY KEY,
  credit_code TEXT DEFAULT '',
  tags TEXT DEFAULT '[]',
  is_core INTEGER DEFAULT 0,
  status TEXT DEFAULT 'active',
  aliases TEXT DEFAULT '[]',
  category TEXT DEFAULT '',
  relation TEXT DEFAULT '',
  open_status TEXT DEFAULT '',
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS events (
  norm_key TEXT PRIMARY KEY,
  entity_name TEXT NOT NULL,
  credit_code TEXT DEFAULT '',
  category TEXT NOT NULL,
  subcategory TEXT NOT NULL,
  title TEXT,
  occur_date TEXT,
  found_at TEXT,
  amount REAL,
  case_no TEXT DEFAULT '',
  court TEXT DEFAULT '',
  source TEXT NOT NULL,
  source_url TEXT DEFAULT '',
  evidence_path TEXT DEFAULT '',
  level TEXT NOT NULL,
  status TEXT DEFAULT '待确认',
  confidence INTEGER DEFAULT 100,
  detail_json TEXT DEFAULT '{}',
  created_at TEXT,
  updated_at TEXT
);

CREATE TABLE IF NOT EXISTS runs (
  run_id TEXT PRIMARY KEY,
  mode TEXT,
  started_at TEXT,
  ended_at TEXT,
  status TEXT,
  stats_json TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS source_state (
  source TEXT PRIMARY KEY,
  last_run_at TEXT,
  last_status TEXT,
  last_error TEXT DEFAULT '',
  last_count INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS feishu_sync (
  norm_key TEXT,
  record_id TEXT,
  table_name TEXT,
  synced_at TEXT,
  PRIMARY KEY (norm_key, table_name)
);

CREATE TABLE IF NOT EXISTS t1_applied (
  norm_key TEXT PRIMARY KEY,
  entity_name TEXT,
  factor_code TEXT,
  level TEXT,
  applied_at TEXT
);

CREATE TABLE IF NOT EXISTS aqc_factor_base (
  entity_name TEXT NOT NULL,
  factor_code TEXT NOT NULL,
  stock_total INTEGER DEFAULT 0,
  updated_at TEXT,
  PRIMARY KEY(entity_name, factor_code)
);

CREATE TABLE IF NOT EXISTS source_observations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_id TEXT DEFAULT '',
  entity_name TEXT NOT NULL,
  factor_code TEXT NOT NULL,
  source TEXT NOT NULL,
  value_num REAL,
  value_text TEXT DEFAULT '',
  observed_at TEXT,
  meta_json TEXT DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS verification_tasks (
  task_id TEXT PRIMARY KEY,
  run_id TEXT DEFAULT '',
  entity_name TEXT NOT NULL,
  factor_code TEXT NOT NULL,
  reason TEXT NOT NULL,
  status TEXT DEFAULT 'pending',
  tier TEXT DEFAULT '',
  primary_sources TEXT DEFAULT '[]',
  cross_sources TEXT DEFAULT '[]',
  trigger_sources TEXT DEFAULT '[]',
  detail_json TEXT DEFAULT '{}',
  resolution TEXT DEFAULT '',
  created_at TEXT,
  updated_at TEXT,
  resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS verification_checks (
  task_id TEXT NOT NULL,
  source TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'cross',
  result TEXT NOT NULL,
  value TEXT DEFAULT '',
  note TEXT DEFAULT '',
  checked_at TEXT,
  PRIMARY KEY (task_id, source, role)
);

CREATE INDEX IF NOT EXISTS idx_events_entity ON events(entity_name);
CREATE INDEX IF NOT EXISTS idx_events_level ON events(level);
CREATE INDEX IF NOT EXISTS idx_events_status ON events(status);
CREATE INDEX IF NOT EXISTS idx_obs_entity_factor ON source_observations(entity_name, factor_code, source, id);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON verification_tasks(status, created_at);
"""


def _migrate(conn: sqlite3.Connection) -> None:
    """兼容旧库：补齐后加的列，并把 feishu_sync 主键升级为 (norm_key, table_name)。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(entities)").fetchall()}
    for col in ("category", "relation", "open_status"):
        if col not in cols:
            conn.execute(f"ALTER TABLE entities ADD COLUMN {col} TEXT DEFAULT ''")

    pk_cols = [r[1] for r in conn.execute("PRAGMA table_info(feishu_sync)").fetchall() if r[5]]
    if pk_cols and pk_cols != ["norm_key", "table_name"]:
        conn.executescript(
            """
            ALTER TABLE feishu_sync RENAME TO feishu_sync_old;
            CREATE TABLE feishu_sync (
              norm_key TEXT,
              record_id TEXT,
              table_name TEXT,
              synced_at TEXT,
              PRIMARY KEY (norm_key, table_name)
            );
            INSERT OR IGNORE INTO feishu_sync(norm_key, record_id, table_name, synced_at)
              SELECT norm_key, record_id, table_name, synced_at FROM feishu_sync_old;
            DROP TABLE feishu_sync_old;
            """
        )
    conn.commit()


def connect(db_path: str) -> sqlite3.Connection:
    if db_path != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def upsert_entity(conn: sqlite3.Connection, ent: dict) -> None:
    conn.execute(
        """INSERT INTO entities(name, credit_code, tags, is_core, status, aliases,
                                category, relation, open_status, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(name) DO UPDATE SET
             credit_code=excluded.credit_code,
             tags=excluded.tags,
             is_core=excluded.is_core,
             status=excluded.status,
             aliases=excluded.aliases,
             category=excluded.category,
             relation=excluded.relation,
             open_status=excluded.open_status,
             updated_at=excluded.updated_at""",
        (
            ent["name"],
            ent.get("credit_code") or "",
            json.dumps(ent.get("tags") or [], ensure_ascii=False),
            1 if ent.get("is_core") else 0,
            ent.get("status") or "active",
            json.dumps(ent.get("aliases") or [], ensure_ascii=False),
            ent.get("category") or "",
            ent.get("relation") or "",
            ent.get("open_status") or "",
            now_iso(),
        ),
    )


def insert_event(conn: sqlite3.Connection, ev: dict) -> bool:
    """返回 True 表示新插入；False 表示已存在（幂等）。"""
    cur = conn.execute(
        """INSERT OR IGNORE INTO events(
             norm_key, entity_name, credit_code, category, subcategory, title,
             occur_date, found_at, amount, case_no, court, source, source_url,
             evidence_path, level, status, confidence, detail_json, created_at, updated_at
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            ev["norm_key"],
            ev["entity_name"],
            ev.get("credit_code") or "",
            ev["category"],
            ev["subcategory"],
            ev.get("title") or "",
            ev.get("occur_date") or "",
            now_iso(),
            ev.get("amount"),
            ev.get("case_no") or "",
            ev.get("court") or "",
            ev["source"],
            ev.get("source_url") or "",
            ev.get("evidence_path") or "",
            ev["level"],
            ev.get("status") or "待确认",
            int(ev.get("confidence", 100)),
            json.dumps(ev.get("detail") or {}, ensure_ascii=False),
            now_iso(),
            now_iso(),
        ),
    )
    return cur.rowcount > 0
