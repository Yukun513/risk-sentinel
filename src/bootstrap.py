# -*- coding: utf-8 -*-
"""风控哨兵·SQLite 状态库（唯一建库原件）。

表：
- companies    监控清单快照（飞书 Base 同步目标）
- signals      归一化信号（norm_key 去重，多源合并）
- runs         每次采集运行日志（心跳/补跑依据，跨运行共享台账）
- scan_state   查询型渠道的企业级滚动状态（上次有效查询时间）

运行：python -X utf8 bootstrap.py [--db PATH]
"""
import sqlite3
import sys
from pathlib import Path

DEFAULT_DB = Path(r"D:\risk-sentinel\data\sentinel.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS companies (
  id INTEGER PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,          -- 企业完整登记名
  credit_code TEXT,
  tag TEXT,                           -- 主体类别（朗基系/合作方/子公司/关联项目主体/其他）
  relation TEXT,                      -- 与我方关系（自有托管/合作/债权/担保/其他）
  open_status TEXT,                   -- 当前存续状态（开业/存续/注销/吊销…）
  is_core INTEGER DEFAULT 0,
  status TEXT DEFAULT 'active',       -- active/paused/removed
  base_record_id TEXT UNIQUE,         -- 台账 T1 record_id（差量同步键）
  synced_at TEXT,
  notes TEXT
);

CREATE TABLE IF NOT EXISTS signals (
  id INTEGER PRIMARY KEY,
  norm_key TEXT UNIQUE NOT NULL,      -- 信用代码|企业名#信号类型#案号/文号
  company_name TEXT NOT NULL,
  signal_type TEXT NOT NULL,          -- bankruptcy/shixin/zhongben/executed/
                                      -- limit_high/tax_violation/penalty/
                                      -- equity_freeze/court_notice/change_record
  severity TEXT NOT NULL,             -- P0/P1/P2
  case_no TEXT,
  court TEXT,
  amount TEXT,
  detail TEXT,                        -- JSON：渠道原始字段包
  sources TEXT,                       -- JSON：["zxgk","aiqicha",...] 追加式
  evidence_path TEXT,
  first_seen TEXT NOT NULL,
  last_seen TEXT NOT NULL,
  confirmed INTEGER DEFAULT 0,        -- 爱企查确认过
  pushed INTEGER DEFAULT 0,           -- 已推送（防重复推送）
  push_level TEXT                     -- instant(P0)/evening(P1)/weekly(P2)
);

CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY,
  channel TEXT NOT NULL,              -- pccz/rmfygg/zxgk/creditchina/gsxt/aiqicha
  started_at TEXT NOT NULL,
  ended_at TEXT,
  status TEXT,                        -- ok/partial/failed/skipped
  companies_ok INTEGER DEFAULT 0,     -- 有效页
  companies_empty INTEGER DEFAULT 0,  -- 无效页/拦截页（未查成）
  companies_error INTEGER DEFAULT 0,
  new_signals INTEGER DEFAULT 0,
  note TEXT
);

CREATE TABLE IF NOT EXISTS scan_state (
  company_id INTEGER NOT NULL,
  channel TEXT NOT NULL,
  last_ok_date TEXT,                  -- 上次有效查询日期（滚动批与去重用）
  last_result TEXT,                   -- ok/empty
  PRIMARY KEY (company_id, channel)
);

CREATE INDEX IF NOT EXISTS idx_signals_company ON signals(company_name);
CREATE INDEX IF NOT EXISTS idx_signals_type ON signals(signal_type, severity);
CREATE INDEX IF NOT EXISTS idx_runs_channel ON runs(channel, started_at);
"""


def get_conn(db_path: Path | str | None = None) -> sqlite3.Connection:
    p = Path(db_path) if db_path else DEFAULT_DB
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    _migrate(conn)
    return conn


# 老库补列（CREATE TABLE IF NOT EXISTS 不会给已存在的表加列）
_MIGRATIONS = [
    ("companies", "relation", "TEXT"),
    ("companies", "open_status", "TEXT"),
]


def _migrate(conn: sqlite3.Connection) -> None:
    for table, col, decl in _MIGRATIONS:
        exists = conn.execute(
            "SELECT COUNT(*) FROM pragma_table_info(?) WHERE name=?", (table, col)
        ).fetchone()[0]
        if not exists:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
                conn.commit()
            except sqlite3.OperationalError:
                pass  # 表尚未建（首次 init_db 前）


def init_db(db_path: Path | str | None = None) -> Path:
    p = Path(db_path) if db_path else DEFAULT_DB
    conn = get_conn(p)
    conn.executescript(SCHEMA)
    conn.commit()
    conn.close()
    return p


if __name__ == "__main__":
    db = init_db(sys.argv[sys.argv.index("--db") + 1] if "--db" in sys.argv else None)
    conn = get_conn(db)
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    print(f"DB ready: {db}")
    print(f"tables: {', '.join(tables)}")
    conn.close()
