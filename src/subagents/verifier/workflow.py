# -*- coding: utf-8 -*-
"""多源核验与触发式补采工作流。

流程：
1. 各源每轮把「主体 × 因子 × 源」的观测值写入 source_observations；
2. 同一源相比上次观测发生变化 → 建 daily_change 核验任务；
3. 同一因子多个源的变化方向不一致（一方 +N、另一方 0 或 -N）→ 建 cross_discrepancy 任务；
4. 任意源出现新事件 → 建 new_event 任务；
5. 核验任务按 routing 矩阵挂出交叉源与触发式补采源，补采/人工核验后 apply_check；
6. 确认（confirmed）→ verified；出现不一致（mismatch）→ conflict，交人工/官方源裁决。
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from src.common.timeutil import now_cst, now_iso

from . import routing

OPEN_STATUSES = ("pending", "conflict", "human_review")
FINAL_STATUSES = ("verified", "dismissed")
CHECK_RESULTS = ("confirmed", "no_data", "mismatch", "error")
TASK_STATUSES = ("pending", "verified", "conflict", "human_review", "dismissed")


def _today(day: str = "") -> str:
    return day or now_cst().strftime("%Y-%m-%d")


def _task_id(entity_name: str, factor_code: str, reason: str, day: str, suffix: str = "") -> str:
    raw = f"{entity_name}|{factor_code}|{reason}|{day}|{suffix}"
    return "vt-" + hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _loads(s: Any, default):
    if isinstance(s, (list, dict)):
        return s
    try:
        return json.loads(s or "")
    except Exception:
        return default


def _num(v: Any) -> float | None:
    if isinstance(v, bool):
        return float(int(v))
    if isinstance(v, (int, float)):
        return float(v)
    try:
        s = str(v).strip()
        if s == "":
            return None
        return float(s)
    except (TypeError, ValueError):
        return None


def _same_value(a: Any, b: Any) -> bool:
    na, nb = _num(a), _num(b)
    if na is not None and nb is not None:
        return na == nb
    return str(a) == str(b)


def _task_dict(row) -> dict:
    d = dict(row)
    for k in ("primary_sources", "cross_sources", "trigger_sources"):
        d[k] = _loads(d.get(k), [])
    d["detail"] = _loads(d.get("detail_json"), {})
    return d


def get_task(conn, task_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM verification_tasks WHERE task_id=?", (task_id,)).fetchone()
    return _task_dict(row) if row else None


def list_tasks(conn, status: str | None = None, entity_name: str | None = None,
               reason: str | None = None, limit: int = 500) -> list[dict]:
    sql = "SELECT * FROM verification_tasks WHERE 1=1"
    args: list[Any] = []
    if status:
        sql += " AND status=?"
        args.append(status)
    if entity_name:
        sql += " AND entity_name=?"
        args.append(entity_name)
    if reason:
        sql += " AND reason=?"
        args.append(reason)
    sql += " ORDER BY created_at DESC, task_id LIMIT ?"
    args.append(int(limit))
    return [_task_dict(r) for r in conn.execute(sql, args).fetchall()]


def create_task(conn, entity_name: str, factor_code: str, reason: str, run_id: str = "",
                day: str = "", detail: dict | None = None, cfg: dict | None = None,
                suffix: str = "", dedupe_open: bool = True) -> str:
    """创建核验任务；同一天同一主体/因子/原因默认去重，返回已有或新建 task_id。"""
    code = routing.normalize_code(factor_code)
    route = routing.route_for(code, cfg)
    day = _today(day)
    if dedupe_open and not suffix:
        row = conn.execute(
            """SELECT task_id FROM verification_tasks
               WHERE entity_name=? AND factor_code=? AND reason=?
                 AND status IN ('pending','conflict','human_review')
                 AND substr(created_at,1,10)=?
               ORDER BY created_at DESC LIMIT 1""",
            (entity_name, code, reason, day),
        ).fetchone()
        if row:
            return row[0]
    task_id = _task_id(entity_name, code, reason, day, suffix)
    exists = conn.execute("SELECT task_id FROM verification_tasks WHERE task_id=?", (task_id,)).fetchone()
    if exists:
        return task_id
    now = now_iso()
    conn.execute(
        """INSERT INTO verification_tasks(
             task_id, run_id, entity_name, factor_code, reason, status, tier,
             primary_sources, cross_sources, trigger_sources, detail_json,
             resolution, created_at, updated_at, resolved_at
           ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            task_id, run_id or "", entity_name, code, reason, "pending", route["tier"],
            json.dumps(route["primary"], ensure_ascii=False),
            json.dumps(route["cross"], ensure_ascii=False),
            json.dumps(route["trigger"], ensure_ascii=False),
            json.dumps({"factor_name": route["name"], **(detail or {})}, ensure_ascii=False),
            "", now, now, "",
        ),
    )
    conn.commit()
    return task_id


