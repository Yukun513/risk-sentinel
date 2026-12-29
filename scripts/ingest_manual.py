# -*- coding: utf-8 -*-
"""人工核验回灌：读取 data/manual/inbox 下的 JSON/CSV，写入 T2 并登记核验结果。

支持字段（中文或英文列名均可）：
    企业名称/entity、因子编号/code、事件二级/factor、事件日期/date、事件摘要/summary、
    案号/文号/case_no、法院/机关/court、严重度/level、来源/source（manual_zxgk 等）、
    原文链接/url、核验结果/result（confirmed/mismatch/no_data，默认 confirmed）、task_id

用法：
    python scripts/ingest_manual.py --file data/manual/inbox/20261229.json
    python scripts/ingest_manual.py --inbox data/manual/inbox
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from common_cfg import require_base_token, require_table, settings  # noqa: E402
from src.common import db as dbm  # noqa: E402
from src.subagents.normalizer.factors import FACTORS, parse_factor  # noqa: E402
from src.subagents.verifier import routing as verifier_routing  # noqa: E402
from src.subagents.verifier import workflow as verifier_workflow  # noqa: E402

ALIASES = {
    "entity": ("企业名称", "entity", "entity_name", "name", "公司名称"),
    "code": ("因子编号", "code", "factor_code", "因子"),
    "factor": ("事件二级", "factor", "二级", "factor_name"),
    "date": ("事件日期", "date", "occur_date", "日期"),
    "summary": ("事件摘要", "summary", "摘要", "title"),
    "case_no": ("案号/文号", "案号", "case_no", "文号"),
    "court": ("法院/机关", "法院", "court", "机关"),
    "level": ("严重度", "level", "等级"),
    "source": ("来源", "source"),
    "url": ("原文链接", "url", "链接"),
    "result": ("核验结果", "result"),
    "task_id": ("task_id", "任务ID", "任务id"),
}
MANUAL_SOURCES = {
    "manual_zxgk", "manual_credit", "manual_gsxt",
    "manual_wenshu", "manual_zhongdeng", "manual_other",
}


def _get(d: dict, key: str) -> str:
    for k in ALIASES[key]:
        if k in d and d[k] not in (None, ""):
            v = d[k]
            if isinstance(v, list):
                return str(v[0]) if v else ""
            return str(v).strip()
    return ""


def parse_records(path: Path) -> list[dict]:
    if path.suffix.lower() == ".json":
        d = json.loads(path.read_text(encoding="utf-8"))
        recs = d.get("records") if isinstance(d, dict) else d
        return [dict(x) for x in (recs or [])]
    if path.suffix.lower() in (".csv", ".txt"):
        with path.open("r", encoding="utf-8-sig", newline="") as f:
            return [dict(row) for row in csv.DictReader(f)]
    return []


def resolve_factor(rec: dict):
    code = _get(rec, "code").upper().lstrip("L")
    if code:
        try:
            code = code.zfill(2)
            if code in FACTORS:
                return FACTORS[code]
        except Exception:
            pass
    f = parse_factor(_get(rec, "factor"))
    return f


def build_t2_row(rec: dict, ent: dict | None = None) -> dict | None:
    f = resolve_factor(rec)
    name = _get(rec, "entity")
    if not f or not name:
        return None
    source = _get(rec, "source") or "manual_other"
    date = _get(rec, "date")
    level = _get(rec, "level").upper()
    if level not in ("P0", "P1", "P2", "P3"):
        level = f.level
    ent = ent or {}
    return {
        "企业名称": name,
        "统一社会信用代码": ent.get("credit_code") or "",
        "当前存续状态": ent.get("open_status") or "",
        "主体类别": ent.get("category") or ["朗基系"],
        "与我方关系": ent.get("relation") or ["自有托管"],
        "事件日期": (date + " 00:00") if date and len(date) == 10 else date,
        "事件一级": [f.category if f.category in ("破产", "股权变更", "司法执行", "主体资格", "税务", "信用", "担保抵押", "其他") else "其他"],
        "事件二级": f.name,
        "事件摘要": _get(rec, "summary")[:500],
        "案号/文号": _get(rec, "case_no"),
        "法院/机关": _get(rec, "court"),
        "严重度": [level],
        "对我方影响": f.impact,
        "建议动作": f.action,
        "原文链接": _get(rec, "url"),
        "处置状态": ["待确认"],
        "备注": f"人工核验：{source}",
        "_factor_code": f.code,
        "_source": source,
        "_result": _get(rec, "result") or "confirmed",
        "_task_id": _get(rec, "task_id"),
    }


def _lark_cmd() -> list[str]:
    node = shutil.which("node") or "node"
    runjs = Path.home() / "AppData/Roaming/npm/node_modules/@larksuite/cli/scripts/run.js"
    return [node, str(runjs)] if runjs.exists() else [shutil.which("lark-cli.cmd") or "lark-cli.cmd"]


def lark(*a):
    p = subprocess.run([*_lark_cmd(), *a], capture_output=True, text=True, encoding="utf-8", errors="replace")
    d = json.loads(p.stdout)
    if not d.get("ok"):
        raise RuntimeError(json.dumps(d.get("error"), ensure_ascii=False)[:300])
    return d


def existing_keys(base: str, t2: str, identity: str) -> dict[str, set]:
    existing: dict[str, set] = {}
    for i in range(0, 5000, 200):
        r = lark("base", "+record-list", "--base-token", base, "--table-id", t2,
                 "--as", identity, "--limit", "200", "--offset", str(i), "--format", "json")
        data = r["data"]; f = data["fields"]; idx = {k: j for j, k in enumerate(f)}
        if not data["data"]:
            break
        for row in data["data"]:
            name = row[idx.get("企业名称", 0)]
            existing.setdefault(name, set()).add((
                row[idx.get("事件二级", 0)],
                str(row[idx.get("案号/文号")] or ""),
                str(row[idx.get("事件日期")] or "")[:10],
            ))
        if len(data["data"]) < 200:
            break
    return existing


def apply_manual_checks(conn, rows: list[dict]) -> int:
    n = 0
    for row in rows:
        ent = row["企业名称"]; code = row["_factor_code"]; source = row["_source"]
        result = row["_result"] if row["_result"] in verifier_workflow.CHECK_RESULTS else "confirmed"
        task_id = row.get("_task_id") or ""
        if not task_id:
            tasks = verifier_workflow.list_tasks(conn, entity_name=ent, limit=100)
            cand = [t for t in tasks if t["factor_code"] == code and t["status"] in ("pending", "conflict", "human_review")]
            task_id = cand[0]["task_id"] if cand else ""
        if not task_id:
            continue
        try:
            route = verifier_routing.route_for(code)
            role = "cross" if source in route["cross"] else "trigger"
            verifier_workflow.apply_check(conn, task_id, source, role, result,
                                          value=_get(row, "summary")[:100],
                                          note=f"人工核验回灌 {time.strftime('%Y-%m-%d')}")
            n += 1
        except Exception as e:  # noqa: BLE001
            print("apply check skip", task_id, str(e)[:100])
    return n


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--inbox", default=str(ROOT / "data" / "manual" / "inbox"))
    ap.add_argument("--file", default="", help="指定单个 JSON/CSV 文件；空=扫描 inbox 下全部")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    s = settings(args.config)
    files = [Path(args.file)] if args.file else sorted(
        p for p in Path(args.inbox).glob("*") if p.suffix.lower() in (".json", ".csv", ".txt")
    )
    if not files:
        print(f"ingest_manual: inbox 无文件 ({args.inbox})")
        return 0
    raw_records = []
    for p in files:
        try:
            raw_records.extend(parse_records(p))
        except Exception as e:  # noqa: BLE001
            print(f"parse skip {p}: {e}")
    ents = {}
    try:
        for e in json.loads(Path(s["watchlist_path"]).read_text(encoding="utf-8")):
            ents[e.get("name")] = e
    except Exception:
        pass
    rows = [r for r in (build_t2_row(rec, ents.get(_get(rec, "entity"))) for rec in raw_records) if r]
    if not rows:
        print(f"ingest_manual: 无有效记录（原始 {len(raw_records)} 条）")
        return 0
    print(f"ingest_manual: files={len(files)} raw={len(raw_records)} valid={len(rows)}")
    if args.dry_run:
        for r in rows[:10]:
            print(f"  {r['企业名称']} | {r['事件二级']} | {r['事件日期'][:10]} | {r['_source']} | {r['_result']}")
        return 0
    base = require_base_token(s)
    t2 = require_table(s, "t2")
    existing = existing_keys(base, t2, s["identity"])
    new_rows = []
    for r in rows:
        k = (r["企业名称"], r["事件二级"], r["案号/文号"], r["事件日期"][:10])
        keys = existing.setdefault(r["企业名称"], set())
        if k in keys:
            continue
        keys.add(k)
        clean = {kk: vv for kk, vv in r.items() if not kk.startswith("_")}
        new_rows.append(clean)
    for i in range(0, len(new_rows), 200):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"create_records": new_rows[i:i + 200]}, f, ensure_ascii=False); tmp = f.name
        try:
            res = lark("base", "+record-batch-create", "--base-token", base, "--table-id", t2,
                       "--as", s["identity"], "--json", f"@{tmp}")
            print("created", len(res["data"]["record_id_list"]))
        finally:
            Path(tmp).unlink(missing_ok=True)
    conn = dbm.connect(s["db_path"])
    try:
        n = apply_manual_checks(conn, rows)
        print(f"verification checks applied: {n}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
