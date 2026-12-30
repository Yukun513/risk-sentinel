# -*- coding: utf-8 -*-
"""三层因子数据模型：存量快照 → 变动索引 → 明细。

职责边界（纯采集侧，不写任何飞书表）：
- 表一 factor_snapshot   每日「企业 × 35 因子」存量数值快照，供 registrar 覆盖更新 T1；
- 表二 factor_change_queue 由表一相邻两日 diff 生成「公司 + 因子」索引，只索引有变化的项；
- 表三 factor_detail      按表二索引抓到的明细，强制保存原官网链接。

设计要点：
1. 无自动源的因子（如 33/34/35）写 status='no_source' 且 value 留 NULL，绝不用 0 填充，
   否则会与 routing.py 的 manual_other 口径冲突，并在次日 diff 中伪造出「下降」变动。
2. 源失败写 status='failed'，同样不参与变动判定，避免把「取数失败」误判成「数据减少」。
3. 首次采集写 status='baseline'，不产生变动索引，防止历史存量在首轮被灌成「今日新增」。
4. 表三 source_url 设 NOT NULL + CHECK 非空，从库层面保证每条明细可回溯到原官网。
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Any, Iterable

from src.common.timeutil import now_iso

# ---------------------------------------------------------------- 表结构

SCHEMA = """
CREATE TABLE IF NOT EXISTS factor_snapshot (
  snapshot_date TEXT NOT NULL,
  entity_name TEXT NOT NULL,
  credit_code TEXT DEFAULT '',
  factor_code TEXT NOT NULL,
  value_num REAL,
  value_text TEXT DEFAULT '',
  value_hash TEXT DEFAULT '',
  value_kind TEXT DEFAULT 'num',
  status TEXT NOT NULL DEFAULT 'ok',
  primary_source TEXT DEFAULT '',
  confidence INTEGER DEFAULT 100,
  source_url TEXT DEFAULT '',
  observed_at TEXT,
  meta_json TEXT DEFAULT '{}',
  created_at TEXT,
  PRIMARY KEY (snapshot_date, entity_name, factor_code)
);

CREATE TABLE IF NOT EXISTS factor_change_queue (
  queue_id TEXT PRIMARY KEY,
  detected_date TEXT NOT NULL,
  entity_name TEXT NOT NULL,
  credit_code TEXT DEFAULT '',
  factor_code TEXT NOT NULL,
  factor_name TEXT DEFAULT '',
  change_type TEXT NOT NULL,
  prev_value TEXT DEFAULT '',
  curr_value TEXT DEFAULT '',
  delta REAL,
  priority TEXT DEFAULT 'P2',
  trigger_sources TEXT DEFAULT '[]',
  status TEXT DEFAULT 'pending',
  attempts INTEGER DEFAULT 0,
  last_attempt_at TEXT,
  detail_count INTEGER DEFAULT 0,
  last_error TEXT DEFAULT '',
  note TEXT DEFAULT '',
  created_at TEXT,
  updated_at TEXT,
  UNIQUE (detected_date, entity_name, factor_code)
);

CREATE TABLE IF NOT EXISTS factor_detail (
  detail_id TEXT PRIMARY KEY,
  queue_id TEXT DEFAULT '',
  detected_date TEXT NOT NULL,
  entity_name TEXT NOT NULL,
  credit_code TEXT DEFAULT '',
  factor_code TEXT NOT NULL,
  source TEXT NOT NULL,
  source_item_id TEXT DEFAULT '',
  publish_date TEXT DEFAULT '',
  occur_date TEXT DEFAULT '',
  case_no TEXT DEFAULT '',
  court TEXT DEFAULT '',
  plaintiff TEXT DEFAULT '',
  defendant TEXT DEFAULT '',
  execution_target TEXT DEFAULT '',
  asset_desc TEXT DEFAULT '',
  persons TEXT DEFAULT '',
  amount REAL,
  summary TEXT DEFAULT '',
  source_url TEXT NOT NULL,
  is_latest TEXT DEFAULT '待核',
  data_status TEXT DEFAULT '有明细',
  level TEXT DEFAULT 'P2',
  confidence INTEGER DEFAULT 100,
  raw_json TEXT DEFAULT '{}',
  created_at TEXT,
  updated_at TEXT,
  UNIQUE (queue_id, source, source_item_id),
  CHECK (length(trim(source_url)) > 0)
);

CREATE INDEX IF NOT EXISTS idx_snap_entity_factor
  ON factor_snapshot(entity_name, factor_code, snapshot_date DESC);
CREATE INDEX IF NOT EXISTS idx_snap_date_status
  ON factor_snapshot(snapshot_date, status);
CREATE INDEX IF NOT EXISTS idx_queue_status_date
  ON factor_change_queue(status, detected_date, priority);