def record_observation(conn, entity_name: str, factor_code: str, source: str, value: Any,
                       run_id: str = "", observed_at: str = "", day: str = "",
                       meta: dict | None = None, cfg: dict | None = None) -> dict:
    """记录一次观测；与同源上次观测不同则自动建 daily_change 任务。"""
    code = routing.normalize_code(factor_code)
    prev = conn.execute(
        """SELECT value_num, value_text, observed_at FROM source_observations
           WHERE entity_name=? AND factor_code=? AND source=?
           ORDER BY id DESC LIMIT 1""",
        (entity_name, code, source),
    ).fetchone()
    n = _num(value)
    text = "" if n is not None else str(value if value is not None else "")
    ts = observed_at or now_iso()
    conn.execute(
        """INSERT INTO source_observations(
             run_id, entity_name, factor_code, source, value_num, value_text, observed_at, meta_json
           ) VALUES(?,?,?,?,?,?,?,?)""",
        (run_id or "", entity_name, code, source, n, text, ts,
         json.dumps(meta or {}, ensure_ascii=False)),
    )
    conn.commit()

    baseline = prev is None
    changed = False
    prev_val: Any = None
    delta: float | None = None
    if not baseline:
        prev_val = prev["value_num"] if prev["value_num"] is not None else prev["value_text"]
        cur_val = n if n is not None else text
        changed = not _same_value(prev_val, cur_val)
        if n is not None and prev["value_num"] is not None:
            delta = n - float(prev["value_num"])
    task_id = ""
    if changed:
        task_id = create_task(
            conn, entity_name, code, "daily_change", run_id=run_id, day=day or ts[:10],
            detail={"source": source, "previous": prev_val, "current": n if n is not None else text,
                    "delta": delta, "kind": (meta or {}).get("kind", "observation")},
            cfg=cfg,
        )
    return {
        "changed": changed,
        "baseline": baseline,
        "previous": prev_val,
        "current": n if n is not None else text,
        "delta": delta,
        "task_id": task_id,
    }


def detect_change_discrepancy(conn, entity_name: str, factor_code: str, deltas: dict[str, float],
                              run_id: str = "", day: str = "", cfg: dict | None = None) -> str | None:
    """多源变化方向不一致（有源 +N，另有源 0 或 -N）→ 建 cross_discrepancy 任务。"""
    clean = {str(k): float(v) for k, v in (deltas or {}).items() if _num(v) is not None}
    if len(clean) < 2:
        return None
    ups = [k for k, v in clean.items() if v > 0]
    flat_or_down = [k for k, v in clean.items() if v <= 0]
    if not ups or not flat_or_down:
        return None
    return create_task(
        conn, entity_name, factor_code, "cross_discrepancy", run_id=run_id, day=day,
        detail={"deltas": clean, "up_sources": ups, "not_up_sources": flat_or_down},
        cfg=cfg,
    )


def record_events(conn, events: list[dict], run_id: str = "", day: str = "",
                  cfg: dict | None = None) -> list[dict]:
    """按 主体×因子×源 汇总本轮事件数并记录观测（用于发现事件计数变化）。"""
    grouped: dict[tuple[str, str, str], int] = {}
    for ev in events or []:
        code = ((ev.get("detail") or {}).get("factor_code") or "")
        if not code:
            continue
        key = (ev.get("entity_name") or "", str(code), ev.get("source") or "")
        if not key[0]:
            continue
        grouped[key] = grouped.get(key, 0) + 1
    out = []
    for (entity, code, source), cnt in sorted(grouped.items()):
        out.append(record_observation(
            conn, entity, code, source, cnt, run_id=run_id, day=day,
            meta={"kind": "event_count"}, cfg=cfg,
        ))
    return out


def record_new_events(conn, events: list[dict], run_id: str = "", day: str = "",
                      cfg: dict | None = None) -> list[str]:
    """任一源的新事件建 new_event 任务（每个 norm_key 一条，幂等）。"""
    ids = []
    for ev in events or []:
        code = ((ev.get("detail") or {}).get("factor_code") or "")
        entity = ev.get("entity_name") or ""
        if not code or not entity:
            continue
        nk = ev.get("norm_key") or f"{entity}|{ev.get('source')}|{ev.get('title')}"
        tid = create_task(
            conn, entity, str(code), "new_event", run_id=run_id, day=day,
            detail={
                "norm_key": ev.get("norm_key") or "",
                "source": ev.get("source") or "",
                "title": ev.get("title") or "",
                "occur_date": ev.get("occur_date") or "",
                "case_no": ev.get("case_no") or "",
                "level": ev.get("level") or "",
            },
            cfg=cfg, suffix=nk, dedupe_open=False,
        )
        ids.append(tid)
    return ids


