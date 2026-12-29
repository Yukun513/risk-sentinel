# -*- coding: utf-8 -*-
"""爱企查免费明细接口补采：经营异常/股权冻结/股权出质/变更总数/司法总量。
读取 coverage_raw.json 中已有的 pid，结果写回 aiqicha_details。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
import argparse

from common_cfg import settings

RAW = None
FACTOR_EP = {
    "11": "abnormalAjax",
    "24": "stockFreezeAjax",
    "28": "equityPledgeAjax",
    "17": "judicialAjax",
    "18": "judicialAjax",
}
ALL_EPS = ("abnormalAjax", "stockFreezeAjax", "equityPledgeAjax", "changeRecordData", "judicialAjax")


def session_from_cdp(cdp_url):
    pw = sync_playwright().start()
    b = pw.chromium.connect_over_cdp(cdp_url)
    ctx = b.contexts[0]
    cookies = ctx.cookies()
    b.close()
    pw.stop()
    s = requests.Session()
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36",
        "Referer": "https://aiqicha.baidu.com/",
        "X-Requested-With": "XMLHttpRequest",
    })
    for c in cookies:
        if "baidu.com" in c.get("domain", "") or "aiqicha" in c.get("domain", ""):
            s.cookies.set(c["name"], c["value"], domain=".baidu.com")
    return s


def get(s, ep, pid):
    try:
        r = s.get(f"https://aiqicha.baidu.com/details/{ep}", params={"pid": pid, "page": 1}, timeout=20)
        if r.status_code != 200:
            return {"error": f"http{r.status_code}"}
        d = r.json()
        data = d.get("data") or {}
        out = {
            "total": data.get("total"),
            "totalNum": data.get("totalNum"),
            "list_len": len(data.get("list") or []),
        }
        tabs = data.get("tabs") or []
        for t in tabs:
            if t.get("name"):
                out.setdefault("tabs", {})[t["name"]] = t.get("count")
        if data.get("limitForward"):
            out["limitForward"] = data.get("limitForward")
        return out
    except Exception as e:  # noqa: BLE001
        return {"error": str(e)[:120]}


def main():
    global RAW
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--cdp", default=None)
    ap.add_argument("--entities", default="", help="只补采这些公司（逗号分隔）；空=全部")
    ap.add_argument("--factors", default="", help="只请求这些因子对应的明细接口（逗号分隔，如 24,28）；空=全部")
    args = ap.parse_args()
    only_entities = {x.strip() for x in (args.entities or "").replace("，", ",").split(",") if x.strip()}
    codes = [x.strip().upper().lstrip("L").zfill(2)
             for x in (args.factors or "").replace("，", ",").split(",") if x.strip()]
    eps = ALL_EPS
    if codes:
        picked = {FACTOR_EP[c] for c in codes if c in FACTOR_EP}
        eps = tuple(e for e in ALL_EPS if e in picked)

    st = settings(args.config)
    RAW = st["raw_path"]
    raw = json.loads(RAW.read_text(encoding="utf-8"))
    s = session_from_cdp(args.cdp or st["cdp_url"])
    n = 0
    for name, rec in raw.items():
        if only_entities and name not in only_entities:
            continue
        aq = rec.get("aiqicha") or {}
        pid = aq.get("pid")
        if not pid:
            continue
        det = rec.setdefault("aiqicha_details", {})
        for ep in eps:
            det[ep] = get(s, ep, pid)
            time.sleep(1.2)
        n += 1
        RAW.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"{n} {name} done", flush=True)
    print("ALL DONE", flush=True)


if __name__ == "__main__":
    main()
