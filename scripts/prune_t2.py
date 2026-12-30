# -*- coding: utf-8 -*-
"""清理 T2 异常总表：只保留最近 N 天事件，旧记录先备份到 data/t2_archive_*.json 再删除。

用法：
    python scripts/prune_t2.py --dry-run
    python scripts/prune_t2.py --apply
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from common_cfg import require_base_token, require_table, settings  # noqa: E402


def _cmd():
    node = shutil.which("node") or "node"
    runjs = Path.home() / "AppData/Roaming/npm/node_modules/@larksuite/cli/scripts/run.js"
    return [node, str(runjs)] if runjs.exists() else [shutil.which("lark-cli.cmd") or "lark-cli.cmd"]


def lark(*a):
    p = subprocess.run([*_cmd(), *a], capture_output=True, text=True, encoding="utf-8", errors="replace")
    d = json.loads(p.stdout)
    if not d.get("ok"):
        raise RuntimeError(json.dumps(d.get("error"), ensure_ascii=False)[:300])
    return d


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--days", type=int, default=0, help="保留天数；默认读取 runtime t2_retention_days 或 30")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()
    s = settings(args.config)
    days = args.days or int((s["cfg"].get("t2_retention_days") or 30))
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    base = require_base_token(s)
    t2 = require_table(s, "t2")

    rows, rids, fields = [], [], []
    off = 0
    while True:
        d = lark("base", "+record-list", "--base-token", base, "--table-id", t2,
                 "--as", s["identity"], "--limit", "200", "--offset", str(off), "--format", "json")["data"]
        batch = d.get("data") or []
        if not batch:
            break
        fields = d.get("fields") or fields
        idx = {k: i for i, k in enumerate(fields)}
        for rid, row in zip(d.get("record_id_list") or [], batch):
            rec = {k: row[i] for i, k in enumerate(fields)}
            dt = str(rec.get("事件日期") or "")[:10]
            if dt and dt < cutoff:
                rows.append(rec)
                rids.append(rid)
        if len(batch) < 200:
            break
        off += len(batch)
    print(f"T2 total scanned={off + len(batch)} old(<{cutoff})={len(rows)}")
    if not rows:
        return 0
    if args.dry_run or not args.apply:
        for r in rows[:10]:
            print("  old:", str(r.get("事件日期"))[:10], r.get("企业名称"), r.get("事件二级"))
        print("dry-run: 加 --apply 执行备份+删除")
        return 0

    out = ROOT / "data" / f"t2_archive_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps({"cutoff": cutoff, "fields": fields, "records": rows}, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    print("archived", len(rows), "->", out)
    deleted = 0
    for i in range(0, len(rids), 100):
        chunk = rids[i:i + 100]
        lark("base", "+record-delete", "--base-token", base, "--table-id", t2,
             "--as", s["identity"], "--json", json.dumps({"record_id_list": chunk}), "--yes")
        deleted += len(chunk)
    print("deleted", deleted)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
