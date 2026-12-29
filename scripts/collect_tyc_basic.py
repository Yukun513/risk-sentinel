# -*- coding: utf-8 -*-
"""补采天眼查详情页基础信息 + 股东及出资，写入 coverage_raw[name]['tyc_basic']。"""
from __future__ import annotations

import argparse
import json
import random
import re
import time
import urllib.parse
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
RAW = None

import sys
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from common_cfg import settings


ROLE = {"受益所有人", "实际控制人", "控股股东", "法定代表人", "大股东", "最终受益人", "疑似实际控制人"}


def clean_sh_name(x):
    toks = [t for t in (x or "").split() if t]
    comp = [t for t in toks if any(k in t for k in ("公司", "企业", "合伙"))]
    if comp:
        return max(comp, key=len)
    names = [t for t in toks if len(t) in (2, 3, 4) and all("\u4e00" <= ch <= "\u9fff" for ch in t) and t not in ROLE and "天眼" not in t and "风险" not in t]
    if names:
        return max(names, key=len)
    return toks[0] if toks else ""


def parse_basic(text: str) -> dict:
    out = {}
    m = re.search(r"统一社会信用代码[：:]\s*([0-9A-Z]{18})", text)
    if m: out["credit_code"] = m.group(1)
    m = re.search(r"法定代表人[：:]\s*([^\n|]{1,20})", text)
    if m: out["legal_person"] = m.group(1).strip()
    m = re.search(r"注册资本[：:]\s*([\d,\.]+)万", text)
    if m: out["reg_capital"] = float(m.group(1).replace(",", ""))
    m = re.search(r"成立日期[：:]\s*(\d{4}-\d{2}-\d{2})", text)
    if m: out["found_date"] = m.group(1)
    m = re.search(r"登记状态\s+(\S+)", text)
    if m: out["status"] = m.group(1)
    m = re.search(r"企业类型\s+([^\n]+?)\s+国标行业", text)
    if m: out["ent_type"] = m.group(1).strip()
    m = re.search(r"注册地址\s+([^\n]+?)(?:附近公司|$)", text)
    if m: out["address"] = m.group(1).strip()
    m = re.search(r"经营范围\s+([^\n]+)", text)
    if m: out["scope"] = m.group(1).strip()[:500]
    m = re.search(r"股东信息\s*(\d+)", text)
    if m: out["shareholder_count"] = int(m.group(1))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true")
    ap.add_argument("--config", default=None)
    ap.add_argument("--cdp", default=None)
    ap.add_argument("--entities", default="", help="只补采这些公司（逗号分隔）；空=全部")
    args = ap.parse_args()
    only_entities = {x.strip() for x in (args.entities or "").replace("，", ",").split(",") if x.strip()}
    st = settings(args.config)
    raw_path = st["raw_path"]
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    pw = sync_playwright().start()
    b = pw.chromium.connect_over_cdp(args.cdp or st["cdp_url"])
    ctx = b.contexts[0]
    page = ctx.new_page()
    n = 0
    for name, rec in raw.items():
        if only_entities and name not in only_entities:
            continue
        if rec.get("tyc_basic") and not args.refresh:
            continue
        try:
            q = urllib.parse.quote(name)
            page.goto(f"https://www.tianyancha.com/search?key={q}", timeout=30000, wait_until="domcontentloaded")
            page.wait_for_timeout(2200)
            links = page.eval_on_selector_all("a", "els=>els.map(e=>({t:(e.innerText||'').trim(),h:e.href})).filter(x=>x.h.includes('/company/') && x.t.includes(arguments[0]))".replace("arguments[0]", json.dumps(name)))
            href = None
            for l in links:
                if l["t"].strip() == name:
                    href = l["h"]; break
            if not href and links:
                href = links[0]["h"]
            if not href:
                rec["tyc_basic"] = {"error": "not_found"}
            else:
                page.goto(href, timeout=30000, wait_until="domcontentloaded")
                page.wait_for_timeout(2800)
                text = page.inner_text("body")
                basic = parse_basic(text)
                basic["url"] = href
                # shareholder table
                sh = []
                try:
                    rows = page.evaluate(
                        """() => {
                          const tables=[...document.querySelectorAll('table')];
                          const t=tables.find(x=>(x.innerText||'').includes('股东名称') && (x.innerText||'').includes('持股比例'));
                          if(!t) return [];
                          return [...t.querySelectorAll('tr')].slice(1).map(tr=>[...tr.cells].map(td=>(td.innerText||'').replace(/\\s+/g,' ').trim()));
                        }"""
                    )
                    for r in rows[:10]:
                        if len(r) >= 4:
                            sh.append({"name": clean_sh_name(r[1]), "ratio": r[2], "capital": r[3]})
                except Exception:
                    pass
                basic["shareholders"] = sh
                if not basic.get("shareholder_count"):
                    basic["shareholder_count"] = len(sh)
                rec["tyc_basic"] = basic
            n += 1
        except Exception as e:  # noqa: BLE001
            rec["tyc_basic"] = {"error": str(e)[:150]}
        raw_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[{n}] {name} done", flush=True)
        time.sleep(random.uniform(7, 11))
    page.close()
    b.close()
    pw.stop()
    print("ALL DONE", flush=True)


if __name__ == "__main__":
    main()
