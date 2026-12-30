# -*- coding: utf-8 -*-
"""一次性迁移：24 股权冻结 aqc_factor_items 旧哈希主键 -> stockFreezeKey 主键 + 回填真实 summary。

什么时候要跑：
- 2026-12-30 修复 24 号字段映射后，_item_key 优先取 stockFreezeKey（防冻结/解冻状态变化
  导致哈希漂移误判新增）。若本机库里的 24 号存量行仍是「整条 JSON sha1[:16]」主键，
  直接采集会把它们当成新 key，全部判为 list_add 伪新增（本机当时 21 条）。
- 合并本分支后先跑一次本脚本（默认 dry-run，加 --apply 才写库）；库已是新主键或
  没有 24 号存量行时命中 0 条，直接跳过，可安全重复执行。

做法：
- 对 aqc_factor_items 里所有有 24 号行的主体，按其 aqc_snapshot.pid 重抓
  /details/stockFreezeAjax，用旧哈希定位旧行，原地改主键并回填 _item_summary 真实摘要。

用法：
    python -X utf8 scripts/migrate_24_stockfreeze_keys.py            # dry-run（只打印，不写库）
    python -X utf8 scripts/migrate_24_stockfreeze_keys.py --apply    # 执行迁移
"""
from __future__ import annotations

import hashlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from src.common import db as dbm  # noqa: E402
from src.common.runtime import load_config  # noqa: E402
from src.subagents.collector import aiqicha_adapter as aqc  # noqa: E402


def legacy_key(item: dict) -> str:
    """旧 _item_key 口径：整条 JSON 排序序列化后的 sha1 前 16 位。"""
    return hashlib.sha1(json.dumps(item, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def fetch_freeze_list(sess, pid: str) -> list[dict]:
    """与 aiqicha_adapter.collect 的 24 号抓取口径一致：先 page=1，不足 total 时翻页。"""
    d = aqc._fetch_compdata(sess, "/details/stockFreezeAjax", pid, params={"page": 1}, need_sign=False)
    data = d["data"] if isinstance(d["data"], dict) else {}
    total = int(data.get("total") or 0)
    items = [x for x in (data.get("list") or []) if isinstance(x, dict)]
    if len(items) < min(total, 50):
        full = aqc.fetch_module_pages(sess, pid, "/details/stockFreezeAjax", need_sign=False, max_pages=5)
        if full:
            items = full
    return items


def main() -> int:
    apply = "--apply" in sys.argv
    cfg = load_config()
    conn = dbm.connect(cfg["db_path"])
    legacy_cnt = conn.execute(
        "SELECT COUNT(*) FROM aqc_factor_items WHERE factor_code='24' AND length(item_key)=16"
    ).fetchone()[0]
    if legacy_cnt == 0:
        print("OK: 24 号没有 16 位旧哈希主键的行，无需迁移（幂等）")
        conn.close()
        return 0

    cdp_url = (cfg.get("sources") or {}).get("cdp_url") or "http://127.0.0.1:9222"
    sess = aqc.make_session(cfg, cdp_url=cdp_url)
    if sess is None:
        print("ERROR: make_session 返回 None（爱企查 Cookie 为空/已失效），无法抓取")
        return 1

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    sub = aqc._sub_interval(cfg)
    rows = conn.execute(
        "SELECT entity_name, COUNT(*) FROM aqc_factor_items WHERE factor_code='24' GROUP BY entity_name"
    ).fetchall()
    targets = [(r[0], r[1]) for r in rows]
    print(f"目标主体 {len(targets)} 家，库存 24 号行 {sum(n for _, n in targets)} 条；apply={apply}")

    stats = {"hit": 0, "miss": 0, "updated": 0, "conflict": 0}
    unmatched: list[tuple[str, str]] = []
    for name, _cnt in targets:
        pid_row = conn.execute("SELECT pid FROM aqc_snapshot WHERE entity_name=?", (name,)).fetchone()
        pid = (pid_row[0] if pid_row else "") or ""
        if not pid:
            print(f"[SKIP] {name}: 无 pid")
            continue
        try:
            items = fetch_freeze_list(sess, pid)
        except Exception as e:  # noqa: BLE001
            print(f"[ERR] {name}: 抓取失败 {e}")
            continue
        if sub:
            time.sleep(sub)
        print(f"[{name}] 列表 {len(items)} 条")
        for it in items:
            lk = legacy_key(it)
            nk = aqc._item_key("24", it)
            sm = aqc._item_summary("24", it)
            old = conn.execute(
                "SELECT item_key, summary FROM aqc_factor_items WHERE entity_name=? AND factor_code='24' AND item_key=?",
                (name, lk),
            ).fetchone()
            if old is None:
                stats["miss"] += 1
                unmatched.append((name, lk))
                print(f"   MISS legacy={lk} new={nk} summary={sm[:40]}")
                continue
            stats["hit"] += 1
            dup = conn.execute(
                "SELECT 1 FROM aqc_factor_items WHERE entity_name=? AND factor_code='24' AND item_key=?",
                (name, nk),
            ).fetchone()
            print(f"   HIT legacy={lk} -> new={nk} | {sm[:60]}")
            if not apply:
                continue
            if dup is not None and nk != lk:
                # 新主键行已存在（不应出现）：删旧行，刷新新行摘要
                conn.execute(
                    "DELETE FROM aqc_factor_items WHERE entity_name=? AND factor_code='24' AND item_key=?",
                    (name, lk),
                )
                conn.execute(
                    "UPDATE aqc_factor_items SET summary=?, is_active=1, updated_at=? WHERE entity_name=? AND factor_code='24' AND item_key=?",
                    (sm, now, name, nk),
                )
                stats["conflict"] += 1
            else:
                conn.execute(
                    "UPDATE aqc_factor_items SET item_key=?, summary=?, is_active=1, updated_at=? WHERE entity_name=? AND factor_code='24' AND item_key=?",
                    (nk, sm, now, name, lk),
                )
                stats["updated"] += 1

    if apply:
        conn.commit()
    left = conn.execute(
        "SELECT COUNT(*) FROM aqc_factor_items WHERE factor_code='24' AND length(item_key)=16"
    ).fetchone()[0]
    empty = conn.execute(
        "SELECT COUNT(*) FROM aqc_factor_items WHERE factor_code='24' AND is_active=1 AND COALESCE(summary,'')=''"
    ).fetchone()[0]
    total24 = conn.execute("SELECT COUNT(*) FROM aqc_factor_items WHERE factor_code='24'").fetchone()[0]
    print("RESULT " + json.dumps({
        "apply": apply, "stats": stats, "unmatched": unmatched,
        "rows_24_total": int(total24), "legacy_len16_left": int(left), "active_empty_summary": int(empty),
    }, ensure_ascii=False))
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