def apply_check(conn, task_id: str, source: str, role: str, result: str,
                value: str = "", note: str = "") -> str:
    """登记一次交叉/官方核验结果并重算任务状态。"""
    if result not in CHECK_RESULTS:
        raise ValueError(f"未知核验结果: {result}")
    if role not in routing.ROLES:
        raise ValueError(f"未知角色: {role}")
    task = get_task(conn, task_id)
    if not task:
        raise KeyError(f"核验任务不存在: {task_id}")
    now = now_iso()
    conn.execute(
        """INSERT INTO verification_checks(task_id, source, role, result, value, note, checked_at)
           VALUES(?,?,?,?,?,?,?)
           ON CONFLICT(task_id, source, role) DO UPDATE SET
             result=excluded.result, value=excluded.value, note=excluded.note,
             checked_at=excluded.checked_at""",
        (task_id, source, role, result, str(value or ""), note or "", now),
    )
    rows = conn.execute(
        "SELECT result FROM verification_checks WHERE task_id=?", (task_id,)
    ).fetchall()
    results = [r[0] for r in rows]
    confirmed = "confirmed" in results
    mismatch = "mismatch" in results
    if mismatch:
        status, resolution = "conflict", "多源结果不一致，待官方源/人工裁决"
    elif confirmed:
        status, resolution = "verified", "交叉源/官方源已确认"
    else:
        status, resolution = "pending", ""
    conn.execute(
        """UPDATE verification_tasks SET status=?, resolution=?, updated_at=?,
             resolved_at=CASE WHEN ? IN ('verified','conflict') THEN ? ELSE resolved_at END
           WHERE task_id=?""",
        (status, resolution, now, status, now, task_id),
    )
    conn.commit()
    return status


def resolve_task(conn, task_id: str, status: str, resolution: str = "") -> dict:
    if status not in TASK_STATUSES:
        raise ValueError(f"未知任务状态: {status}")
    task = get_task(conn, task_id)
    if not task:
        raise KeyError(f"核验任务不存在: {task_id}")
    now = now_iso()
    conn.execute(
        """UPDATE verification_tasks SET status=?, resolution=?, updated_at=?,
             resolved_at=CASE WHEN ? IN ('verified','dismissed') THEN ? ELSE resolved_at END
           WHERE task_id=?""",
        (status, resolution or task.get("resolution") or "", now, status, now, task_id),
    )
    conn.commit()
    return get_task(conn, task_id)


def supplement_plan(conn, status: str = "pending", limit: int = 500) -> dict:
    """按触发源聚合待补采清单：{source: {entities: [...], factors: {entity: [codes]}, tasks: [...]}}。"""
    plan: dict[str, dict] = {}
    for t in list_tasks(conn, status=status, limit=limit):
        for src in t.get("trigger_sources") or []:
            bucket = plan.setdefault(src, {"entities": [], "factors": {}, "tasks": []})
            if t["entity_name"] not in bucket["entities"]:
                bucket["entities"].append(t["entity_name"])
            bucket["factors"].setdefault(t["entity_name"], [])
            if t["factor_code"] not in bucket["factors"][t["entity_name"]]:
                bucket["factors"][t["entity_name"]].append(t["factor_code"])
            bucket["tasks"].append(t["task_id"])
    return plan


def queue_snapshot(conn, day: str = "") -> dict:
    day = _today(day)
    tasks = list_tasks(conn, limit=1000)
    counts: dict[str, int] = {}
    reasons: dict[str, int] = {}
    for t in tasks:
        counts[t["status"]] = counts.get(t["status"], 0) + 1
        reasons[t["reason"]] = reasons.get(t["reason"], 0) + 1
    return {
        "day": day,
        "counts": counts,
        "reasons": reasons,
        "pending": [t for t in tasks if t["status"] in OPEN_STATUSES],
        "supplement": supplement_plan(conn),
    }


def stats(conn) -> dict:
    by_status = {r[0]: r[1] for r in conn.execute(
        "SELECT status, COUNT(*) FROM verification_tasks GROUP BY status").fetchall()}
    by_reason = {r[0]: r[1] for r in conn.execute(
        "SELECT reason, COUNT(*) FROM verification_tasks GROUP BY reason").fetchall()}
    return {"by_status": by_status, "by_reason": by_reason}
