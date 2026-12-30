# -*- coding: utf-8 -*-
"""为其余公司补天眼查司法/经营风险明细，替换 T2 汇总行为逐条事件。"""
from __future__ import annotations

import argparse
import json
import random
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
import sys

if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from common_cfg import require_base_token, require_table, settings

_S = settings()
BASE = require_base_token(_S)
T2 = require_table(_S, "t2")
IDENTITY = _S["identity"]
CDP_URL = _S["cdp_url"]
COVERED = {"开庭公告", "限制高消费", "终本案件", "被执行人", "立案信息", "询价评估", "欠税公告",
           "股权冻结", "股权出质", "严重违法失信", "失信被执行人", "破产案件", "经营异常"}

# 因子编号 → 天眼查明细页事件类型（用于定向补采时只取指定因子的明细）
FACTOR_TYPES = {
    "11": ("经营异常",),
    "12": ("严重违法失信",),
    "14": ("欠税公告",),
    "17": ("立案信息",),
    "18": ("开庭公告",),
    "19": ("法院公告",),
    "20": ("被执行人",),
    "21": ("失信被执行人",),
    "22": ("限制高消费",),
    "23": ("终本案件",),
    "24": ("股权冻结",),
    "25": ("法院公告", "询价评估"),
    "27": ("破产案件",),
    "28": ("股权出质",),
    "16": ("询价评估",),
}


def _norm_codes(s: str) -> list[str]:
    out = []
    for x in (s or "").replace("，", ",").split(","):
        x = x.strip().upper().lstrip("L")
        if x:
            out.append(x.zfill(2))
    return out


def _typ_matches(typ: str, codes: list[str]) -> bool:
    if not codes:
        return True
    for c in codes:
        for k in FACTOR_TYPES.get(c, ()):
            if typ == k or typ.startswith(k):
                return True
    return False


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


def num(s):
    m = re.search(r"[\d,]+(?:\.\d+)?", str(s or ""))
    if not m:
        return None
    try:
        return float(m.group(0).replace(",", ""))
    except Exception:
        return None


def date_of(s):
    m = re.search(r"\d{4}-\d{2}-\d{2}", str(s or ""))
    return m.group(0) if m else ""


