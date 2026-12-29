# -*- coding: utf-8 -*-
"""司法拍卖爬虫库（ali_assets.db）只读适配器。

读取 announcements：title / court_name / start_price / appraised_price /
auction_start / url / extracted_json(itemId)。
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date, timedelta
from pathlib import Path

from .base import CollectResult, RawItem


def collect(db_path: str, since_days: int = 400) -> CollectResult:
    p = Path(db_path)
    if not p.exists():
        return CollectResult("auction", [], "failed", f"db not found: {p}")
    cutoff = date.today() - timedelta(days=since_days)
    items: list[RawItem] = []
    err = ""
    try:
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        rows = conn.execute(
            "SELECT url, title, court_name, start_price, appraised_price, auction_start, extracted_json "
            "FROM announcements"
        ).fetchall()
        for url, title, court, sp, ap, ast, ext in rows:
            title = title or ""
            if not title:
                continue
            ad = str(ast or "")[:10]
            try:
                d = date.fromisoformat(ad)
                if d < cutoff:
                    continue
            except Exception:
                pass
            item_id = ""
            appraised = None
            try:
                e = json.loads(ext or "{}")
                item_id = str(e.get("itemId") or "")
                appraised = e.get("appraised_price")
            except Exception:
                pass
            if not item_id:
                item_id = hashlib.sha1((url or title).encode("utf-8")).hexdigest()[:16]
            items.append(
                RawItem(
                    source="auction",
                    source_id=item_id,
                    title=title,
                    occur_date=ad,
                    url=url or "",
                    amount=float(sp) if sp is not None else None,
                    court=court or "",
                    raw_text=title,
                    extra={
                        "appraised_price": ap if ap is not None else appraised,
                        "platform": "ali",
                    },
                )
            )
        conn.close()
    except Exception as e:  # noqa: BLE001
        err = str(e)
    status = "ok" if not err else "failed"
    return CollectResult("auction", items, status, err)
