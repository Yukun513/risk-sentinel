# -*- coding: utf-8 -*-
"""商业源（企查查/天眼查/启信宝/爱企查）31 家覆盖采集（初版）。

- Playwright 连接 CDP 9222（已登录的 Chrome）
- 逐家搜索 → 打开企业详情页 → 抽取风险标签计数
- 爱企查：用 CDP cookie + requests 取 SSR pageData（仅风险总量）
- 结果增量写 data/coverage_raw.json
用法：python scripts/collect_commercial.py [--limit N] [--delay 12]
"""
from __future__ import annotations

import argparse
import json
import random
import re
import time
import urllib.parse
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
from common_cfg import settings

OUT = None

QCC_PAT = {
    "L11": r"(?<!历史)经营异常\s*(\d+)", "L12": r"(?<!历史)严重违法\s*(\d+)", "L13": r"(?<!历史)行政处罚\s*(\d+)",
    "L14": r"(?<!历史)欠税公告\s*(\d+)", "L15": r"(?<!历史)劳动仲裁\s*(\d+)", "L17": r"(?<!历史)立案信息\s*(\d+)",
    "L18": r"(?<!历史)开庭公告\s*(\d+)", "L19": r"(?<!历史)裁判文书\s*(\d+)", "L20": r"(?<!失信)(?<!历史)被执行人\s*(\d+)",
    "L21": r"(?<!历史)失信被执行人\s*(\d+)", "L22": r"(?<!历史)限制高消费\s*(\d+)(?!\d*万|\d*元)", "L23": r"(?<!历史)终本案件\s*(\d+)(?!\d*万|\d*元)",
    "L24": r"(?<!历史)股权冻结\s*(\d+)(?!\d*万|\d*元)", "L25": r"(?<!历史)司法拍卖\s*(\d+)", "L27": r"(?<!历史)强制清算与破产案件\s*(\d+)",
    "L28": r"(?<!历史)股权出质\s*(\d+)(?!\d*万|\d*元)", "L29": r"(?<!历史)动产抵押\s*(\d+)", "L30": r"(?<!历史)土地抵押\s*(\d+)",
    "L31": r"(?<!历史)担保信息\s*(\d+)", "L32": r"(?<!历史)对外投资\s*(\d+)",
}
TYC_PAT = {
    "L11": r"(?<!历史)经营异常\s*(\d+)", "L12": r"(?<!历史)严重违法\s*(\d+)",
    "L13": r"(?<!历史)行政处罚\s*(\d+)", "L14": r"(?<!历史)欠税公告\s*(\d+)", "L15": r"(?<!历史)劳动仲裁\s*(\d+)",
    "L17": r"(?<!历史)立案信息\s*(\d+)", "L18": r"(?<!历史)开庭公告\s*(\d+)", "L19": r"(?<!历史)裁判文书\s*(\d+)",
    "L20": r"(?<!失信)(?<!历史)被执行人\s*((?>\d+))(?!\s*(?:万|亿|元))", "L21": r"(?<!历史)失信被执行人\s*(\d+)",
    "L22": r"(?<!历史)限制消费令\s*((?>\d+))(?!\s*(?:万|亿|元))", "L23": r"(?<!历史)终本案件\s*((?>\d+))(?!\s*(?:万|亿|元))",
    "L24": r"(?<!历史)股权冻结\s*((?>\d+))(?!\s*(?:万|亿|元))", "L25": r"(?<!历史)司法拍卖\s*((?>\d+))(?!\s*(?:万|亿|元))",
    "L27": r"(?<!历史)破产案件\s*((?>\d+))(?!\s*(?:万|亿|元))",
    "L28": r"(?<!历史)股权出质\s*((?>\d+))(?!\s*(?:万|亿|元))", "L29": r"(?<!历史)动产抵押\s*((?>\d+))(?!\s*(?:万|亿|元))",
    "L30": r"(?<!历史)土地抵押\s*((?>\d+))(?!\s*(?:万|亿|元))",
    "L31": r"(?<!历史)对外担保\s*((?>\d+))(?!\s*(?:万|亿|元))", "L32": r"(?<!历史)对外投资\s*((?>\d+))(?!\s*(?:万|亿|元))",
}
QX_PAT = {
    "L13": r"行政处罚\s*(\d+)", "L14": r"欠税公告\s*(\d+)", "L15": r"劳动仲裁\s*(\d+)",
    "L17": r"立案信息\s*(\d+)", "L18": r"开庭公告\s*(\d+)", "L19": r"裁判文书\s*(\d+)",
    "L20": r"(?<!失信)被执行人\s*(\d+)", "L21": r"失信被执行人\s*(\d+)", "L22": r"限制高消费\s*(\d+)", "L23": r"(?<!历史)终本案件\s*(\d+)(?!\d*万|\d*元)",
    "L24": r"(?<!历史)股权冻结\s*(\d+)(?!\d*万|\d*元)", "L25": r"司法拍卖\s*(\d+)", "L27": r"破产案件\s*(\d+)",
    "L28": r"(?<!历史)股权出质\s*(\d+)(?!\d*万|\d*元)", "L29": r"(?<!历史)动产抵押\s*(\d+)", "L30": r"(?<!历史)土地抵押\s*(\d+)",
    "L31": r"(?<!历史)担保信息\s*(\d+)", "L32": r"对外投资\s*(\d+)",
}