CREATE INDEX IF NOT EXISTS idx_queue_entity_factor
  ON factor_change_queue(entity_name, factor_code, detected_date DESC);
CREATE INDEX IF NOT EXISTS idx_detail_entity_factor
  ON factor_detail(entity_name, factor_code, detected_date DESC);
CREATE INDEX IF NOT EXISTS idx_detail_queue
  ON factor_detail(queue_id, source);

-- ---------------------------------------------------------------
-- 登记层读取视图（只读，供登记子 Agent 直接 SELECT）
--
-- 分工文档把「source_observations / events / t3_daily」划给两侧，
-- 但采集侧实际落库的是上面三张表。为了不让登记侧为了字段名再写一层适配，
-- 这里用视图把采集侧结构映射成文档里的名字与列名：
--   v_source_observations ← factor_detail（采集到的原始事实，一条事件一行）
--   v_t3_daily            ← factor_change_queue + factor_detail 的「因子增量行」
-- events 是登记层研判后的产物，归登记侧所有，采集侧不建、不写。
-- 视图只读，登记侧可安全依赖；改采集侧内部结构只需同步改视图定义。
-- ---------------------------------------------------------------
CREATE VIEW IF NOT EXISTS v_source_observations AS
SELECT
  d.detail_id              AS source_id,
  d.source                 AS source,
  d.entity_name            AS entity_name,
  d.credit_code            AS credit_code,
  d.factor_code            AS factor_code,
  d.summary                AS title,
  d.summary                AS content,
  d.publish_date           AS publish_date,
  d.plaintiff              AS plaintiff,
  d.defendant              AS defendant,
  d.execution_target       AS execution_target,
  d.amount                 AS amount,
  d.asset_desc             AS asset,
  d.persons                AS persons,
  d.case_no                AS case_no,
  d.court                  AS court,
  d.source_url             AS url,
  d.confidence             AS confidence,
  d.is_latest              AS is_latest,
  d.data_status            AS data_status,
  d.detected_date          AS collected_date,
  -- 平台原始公告类型（rmfygg.announcement_type；无则空串），供登记侧按公告口径调置信度
  CASE WHEN json_valid(d.raw_json)
       THEN COALESCE(json_extract(d.raw_json, '$.extra.announcement_type'), '')
       ELSE '' END         AS notice_type,
  -- 口径标记：20/25 来自 rmfygg 属公告口径近似，登记侧据此降档
  CASE
    WHEN d.source = 'rmfygg' AND d.factor_code IN ('20','25') THEN '公告口径近似'
    WHEN d.factor_code = '34' AND d.source = 'shcpe' THEN '官方名单（未披露口径）'
    WHEN d.source IN ('rmfygg','pccz','shcpe') THEN '官方源'
    ELSE '商业源'
  END                      AS caliber
FROM factor_detail d;

CREATE VIEW IF NOT EXISTS v_t3_daily AS
SELECT
  q.detected_date          AS 采集日,
  q.entity_name            AS 企业名称,
  q.credit_code            AS 统一社会信用代码,
  q.factor_code            AS 因子编号,
  q.factor_name            AS 事件二级,
  -- 名单型没有数值差，用「现值-前值」的集合规模差近似不了，就留 NULL 让登记侧填，
  -- 绝不用 0 顶替（0 在 T3 里含义是「今日无新增」，与「类型不适用」是两回事）。
  -- delta 在库里是 REAL；整数条数去小数位，避免「新增 1.0 条」这种读法
  CASE WHEN q.delta IS NOT NULL AND q.delta = CAST(q.delta AS INTEGER)
       THEN CAST(q.delta AS INTEGER) ELSE q.delta END
                           AS 今日新增数,
  q.prev_value             AS 前值,
  q.curr_value             AS 现值,
  -- 摘要按变动类型给不同措辞：数值型讲「新增 N 条」，名单型讲「名单变动」，
  -- 名单型 delta 本就为空（集合变动没有数值差），不能显示成「新增 ? 条」。
  (CASE
     WHEN q.factor_name LIKE q.factor_code || ' %' THEN q.factor_name
     ELSE q.factor_code || ' ' || q.factor_name
   END)
  || (CASE
        WHEN q.delta IS NOT NULL THEN ' 新增 ' ||
             (CASE WHEN q.delta = CAST(q.delta AS INTEGER)
                   THEN CAST(CAST(q.delta AS INTEGER) AS TEXT)
                   ELSE CAST(q.delta AS TEXT) END) || ' 条'
        WHEN q.change_type = 'changed' THEN ' 名单有变动'
        WHEN q.change_type = 'appear' THEN ' 首次出现'
        ELSE ' 有更新'
      END)
                           AS 事件摘要,
  q.status                 AS 采集状态,
  (SELECT COUNT(*) FROM factor_detail d WHERE d.queue_id = q.queue_id)
                           AS 明细条数,
  CASE
    WHEN (SELECT COUNT(*) FROM factor_detail d WHERE d.queue_id = q.queue_id) > 0
      THEN '有明细'
    -- 32 对外投资为「仅计数」型（决策不下钻）：变动只报计数，不产明细，
    -- 按与登记侧约定的口径单列，不能混成「待核查」（那是无自动源的语义）
    WHEN q.factor_code = '32' THEN '计数变动/明细待补'
    -- 13 行政处罚：平台仅给 tabs 计数，明细被配额墙拦截，无可下钻条目
    WHEN q.factor_code = '13' THEN '仅计数'
    WHEN q.status = 'no_detail' THEN '明细待补'
    WHEN q.status = 'manual' THEN '待核查'
    WHEN q.status IN ('failed','error') THEN '采集失败'
    ELSE '明细待补'
  END                      AS 数据状态
