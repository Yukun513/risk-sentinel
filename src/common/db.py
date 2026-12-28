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
  norm_key TEXT PRIMARY KEY,
  record_id TEXT,
  table_name TEXT,
  synced_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_events_entity ON events(entity_name);
CREATE INDEX IF NOT EXISTS idx_events_level ON events(level);
CREATE INDEX IF NOT EXISTS idx_events_status ON events(status);
"""


def connect(db_path: str) -> sqlite3.Connection:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


def upsert_entity(conn: sqlite3.Connection, ent: dict) -> None:
    conn.execute(
        """INSERT INTO entities(name, credit_code, tags, is_core, status, aliases, updated_at)
           VALUES(?,?,?,?,?,?,?)
           ON CONFLICT(name) DO UPDATE SET
             credit_code=excluded.credit_code,
             tags=excluded.tags,
             is_core=excluded.is_core,
             status=excluded.status,
             aliases=excluded.aliases,
             updated_at=excluded.updated_at""",
        (
            ent["name"],
            ent.get("credit_code") or "",
            json.dumps(ent.get("tags") or [], ensure_ascii=False),
            1 if ent.get("is_core") else 0,
            ent.get("status") or "active",
            json.dumps(ent.get("aliases") or [], ensure_ascii=False),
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