def parse_tables(tables, name, code, status, only_factors=None):
    rows = []
    seen = set()
    for t in tables:
        h = t.get("head") or []
        for r in t.get("rows") or []:
            c = r.get("cells") or []
            links = r.get("links") or []
            url = links[0] if links else ""
            if not c:
                continue
            if len(c) < len(h) - 1:
                continue
            if len(c) < len(h):
                c = c + [""] * (len(h) - len(c))
            if len(c) < 12:
                c = c + [""] * (12 - len(c))
            if "股权所在企业" in h or "执行通知书文号" in h:
                typ = "股权冻结"; dt = date_of(c[9] if len(c) > 9 else c[8]); summ = f"被执行人：{c[2]}｜股权所在企业：{c[3]}｜股权数额：{c[4]}｜状态：{c[7]}"; case = c[1]; court = c[5]; amt = None; sev = "P0"
            elif "出质人" in h:
                typ = "股权出质"; dt = date_of(c[7]); summ = f"出质人：{c[2]}｜标的企业：{c[3]}｜质权人：{c[4]}｜出质数额：{c[5]}｜状态：{c[6]}"; case = c[1]; court = ""; amt = None; sev = "P1"
            elif "列入决定机关" in h or "列入严重违法失信" in h:
                typ = "严重违法失信"; dt = date_of(c[1]); summ = f"决定机关：{c[2]}｜原因：{c[3]}"; case = ""; court = c[2]; amt = None; sev = "P0"
            elif "失信被执行人" in h and "疑似申请执行人" in h:
                typ = "失信被执行人"; dt = date_of(c[7]); summ = f"被执行人：{c[2]}｜疑似申请执行人：{c[3]}｜涉案金额：{c[4]}｜法院：{c[5]}"; case = c[1]; court = c[5]; amt = num(c[4]); sev = "P0"
            elif "案件类型" in h and "被申请人" in h:
                typ = "破产案件"; dt = date_of(c[6]); summ = f"申请人：{c[3]}｜被申请人：{c[4]}｜法院：{c[5]}｜类型：{c[2]}"; case = ""; court = c[5]; amt = None; sev = "P0"
            elif "列入原因" in h or "移出原因" in h:
                typ = "经营异常"; dt = date_of(c[1] if len(c) > 1 else ""); summ = f"列入原因：{c[3] if len(c) > 3 else ''}｜决定机关：{c[2] if len(c) > 2 else ''}"; case = ""; court = c[2] if len(c) > 2 else ""; amt = None; sev = "P1"
            elif "开庭时间" in h:
                typ = "开庭公告"; dt = date_of(c[5]); summ = f"{c[2]}｜{c[4]}"; case = c[1]; court = c[4]; amt = None; sev = "P2"
            elif "公告类型" in h:
                typ = f"法院公告（{c[4]}）"; dt = date_of(c[6]); summ = f"{c[2]}｜{c[4]}｜{c[5]}"; case = c[1]; court = c[5]; amt = None; sev = "P2"
            elif "限消令对象" in h:
                typ = "限制高消费"; dt = date_of(c[8] or c[7]); summ = f"申请人：{c[4]}｜法院：{c[6]}"; case = c[1]; court = c[6]; amt = num(c[5]); sev = "P1"
            elif "终本日期" in h:
                typ = "终本案件"; dt = date_of(c[8]); summ = f"未履行 {c[4]}｜执行标的 {c[5]}｜法院 {c[6]}"; case = c[1]; court = c[6]; amt = num(c[4]); sev = "P1"
            elif "执行标的(元)" in h and "被执行人" in h:
                typ = "被执行人"; dt = date_of(c[5]); summ = f"执行标的 {c[3]}｜法院 {c[4]}"; case = c[1]; court = c[4]; amt = num(c[3]); sev = "P1"
            elif "立案日期" in h and "案由" in h and "开庭时间" not in h:
                typ = "立案信息"; dt = date_of(c[5]); summ = f"{c[2]}｜{c[4]}"; case = c[1]; court = c[4]; amt = None; sev = "P2"
            elif "标的物" in h:
                typ = "询价评估"; dt = date_of(c[8]); summ = f"{c[2]}｜{c[6]}｜{c[7]}"; case = c[1]; court = c[7]; amt = None; sev = "P2"
            elif "欠税税种" in h:
                typ = "欠税公告"; dt = date_of(c[5]); summ = f"{c[1]}｜{c[4]}"; case = ""; court = c[4]; amt = num(c[2]); sev = "P1"
            else:
                continue
            if not _typ_matches(typ, only_factors or []):
                continue
            key = f"{typ}|{case}|{dt}|{summ[:50]}"
            if key in seen:
                continue
            seen.add(key)
            rows.append({
                "企业名称": name, "统一社会信用代码": code, "当前存续状态": status,
                "主体类别": ["朗基系"], "与我方关系": ["自有托管"],
                "事件日期": (dt + " 00:00") if dt else "",
                "事件一级": (["税务"] if typ == "欠税公告" else ["信用"] if typ in ("严重违法失信", "经营异常") else ["担保抵押"] if typ == "股权出质" else ["破产"] if typ == "破产案件" else ["司法执行"]), "事件二级": typ,
                "事件摘要": summ, "案号/文号": case, "法院/机关": court,
                "涉及金额": amt, "严重度": [sev],
                "对我方影响": "税收优先权/受偿顺序可能受影响" if typ == "欠税公告" else "偿债能力/查封顺位可能受影响",
                "建议动作": "核实欠税金额与发生时间" if typ == "欠税公告" else "核实案号、金额与查封顺位",
                "原文链接": url, "处置状态": ["待确认"], "备注": "天眼查明细页",
                "置信度": 75,
                "被告/被申请人": name if typ in ("被执行人", "终本案件", "失信被执行人", "限制高消费") else "",
                "执行标的": (f"{amt:,.2f} 元" if amt is not None else ""),
                "涉及人员": "", "是否最新公开": "是" if dt and dt >= time.strftime("%Y-%m-%d", time.localtime(time.time() - 7*86400)) else "否",
            })
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--entities", default="", help="只补采这些公司（逗号分隔）；空=全部")
    ap.add_argument("--factors", default="", help="只解析/替换这些因子编号（逗号分隔，如 20,24,28）；空=全部类型")
    args = ap.parse_args()
    only_entities = {x.strip() for x in (args.entities or "").replace("，", ",").split(",") if x.strip()}
    only_factors = _norm_codes(args.factors)
    raw = json.loads((ROOT / "data/coverage_raw.json").read_text(encoding="utf-8"))
    ents = json.loads((ROOT / "data/entities.json").read_text(encoding="utf-8"))
    if only_entities:
        ents = [e for e in ents if e.get("name") in only_entities]
    pw = sync_playwright().start()
    b = pw.chromium.connect_over_cdp(CDP_URL)
    ctx = b.contexts[0]
    page = ctx.new_page()
    n = 0
    for e in ents:
        name = e["name"]
        if name == "四川朗鸿房地产开发有限公司":
            continue
        rec = raw.get(name) or {}
        base_url = (rec.get("tyc") or {}).get("url")
        if not base_url:
            continue
        code = (rec.get("tyc_basic") or {}).get("credit_code") or e.get("credit_code") or ""
        status = (rec.get("aiqicha") or {}).get("status") or ""
        tables = []
        try:
            for suffix in ("/sifa", "/jingxian"):
                page.goto(base_url + suffix, timeout=30000, wait_until="domcontentloaded")
                page.wait_for_timeout(4000)
                tables += page.evaluate("""() => {
                  const ts=[...document.querySelectorAll('table')];
                  return ts.map(t=>{
                    const trs=[...t.querySelectorAll('tr')];
                    const head=trs[0]?[...trs[0].cells].map(c=>(c.innerText||'').replace(/\\s+/g,' ').trim()):[];
                    const rows=trs.slice(1).map(tr=>({cells:[...tr.cells].map(c=>(c.innerText||'').replace(/\\s+/g,' ').trim()),links:[...tr.querySelectorAll('a')].map(a=>a.href)}));
                    return {head, rows};
                  });
                }""")
                time.sleep(random.uniform(6, 9))
        except Exception as ex:  # noqa: BLE001
            print("ERR", name, str(ex)[:120], flush=True)
            continue
        print("parsing", name, "tables", len(tables), flush=True)
        details = parse_tables(tables, name, code, status, only_factors=only_factors)
        # delete existing summary rows for covered types（定向补采时只替换本次因子对应的类型）
        flt = json.dumps({"logic": "and", "conditions": [["企业名称", "==", name]]}, ensure_ascii=False)
        r = lark("base", "+record-list", "--base-token", BASE, "--table-id", T2, "--as", IDENTITY, "--filter-json", flt, "--limit", "200", "--format", "json")
        data = r["data"]; f = data["fields"]; idx = {k: i for i, k in enumerate(f)}
        del_ids = []
        for rid, row in zip(data["record_id_list"], data["data"]):
            typ = row[idx.get("事件二级", -1)] if "事件二级" in idx else None
            if typ in COVERED and _typ_matches(typ, only_factors):
                del_ids.append(rid)
        if details and del_ids:
            lark("base", "+record-delete", "--base-token", BASE, "--table-id", T2, "--as", IDENTITY, "--json", json.dumps({"record_id_list": del_ids}), "--yes")
        if details:
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fp:
                json.dump({"create_records": details}, fp, ensure_ascii=False); tmp = fp.name
            try:
                res = lark("base", "+record-batch-create", "--base-token", BASE, "--table-id", T2, "--as", IDENTITY, "--json", f"@{tmp}")
                print(name, "details", len(res["data"]["record_id_list"]), "deleted", len(del_ids), flush=True)
            finally:
                Path(tmp).unlink(missing_ok=True)
        else:
            print(name, "no details", "deleted", len(del_ids), flush=True)
        n += 1
    page.close(); b.close(); pw.stop()
    print("ALL DONE", n, flush=True)


if __name__ == "__main__":
    main()