FROM factor_change_queue q;
"""

# 快照状态取值
STATUS_OK = "ok"
STATUS_BASELINE = "baseline"
STATUS_NO_SOURCE = "no_source"
STATUS_EMPTY_SOURCE = "empty_source"
STATUS_FAILED = "failed"

# 表二状态取值
QUEUE_PENDING = "pending"
QUEUE_FETCHING = "fetching"
QUEUE_FETCHED = "fetched"
QUEUE_NO_DETAIL = "no_detail"
QUEUE_FAILED = "failed"
QUEUE_MANUAL = "manual"

# 可变动的类型
CHANGE_INCREASE = "increase"
CHANGE_DECREASE = "decrease"
CHANGE_CHANGED = "changed"
CHANGE_APPEAR = "appear"


# 后加的列：CREATE TABLE IF NOT EXISTS 不会给已存在的表补列，
# 老库（已跑过上一版）会静默缺列，读写时报 no such column。
# 这里按「表实有列 vs 期望列」做差集，只补缺的，不动已有数据。
_ADDED_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("factor_detail", "persons", "TEXT DEFAULT ''"),
    ("factor_detail", "is_latest", "TEXT DEFAULT '待核'"),
    ("factor_detail", "data_status", "TEXT DEFAULT '有明细'"),
)


def _migrate_columns(conn) -> list[str]:
    """给已存在的老表补齐后加的列，返回实际补上的「表.列」。"""
    added: list[str] = []
    for table, col, ddl in _ADDED_COLUMNS:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if not cols or col in cols:
            continue
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
        added.append(f"{table}.{col}")
    if added:
        conn.commit()
    return added


def ensure_schema(conn) -> None:
    """幂等建表；不改动 db.py 里的框架侧表，避免与主分支冲突。"""
    # 视图定义会随字段演进变化，而 CREATE VIEW IF NOT EXISTS 不会更新已存在的定义，
    # 老库会一直停留在旧定义上。故先删后建，保证视图始终与代码一致。
    conn.executescript(
        "DROP VIEW IF EXISTS v_source_observations;"
        "DROP VIEW IF EXISTS v_t3_daily;"
    )
    conn.executescript(SCHEMA)
    conn.commit()
    _migrate_columns(conn)


# ------------------------------------------------- 上游依赖表的兼容层
#
# 背景：生产运行在合作方机器上，那里的数据库可能是全新的（没有跑过爱企查采集器，
# 甚至库文件都不存在）。本模块的表一会读 aqc_snapshot / aqc_biz_snapshot /
# aqc_factor_base 三张上游表，若直接 SELECT 会抛 no such table 让整轮采集崩掉。
#
# 处理原则：缺表时按上游的最小结构建空表，让本层优雅降级为「取不到值」，
# 而不是让整个采集流程失败。真正的表结构与写入仍归 aiqicha_adapter 所有，
# 这里只保证「表在、能读、读出空」。
#
# 注意：这些是 CREATE TABLE IF NOT EXISTS，若上游已建过则完全不动。

UPSTREAM_SCHEMA = """
CREATE TABLE IF NOT EXISTS aqc_snapshot (
  entity_name TEXT PRIMARY KEY,
  self_risk INTEGER,
  union_risk INTEGER,
  open_status TEXT,
  pid TEXT,
  reg_no TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS aqc_biz_snapshot (
  entity_name TEXT PRIMARY KEY,
  credit_code TEXT DEFAULT '',
  pid TEXT DEFAULT '',
  ent_name TEXT DEFAULT '',
  reg_addr TEXT DEFAULT '',
  scope TEXT DEFAULT '',
  reg_capital TEXT DEFAULT '',
  paidin_capital TEXT DEFAULT '',
  legal_person TEXT DEFAULT '',
  directors TEXT DEFAULT '[]',
  shareholders TEXT DEFAULT '[]',
  suspect_holder TEXT DEFAULT '',
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS aqc_factor_base (
  entity_name TEXT NOT NULL,
  factor_code TEXT NOT NULL,
  stock_total INTEGER DEFAULT 0,
  updated_at TEXT,
  PRIMARY KEY(entity_name, factor_code)
);
-- 票交所《信用信息未披露名单》（因子 34，月频官方名单）落库结构：
--   shcpe_issue      期次元信息（一期一行）
--   shcpe_list_raw   当期全量名单（约 3400 行，按 USCC 匹配）
--   shcpe_entity_hit 主体命中行（只存命中，未命中即 0）
CREATE TABLE IF NOT EXISTS shcpe_issue (
  issue TEXT PRIMARY KEY,
  article_id TEXT DEFAULT '',
  title TEXT DEFAULT '',
  publish_date TEXT DEFAULT '',
  total_rows INTEGER DEFAULT 0,
  source_url TEXT DEFAULT '',
  matched INTEGER DEFAULT 0,      -- 1=已完成主体匹配（0 时快照层不得把「未命中」当 0 写）
  fetched_at TEXT
);
CREATE TABLE IF NOT EXISTS shcpe_list_raw (
  issue TEXT NOT NULL,
  seq INTEGER NOT NULL,
  entity_name TEXT DEFAULT '',
  credit_code TEXT NOT NULL,
  PRIMARY KEY(issue, seq)
);
CREATE INDEX IF NOT EXISTS idx_shcpe_raw_uscc
  ON shcpe_list_raw(credit_code, issue);
CREATE TABLE IF NOT EXISTS shcpe_entity_hit (
  entity_name TEXT NOT NULL,
  credit_code TEXT DEFAULT '',
  issue TEXT NOT NULL,
  seq INTEGER NOT NULL,
  list_name TEXT DEFAULT '',
  list_uscc TEXT DEFAULT '',
  fetched_at TEXT,
  PRIMARY KEY(entity_name, issue, seq)
);
"""


def ensure_upstream_tables(conn) -> list[str]:
    """确保上游依赖表存在；返回本次新建的表名（空列表表示都已在）。"""
    before = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    conn.executescript(UPSTREAM_SCHEMA)
    conn.commit()
    after = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    return sorted(after - before)


def table_exists(conn, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def fetch_pid(conn, entity_name: str) -> str:
    """安全取主体 pid；表不存在或字段为空一律返回空串，绝不抛异常。"""
    if not table_exists(conn, "aqc_snapshot"):
        return ""
    try:
        row = conn.execute(
            "SELECT pid FROM aqc_snapshot WHERE entity_name=?", (entity_name,)
        ).fetchone()
    except Exception:  # noqa: BLE001
        return ""
    if not row:
        return ""
    return (row[0] or "") if not isinstance(row, dict) else (row.get("pid") or "")


# ---------------------------------------------------------------- 工具

def _hash_value(kind: str, text: str) -> str:
    norm = " ".join((text or "").split())
    if kind == "set":
        norm = "|".join(sorted(x.strip() for x in norm.split("|") if x.strip()))
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]


def _queue_id(day: str, entity: str, code: str) -> str:
    raw = f"{day}|{entity}|{code}"
    return "fc-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def queue_id_for(day: str, entity: str, code: str) -> str:
    """对外暴露的 queue_id 生成器。

    第一层就地生成表三明细时需要与表二一致的 queue_id，
    这样即便同一天第二层再处理一遍，明细行也是覆盖而非重复。
    """
    return _queue_id(day, entity, str(code).zfill(2))


def _detail_id(queue_id: str, source: str, item_id: str) -> str:
    raw = f"{queue_id}|{source}|{item_id}"
    return "fd-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _fmt(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


# ---------------------------------------------------------------- 表一

def put_snapshot(conn, day: str, entity_name: str, factor_code: str,
                 value: Any = None, *, kind: str = "num", status: str = STATUS_OK,
                 primary_source: str = "", credit_code: str = "", confidence: int = 100,
                 source_url: str = "", meta: dict | None = None,
                 observed_at: str = "") -> None:
    """写入一条「企业 × 因子 × 日」快照；同键重复写覆盖。"""
    is_num = kind == "num"
    vnum = None
    vtext = ""
    if status in (STATUS_OK, STATUS_BASELINE) and value is not None:
        if is_num:
            try:
                vnum = float(value)
            except (TypeError, ValueError):
                vnum = None
        else:
            vtext = str(value)
    elif status == STATUS_OK and value is not None:
        vtext = str(value)

    vhash = "" if is_num else (_hash_value(kind, vtext) if vtext else "")
    conn.execute(
        """INSERT INTO factor_snapshot(
             snapshot_date, entity_name, credit_code, factor_code, value_num, value_text,
             value_hash, value_kind, status, primary_source, confidence, source_url,
             observed_at, meta_json, created_at
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(snapshot_date, entity_name, factor_code) DO UPDATE SET
             credit_code=excluded.credit_code, value_num=excluded.value_num,
             value_text=excluded.value_text, value_hash=excluded.value_hash,
             value_kind=excluded.value_kind, status=excluded.status,
             primary_source=excluded.primary_source, confidence=excluded.confidence,
             source_url=excluded.source_url, observed_at=excluded.observed_at,
             meta_json=excluded.meta_json""",
        (day, entity_name, credit_code, factor_code, vnum, vtext, vhash, kind, status,
         primary_source, int(confidence), source_url, observed_at or now_iso(),
         json.dumps(meta or {}, ensure_ascii=False), now_iso()),
    )


def put_snapshot_bulk(conn, day: str, records: Iterable[dict]) -> int:
    n = 0
    for r in records:
        put_snapshot(
            conn, day, r["entity_name"], r["factor_code"],
            r.get("value"), kind=r.get("kind", "num"), status=r.get("status", STATUS_OK),
            primary_source=r.get("primary_source", ""), credit_code=r.get("credit_code", ""),
            confidence=int(r.get("confidence", 100)), source_url=r.get("source_url", ""),
            meta=r.get("meta"), observed_at=r.get("observed_at", ""),
        )
        n += 1
    conn.commit()
    return n


def prev_snapshot_date(conn, day: str) -> str:
    """取严格早于 day 的最近快照日。"""
    row = conn.execute(
        "SELECT MAX(snapshot_date) FROM factor_snapshot WHERE snapshot_date < ?", (day,)
    ).fetchone()
    return (row[0] or "") if row else ""


def load_snapshot(conn, day: str) -> dict[tuple[str, str], dict]:
    out: dict[tuple[str, str], dict] = {}
    for r in conn.execute("SELECT * FROM factor_snapshot WHERE snapshot_date=?", (day,)):
        d = dict(r)
        d["meta"] = _safe_json(d.get("meta_json"))
        out[(d["entity_name"], d["factor_code"])] = d
    return out


def _safe_json(s: Any) -> dict:
    if isinstance(s, dict):
        return s
    try:
        return json.loads(s or "{}")
    except Exception:
        return {}


# ---------------------------------------------------------------- 表二

def detect_changes(conn, day: str, routes: dict | None = None) -> list[dict]:
    """比对表一相邻两日快照，只为「有变化的公司+因子」生成表二索引。

    判定规则：
    - 前一日不存在该键 → 不产变动（首扫即基线，防历史存量被当成今日新增）；
    - 任一日 status 非 ok/baseline（no_source / failed）→ 跳过，避免用取数失败伪造变动；
    - 数值型：curr > prev → increase；curr < prev → decrease；
    - 文本/集合型：value_hash 不同 → changed；
    - 前一日 no_source/failed、当日 ok → appear（该因子首次被自动源覆盖到）。
    """
    prev_day = prev_snapshot_date(conn, day)
    if not prev_day:
        return []
    cur = load_snapshot(conn, day)
    prev = load_snapshot(conn, prev_day)
    usable = (STATUS_OK, STATUS_BASELINE)

    out: list[dict] = []
    for key, c in cur.items():
        p = prev.get(key)
        if p is None:
            continue
        if c["status"] not in usable:
            continue
        entity, code = key

        if p["status"] not in usable:
            # 之前无源/失败，现在有值 → 首次覆盖
            out.append(_mk_change(day, c, p, CHANGE_APPEAR, None,
                                  "此前无自动源或取数失败，本轮首次取到"))
            continue

        kind = c.get("value_kind") or "num"
        if kind == "num":
            pv, cv = p.get("value_num"), c.get("value_num")
            if pv is None or cv is None:
                continue
            if cv > pv:
                out.append(_mk_change(day, c, p, CHANGE_INCREASE, cv - pv, ""))
            elif cv < pv:
                out.append(_mk_change(day, c, p, CHANGE_DECREASE, cv - pv, ""))
        else:
            ph, ch = p.get("value_hash") or "", c.get("value_hash") or ""
            if ph and ch and ph != ch:
                out.append(_mk_change(day, c, p, CHANGE_CHANGED, None, ""))

    for row in out:
        _enqueue(conn, row, routes)
    conn.commit()
    return out


def _mk_change(day: str, cur: dict, prev: dict, ctype: str,
               delta: Any, note: str) -> dict:
    kind = cur.get("value_kind") or "num"
    if kind == "num":
        pv = _fmt(prev.get("value_num"))
        cv = _fmt(cur.get("value_num"))
    else:
        pv = prev.get("value_text") or ""
        cv = cur.get("value_text") or ""
    return {
        "detected_date": day,
        "entity_name": cur["entity_name"],
        "credit_code": cur.get("credit_code") or "",
        "factor_code": cur["factor_code"],
        "change_type": ctype,
        "prev_value": pv,
        "curr_value": cv,
        "delta": delta,
        "note": note,
    }


def _enqueue(conn, row: dict, routes: dict | None) -> str:
    from .factor_policy import factor_level, factor_name, trigger_sources

    code = row["factor_code"]
    qid = _queue_id(row["detected_date"], row["entity_name"], code)
    conn.execute(
        """INSERT INTO factor_change_queue(
             queue_id, detected_date, entity_name, credit_code, factor_code, factor_name,
             change_type, prev_value, curr_value, delta, priority, trigger_sources,
             status, created_at, updated_at
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(detected_date, entity_name, factor_code) DO UPDATE SET
             change_type=excluded.change_type, prev_value=excluded.prev_value,
             curr_value=excluded.curr_value, delta=excluded.delta,
             priority=excluded.priority, trigger_sources=excluded.trigger_sources,
             note=excluded.note, updated_at=excluded.updated_at""",
        (qid, row["detected_date"], row["entity_name"], row.get("credit_code") or "",
         code, factor_name(code), row["change_type"], row["prev_value"], row["curr_value"],
         row["delta"], factor_level(code),
         json.dumps(trigger_sources(code, routes), ensure_ascii=False),
         QUEUE_PENDING, now_iso(), now_iso()),
    )
    return qid


def pending_queue(conn, day: str = "", limit: int = 200,
                  priorities: Iterable[str] | None = None) -> list[dict]:
    """取待抓取的变动索引，P0 优先、同日按因子编号排序。"""
    sql = "SELECT * FROM factor_change_queue WHERE status IN (?,?)"
    args: list[Any] = [QUEUE_PENDING, QUEUE_FETCHING]
    if day:
        sql += " AND detected_date=?"
        args.append(day)
    plist = [p for p in (priorities or []) if p]
    if plist:
        sql += " AND priority IN (%s)" % ",".join("?" * len(plist))
        args.extend(plist)
    sql += (" ORDER BY CASE priority WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 "
            "WHEN 'P2' THEN 2 ELSE 3 END, factor_code, entity_name LIMIT ?")
    args.append(int(limit))
    out = []
    for r in conn.execute(sql, args):
        d = dict(r)
        d["trigger_sources"] = _safe_json_list(d.get("trigger_sources"))
        out.append(d)
    return out


def _safe_json_list(s: Any) -> list:
    if isinstance(s, list):
        return s
    try:
        v = json.loads(s or "[]")
        return v if isinstance(v, list) else []
    except Exception:
        return []


def mark_queue(conn, queue_id: str, status: str, *,
               detail_count: int | None = None, error: str = "",
               bump_attempt: bool = True) -> None:
    sets = ["status=?", "updated_at=?"]
    args: list[Any] = [status, now_iso()]
    if detail_count is not None:
        sets.append("detail_count=?")
        args.append(int(detail_count))
    if error:
        sets.append("last_error=?")
        args.append(str(error)[:500])
    if bump_attempt:
        sets.append("attempts=attempts+1")
        sets.append("last_attempt_at=?")
        args.append(now_iso())
    args.append(queue_id)
    conn.execute(f"UPDATE factor_change_queue SET {', '.join(sets)} WHERE queue_id=?", args)
    conn.commit()


# ---------------------------------------------------------------- 表三

REQUIRED_DETAIL_FIELDS = ("source_url",)

# 「是否最新公开」判定口径（照文档：7 天内=是，更早=否，无日期=待核）。
# 注意基准是发布日与「采集日」相比，不是与今天相比——补跑历史日时口径才稳定。
LATEST_WINDOW_DAYS = 7


def latest_flag(publish_date: str, ref_day: str = "") -> str:
    """按发布日距采集日的天数给出 是/否/待核。"""
    p = str(publish_date or "").strip()[:10]
    ref = str(ref_day or "").strip()[:10]
    if not p or not ref:
        return "待核"
    try:
        d = (date.fromisoformat(ref) - date.fromisoformat(p)).days
    except ValueError:
        return "待核"
    if d < 0:            # 发布日期晚于采集日：数据本身可疑，交登记层核
        return "待核"
    return "是" if d <= LATEST_WINDOW_DAYS else "否"


def put_details(conn, queue: dict, details: Iterable[dict]) -> int:
    """把一批明细挂到表二索引下；缺原官网链接的条目直接拒收。"""
    qid = queue["queue_id"]
    day = queue["detected_date"]
    saved = 0
    for d in details:
        url = str(d.get("source_url") or "").strip()
        if not url:
            raise ValueError(
                f"明细缺少原官网链接，拒收：{queue['entity_name']} {queue['factor_code']} "
                f"{d.get('source') or ''} {d.get('summary') or ''}"[:300]
            )
        source = str(d.get("source") or "unknown")
        item_id = str(d.get("source_item_id") or "") or hashlib.sha1(
            f"{url}|{d.get('case_no') or ''}|{d.get('publish_date') or ''}".encode("utf-8")
        ).hexdigest()[:20]
        pub = str(d.get("publish_date") or "")
        conn.execute(
            """INSERT INTO factor_detail(
                 detail_id, queue_id, detected_date, entity_name, credit_code, factor_code,
                 source, source_item_id, publish_date, occur_date, case_no, court,
                 plaintiff, defendant, execution_target, asset_desc, persons, amount, summary,
                 source_url, is_latest, data_status, level, confidence, raw_json,
                 created_at, updated_at
               ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(queue_id, source, source_item_id) DO UPDATE SET
                 publish_date=excluded.publish_date, occur_date=excluded.occur_date,
                 case_no=excluded.case_no, court=excluded.court,
                 plaintiff=excluded.plaintiff, defendant=excluded.defendant,
                 execution_target=excluded.execution_target, asset_desc=excluded.asset_desc,
                 persons=excluded.persons,
                 amount=excluded.amount, summary=excluded.summary,
                 source_url=excluded.source_url, is_latest=excluded.is_latest,
                 data_status=excluded.data_status, level=excluded.level,
                 confidence=excluded.confidence, raw_json=excluded.raw_json,
                 updated_at=excluded.updated_at""",
            (_detail_id(qid, source, item_id), qid, day, queue["entity_name"],
             queue.get("credit_code") or "", queue["factor_code"], source, item_id,
             pub, str(d.get("occur_date") or ""),
             str(d.get("case_no") or ""), str(d.get("court") or ""),
             str(d.get("plaintiff") or ""), str(d.get("defendant") or ""),
             str(d.get("execution_target") or ""), str(d.get("asset_desc") or ""),
             str(d.get("persons") or ""),
             d.get("amount"), str(d.get("summary") or "")[:900], url,
             str(d.get("is_latest") or latest_flag(pub, day)),
             str(d.get("data_status") or "有明细"),
             str(d.get("level") or "P2"), int(d.get("confidence", 80)),
             json.dumps(d.get("raw") or {}, ensure_ascii=False), now_iso(), now_iso()),
        )
        saved += 1
    conn.commit()
    return saved


def details_of(conn, queue_id: str) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT * FROM factor_detail WHERE queue_id=? ORDER BY publish_date DESC", (queue_id,)
    )]


def finalize_queue(conn, queue: dict) -> str:
    """按表三实际落地情况收口表二状态。"""
    n = conn.execute(
        "SELECT COUNT(*) FROM factor_detail WHERE queue_id=?", (queue["queue_id"],)
    ).fetchone()[0]
    status = QUEUE_FETCHED if n else QUEUE_NO_DETAIL
    mark_queue(conn, queue["queue_id"], status, detail_count=n, bump_attempt=False)
    return status


def detail_count(conn, entity_name: str, factor_code: str,
                 since: str = "", until: str = "") -> int:
    """统计某企业某因子在时间窗内的明细条数。

    这是 T1 数字列的取值依据：T1 只填数字，数字 = 监控期内的明细行数。
    例：01 企业名称变更，监控期内改过一次名 → 表三 1 行 → T1 填 1；
        从未改名 → 表三 0 行 → T1 填 0。
    """
    sql = ("SELECT COUNT(*) FROM factor_detail "
           "WHERE entity_name=? AND factor_code=?")
    args: list[Any] = [entity_name, str(factor_code).zfill(2)]
    if since:
        sql += " AND detected_date >= ?"
        args.append(since)
    if until:
        sql += " AND detected_date <= ?"
        args.append(until)
    return int(conn.execute(sql, args).fetchone()[0])


def detail_counts_by_entity(conn, day: str = "", since: str = "") -> dict[tuple[str, str], int]:
    """批量取「企业 × 因子」的明细计数，供 T1 整表覆盖时一次算完。

    until 固定为 day（含当日），since 为空则表示统计全部历史。
    """
    sql = "SELECT entity_name, factor_code, COUNT(*) FROM factor_detail WHERE 1=1"
    args: list[Any] = []
    if since:
        sql += " AND detected_date >= ?"
        args.append(since)
    if day:
        sql += " AND detected_date <= ?"
        args.append(day)
    sql += " GROUP BY entity_name, factor_code"
    return {(r[0], r[1]): int(r[2]) for r in conn.execute(sql, args)}


def summary(conn, day: str) -> dict:
    def _c(sql: str, *a) -> int:
        return int(conn.execute(sql, a).fetchone()[0])

    return {
        "snapshot_rows": _c("SELECT COUNT(*) FROM factor_snapshot WHERE snapshot_date=?", day),
        "snapshot_ok": _c(
            "SELECT COUNT(*) FROM factor_snapshot WHERE snapshot_date=? AND status='ok'", day),
        "snapshot_baseline": _c(
            "SELECT COUNT(*) FROM factor_snapshot WHERE snapshot_date=? AND status='baseline'", day),
        "snapshot_no_source": _c(
            "SELECT COUNT(*) FROM factor_snapshot WHERE snapshot_date=? AND status='no_source'", day),
        "snapshot_failed": _c(
            "SELECT COUNT(*) FROM factor_snapshot WHERE snapshot_date=? AND status='failed'", day),
        "snapshot_empty": _c(
            "SELECT COUNT(*) FROM factor_snapshot WHERE snapshot_date=? AND status='empty_source'", day),
        "queue_rows": _c("SELECT COUNT(*) FROM factor_change_queue WHERE detected_date=?", day),
        "queue_pending": _c(
            "SELECT COUNT(*) FROM factor_change_queue WHERE detected_date=? AND status='pending'", day),
        "queue_fetched": _c(
            "SELECT COUNT(*) FROM factor_change_queue WHERE detected_date=? AND status='fetched'", day),
        "queue_no_detail": _c(
            "SELECT COUNT(*) FROM factor_change_queue WHERE detected_date=? AND status='no_detail'", day),
        "detail_rows": _c("SELECT COUNT(*) FROM factor_detail WHERE detected_date=?", day),
        # 登记侧最关心的两个数：有多少条增量已有明细可直接登记，多少条还需补采。
        "t3_with_detail": _c(
            "SELECT COUNT(*) FROM v_t3_daily WHERE 采集日=? AND 明细条数 > 0", day),
        "t3_need_detail": _c(
            "SELECT COUNT(*) FROM v_t3_daily WHERE 采集日=? AND 明细条数 = 0", day),
    }


# ------------------------------------------------- 标量/名单型：变动即明细，就地成行
#
# 设计要点：01–10 这类因子的「明细」不是平台上的独立条目，而是「值从 A 变成 B」
# 这件事本身。采集当日既然已经同时拿到旧值与新值，就应当场落表三，
# 不必再绕一层「pending → fetching → fetched」的状态机（那样只是空转）。
#
# 因此这两个函数的归属是数据层：第一层（snapshot_layer）与第二层（detail_layer）
# 都可以直接调用，不产生层间反向依赖。


def split_roster(text: str) -> set[str]:
    """名单串拆成集合；支持 '|' 与换行分隔，逐项去空白。"""
    if not text:
        return set()
    parts = (text or "").replace("\n", "|").split("|")
    return {p.strip() for p in parts if p.strip()}


def self_change_summary(code: str, short: str, prev_v: str, curr_v: str,
                        change_type: str, kind: str) -> str:
    """生成人可读的变动摘要。

    - 名单型（roster）：拆出「新增 / 退出」项，比原始串可读；
      若集合无实质增删（仅顺序差异）返回空串，表示不构成变动。
    - 标量型（scalar）：直接给「旧值 → 新值」。
    """
    prev_v = (prev_v or "").strip()
    curr_v = (curr_v or "").strip()

    if kind == "roster":
        before, after = split_roster(prev_v), split_roster(curr_v)
        added, removed = sorted(after - before), sorted(before - after)
        bits = []
        if added:
            bits.append("新增：" + "、".join(added[:10])
                        + (f" 等 {len(added)} 项" if len(added) > 10 else ""))
        if removed:
            bits.append("退出：" + "、".join(removed[:10])
                        + (f" 等 {len(removed)} 项" if len(removed) > 10 else ""))
        return f"{short}｜" + "；".join(bits) if bits else ""

    if change_type == CHANGE_CHANGED:
        return f"{short}：{prev_v} → {curr_v}"
    if prev_v and curr_v and prev_v != curr_v:
        return f"{short}：由「{prev_v}」变为「{curr_v}」"
    return f"{short}：{curr_v or prev_v}"


def build_self_detail(queue: dict, summary: str, source_url: str,
                      level: str = "P2") -> dict:
    """把一条本地变动记录组装成表三明细行；无原链或无实质变动返回空 dict。

    返回值自带 queue_id 与 factor_code：第一层生成时可原样交给 _save_self_details，
    第二层生成时也直接满足 put_details 的字段要求。
    """
    if not summary or not (source_url or "").strip():
        return {}
    return {
        "queue_id": queue["queue_id"],
        "factor_code": queue["factor_code"],
        "source": "aiqicha",
        "source_item_id": f"self-{queue['queue_id']}",
        "summary": summary[:300],
        "source_url": source_url,
        "publish_date": queue.get("detected_date") or "",
        "occur_date": queue.get("detected_date") or "",
        "case_no": "",
        "court": "",
        "plaintiff": "",
        "defendant": "",
        "execution_target": "",
        "asset_desc": "",
        "amount": None,
        "level": level,
        "confidence": 80,
        "raw": {
            "prev_value": queue.get("prev_value") or "",
            "curr_value": queue.get("curr_value") or "",
            "change_type": queue.get("change_type") or "",
        },
    }

