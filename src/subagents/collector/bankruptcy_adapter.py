# -*- coding: utf-8 -*-
"""破产信息网爬虫库（bankruptcy.db）只读适配器。

读取：
  pending_rows.announcement_json -> title / publish_date / announcement_type / court / url
  processed_announcements         -> 兜底（无标题）
不写源库、不触发采集。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

from .base import CollectResult, RawItem


def _parse_date(s: str) -> date | None:
    if not s:
        return None
    try:
        return date.fromisoformat(str(s)[:10])
    except Exception:
        return None


def collect(db_path: str, since_days: int = 400) -> CollectResult:
    p = Path(db_path)
    if not p.exists():
        return CollectResult("bankruptcy", [], "failed", f"db not found: {p}")
    cutoff = date.today() - timedelta(days=since_days)
    items: list[RawItem] = []
    err = ""
    try:
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        rows = conn.execute(
            "SELECT announcement_id, announcement_json FROM pending_rows"
        ).fetchall()
        seen = set()
        for aid, aj in rows:
            if not aj:
                continue
            try:
                d = json.loads(aj)
            except Exception:
                continue
            title = d.get("title") or ""
            pd = _parse_date(d.get("publish_date", ""))
            if pd and pd < cutoff:
                continue
            sid = str(aid or d.get("id") or "")
            if not sid or sid in seen:
                continue
            seen.add(sid)
            items.append(
                RawItem(
                    source="bankruptcy",
                    source_id=sid,
                    title=title,
                    occur_date=(pd.isoformat() if pd else ""),
                    url=d.get("url") or "",
                    court=d.get("court") or "",
                    case_no=d.get("case_no") or "",
                    raw_text=title,
                    extra={"announcement_type": d.get("announcement_type") or ""},
                )
            )
        # 兜底：processed 里有、pending 里没有的，只保留 id/案号/日期（无标题无法匹配，仅计数）
        conn.close()
    except Exception as e:  # noqa: BLE001
        err = str(e)
    status = "ok" if not err else "failed"
    return CollectResult("bankruptcy", items, status, err)
