# -*- coding: utf-8 -*-
"""把 tyc_basic（天眼查详情页）写入 T5 基础信息。"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import argparse

from common_cfg import require_base_token, require_table, settings

IDENTITY = "user"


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


def first_num(s):
    m = re.search(r"[\d,]+(?:\.\d+)?", str(s or ""))
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except Exception:
        return None


def main():
    global IDENTITY
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    args = ap.parse_args()
    s = settings(args.config)
    IDENTITY = s["identity"]
    BASE = require_base_token(s)
    T5 = require_table(s, "t5")
    raw = json.loads(s["raw_path"].read_text(encoding="utf-8"))
    r = lark("base", "+record-list", "--base-token", BASE, "--table-id", T5, "--as", IDENTITY,
             "--limit", "200", "--format", "json")
    d = r["data"]; fields = d["fields"]; rows = d["data"]; rids = d["record_id_list"]
    idx = {k: i for i, k in enumerate(fields)}
    upd = {}
    for rid, row in zip(rids, rows):
        name = row[idx["企业名称"]]
        b = (raw.get(name) or {}).get("tyc_basic") or {}
        if b.get("error"):
            continue
        sh = b.get("shareholders") or []
        cap = None
        if sh:
            nums = [first_num(x.get("capital")) for x in sh]
            nums = [x for x in nums if x is not None]
            if nums:
                cap = sum(nums)
        main_sh = "；".join(
            f"{x.get('name','')}({x.get('ratio','')})" for x in sh[:3] if x.get("name")
        )[:200]
        u = {
            "统一社会信用代码": b.get("credit_code") or "",
            "法定代表人": b.get("legal_person") or "",
            "经营状态": b.get("status") or "",
            "企业类型": b.get("ent_type") or "",
            "注册地址": b.get("address") or "",
            "经营范围": b.get("scope") or "",
            "股东数量": int(b.get("shareholder_count") or len(sh) or 0),
            "主要股东": main_sh,
            "备注": "来源：天眼查详情页；实缴待补",
        }
        if b.get("reg_capital") is not None:
            u["注册资本（万元）"] = float(b["reg_capital"])
        if b.get("found_date"):
            u["成立日期"] = f"{b['found_date']} 00:00"
        if cap is not None:
            u["认缴出资（万元）"] = cap
        upd[rid] = u
    for i in range(0, len(upd), 50):
        chunk = dict(list(upd.items())[i:i + 50])
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"update_records": chunk}, f, ensure_ascii=False)
            tmp = f.name
        try:
            lark("base", "+record-batch-update", "--base-token", BASE, "--table-id", T5,
                 "--as", IDENTITY, "--json", f"@{tmp}")
        finally:
            Path(tmp).unlink(missing_ok=True)
    print("T5 updated", len(upd))


if __name__ == "__main__":
    main()