def parse(text: str, pats: dict) -> dict:
    out = {}
    for k, p in pats.items():
        m = re.search(p, text)
        if m:
            out[k] = int(m.group(1))
    return out


def load_out() -> dict:
    if OUT.exists():
        return json.loads(OUT.read_text(encoding="utf-8"))
    return {}


def save_out(d: dict) -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def needs(rec: dict, key: str) -> bool:
    v = rec.get(key)
    return (key not in rec) or (isinstance(v, dict) and bool(v.get("error")))


def find_company_link(page, name: str, href_part: str):
    links = page.eval_on_selector_all(
        "a",
        "els => els.map(e => ({t:(e.innerText||'').trim(), h:e.href}))",
    )
    cands = [l for l in links if href_part in l["h"] and name in l["t"]]
    if not cands:
        return None
    # 优先完全等于企业名的链接
    for l in cands:
        if l["t"].strip() == name:
            return l["h"]
    return cands[0]["h"]


def aiqicha_totals(session: requests.Session, name: str):
    try:
        r = session.get(
            "https://aiqicha.baidu.com/s", params={"q": name, "t": "0"}, timeout=25
        )
        t = r.text
        i = t.find("window.pageData")
        if i < 0:
            return None
        j = t.find("{", i)
        depth = 0; instr = False; esc = False; end = None
        for k in range(j, len(t)):
            ch = t[k]
            if instr:
                if esc: esc = False
                elif ch == "\\": esc = True
                elif ch == '"': instr = False
            else:
                if ch == '"': instr = True
                elif ch == "{": depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        end = k + 1; break
        obj = json.loads(t[j:end])
        rl = (obj.get("result") or {}).get("resultList") or []
        for item in rl:
            ent = re.sub(r"<[^>]+>", "", item.get("entName", ""))
            if ent == name:
                risk = item.get("risk") or {}
                return {
                    "pid": item.get("pid"),
                    "self_risk": risk.get("selfRiskTotal"),
                    "union_risk": risk.get("unionRiskTotal"),
                    "status": item.get("openStatus"),
                }
        return None
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--delay", type=float, default=12)
    ap.add_argument("--sites", default="qcc,tyc,qixin,aiqicha")
    ap.add_argument("--refresh", action="store_true", help="强制重新采集已有数据")
    ap.add_argument("--config", default=None)
    ap.add_argument("--cdp", default=None)
    ap.add_argument("--entities", default="", help="只采集这些公司（逗号分隔）；空=全部")
    args = ap.parse_args()
    only_entities = {x.strip() for x in (args.entities or "").replace("，", ",").split(",") if x.strip()}
    global OUT
    st = settings(args.config)
    OUT = st["raw_path"]
    ents = json.loads(st["watchlist_path"].read_text(encoding="utf-8"))
    names = [e["name"] for e in ents]
    if only_entities:
        names = [n for n in names if n in only_entities]
    if args.limit:
        names = names[: args.limit]
    sites = [s.strip() for s in args.sites.split(",") if s.strip()]
    out = load_out()

    pw = sync_playwright().start()
    b = pw.chromium.connect_over_cdp(args.cdp or st["cdp_url"])
    ctx = b.contexts[0]
    page = ctx.new_page()

    # aiqicha requests session from cookies
    aqc = None
    if "aiqicha" in sites:
        cookies = ctx.cookies()
        aqc = requests.Session()
        aqc.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
            "Referer": "https://aiqicha.baidu.com/",
        })
        for c in cookies:
            if "baidu.com" in c.get("domain", "") or "aiqicha" in c.get("domain", ""):
                aqc.cookies.set(c["name"], c["value"], domain=".baidu.com")

    for idx, name in enumerate(names, 1):
        rec = out.get(name, {})
        q = urllib.parse.quote(name)
        if "qcc" in sites and (args.refresh or needs(rec, "qcc")):
            try:
                page.goto(f"https://www.qcc.com/web/search?key={q}", timeout=30000, wait_until="domcontentloaded")
                page.wait_for_timeout(2500)
                href = find_company_link(page, name, "/firm/")
                if href:
                    page.goto(href, timeout=30000, wait_until="domcontentloaded")
                    page.wait_for_timeout(2500)
                    txt = page.inner_text("body")
                    rec["qcc"] = {"url": href, "counts": parse(txt, QCC_PAT)}
                else:
                    rec["qcc"] = {"url": None, "counts": {}, "error": "not_found"}
            except Exception as e:  # noqa: BLE001
                rec["qcc"] = {"error": str(e)[:200]}
            out[name] = rec
            save_out(out)
            time.sleep(random.uniform(args.delay * 0.6, args.delay))

        if "tyc" in sites and (args.refresh or needs(rec, "tyc")):
            try:
                page.goto(f"https://www.tianyancha.com/search?key={q}", timeout=30000, wait_until="domcontentloaded")
                page.wait_for_timeout(2500)
                href = find_company_link(page, name, "/company/")
                if href:
                    page.goto(href, timeout=30000, wait_until="domcontentloaded")
                    page.wait_for_timeout(2500)
                    txt = page.inner_text("body")
                    rec["tyc"] = {"url": href, "counts": parse(txt, TYC_PAT)}
                else:
                    rec["tyc"] = {"url": None, "counts": {}, "error": "not_found"}
            except Exception as e:  # noqa: BLE001
                rec["tyc"] = {"error": str(e)[:200]}
            out[name] = rec
            save_out(out)
            time.sleep(random.uniform(args.delay * 0.6, args.delay))

        if "qixin" in sites and (args.refresh or needs(rec, "qixin")):
            try:
                page.goto(f"https://www.qixin.com/search?key={q}", timeout=30000, wait_until="domcontentloaded")
                page.wait_for_timeout(2500)
                href = find_company_link(page, name, "/company/")
                if href:
                    page.goto(href, timeout=30000, wait_until="domcontentloaded")
                    page.wait_for_timeout(2500)
                    txt = page.inner_text("body")
                    rec["qixin"] = {"url": href, "counts": parse(txt, QX_PAT)}
                else:
                    rec["qixin"] = {"url": None, "counts": {}, "error": "not_found"}
            except Exception as e:  # noqa: BLE001
                rec["qixin"] = {"error": str(e)[:200]}
            out[name] = rec
            save_out(out)
            time.sleep(random.uniform(args.delay * 0.6, args.delay))

        if "aiqicha" in sites and (args.refresh or needs(rec, "aiqicha")):
            rec["aiqicha"] = aiqicha_totals(aqc, name) or {"error": "not_found"}
            out[name] = rec
            save_out(out)
            time.sleep(1.5)

        print(f"[{idx}/{len(names)}] {name} done", flush=True)

    page.close()
    b.close()
    pw.stop()
    print("ALL DONE", flush=True)


if __name__ == "__main__":
    main()
