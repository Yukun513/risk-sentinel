# -*- coding: utf-8 -*-
"""把 T3 今日「有新增」事件同步到 T2 行动树（去重）。"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from datetime import date, datetime
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from common_cfg import settings, require_base_token, require_table

_S = settings()
BASE = require_base_token(_S)
T2 = require_table(_S, "t2")
T3 = require_table(_S, "t3")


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


def all_rows(tid):
    out = []
    for off in range(0, 5000, 200):
        r = lark("base", "+record-list", "--base-token", BASE, "--table-id", tid, "--as", "user",
                 "--limit", "200", "--offset", str(off), "--format", "json")
        d = r["data"]; f = d["fields"]; idx = {k: i for i, k in enumerate(f)}
        if not d["data"]:
            break
        for row in d["data"]:
            out.append({k: row[i] for k, i in idx.items()})
        if len(d["data"]) < 200:
            break
    return out


def main():
    today = date.today().isoformat()
    t3 = [r for r in all_rows(T3) if str(r.get("日期") or "")[:10] == today and "有新增" in (r.get("今日状态") or [])]
    if not t3:
        print("no new T3 events today")
        return
    t2 = all_rows(T2)
    seen = {(r.get("企业名称"), r.get("事件二级"), str(r.get("事件摘要") or "")[:40]) for r in t2}
    rows = []
    for r in t3:
        key = (r.get("企业名称"), r.get("事件二级"), str(r.get("事件摘要") or "")[:40])
        if key in seen:
            continue
        seen.add(key)
        rows.append({
            "企业名称": r.get("企业名称"), "统一社会信用代码": r.get("统一社会信用代码") or "",
            "主体类别": ["朗基系"], "与我方关系": ["自有托管"],
            "事件日期": r.get("新增日期") or r.get("日期"),
            "事件一级": r.get("事件一级") or ["其他"], "事件二级": r.get("事件二级") or "",
            "事件摘要": r.get("事件摘要") or "", "变动前": r.get("变动前") or "",
            "变动后": r.get("变动后") or "", "严重度": r.get("严重度") or ["P2"],
            "对我方影响": r.get("对我方影响") or "", "建议动作": r.get("建议动作") or "",
            "法院/机关": r.get("法院/机关") or "", "原告/申请人": r.get("原告/申请人") or "",
            "被告/被申请人": r.get("被告/被申请人") or "", "执行标的": r.get("执行标的") or "",
            "原文链接": r.get("原文链接") or "", "处置状态": ["待确认"], "复核状态": ["待复核"],
            "备注": "每日新增自动同步",
        })
    if not rows:
        print("all already in T2")
        return
    for i in range(0, len(rows), 200):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"create_records": rows[i:i + 200]}, f, ensure_ascii=False); tmp = f.name
        try:
            res = lark("base", "+record-batch-create", "--base-token", BASE, "--table-id", T2, "--as", "user", "--json", f"@{tmp}")
            print("T2 synced", len(res["data"]["record_id_list"]))
        finally:
            Path(tmp).unlink(missing_ok=True)


if __name__ == "__main__":
    main()
