# -*- coding: utf-8 -*-
"""pccz 破产网只读探测：确认站点可达、列表可解析、26/27 归类正常。

只发 1-2 次请求，不落库、不写飞书，用于判断「适配器未运行」之外是否还有代码问题。

用法：
    python -X utf8 scripts/probe_pccz.py --keyword 朗基
    python -X utf8 scripts/probe_pccz.py                # 用 Python 环境内置样本词
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.subagents.collector import pccz_adapter as pccz  # noqa: E402


def probe(keyword: str, pages: int = 1) -> dict:
    out: dict = {"keyword": keyword, "ok": False, "error": "", "raw_len": 0,
                 "parsed": 0, "types": {}, "codes": {}, "samples": []}
    try:
        html = pccz._fetch_case_page(keyword, 1)
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {str(e)[:160]}"
        return out

    out["ok"] = True
    out["raw_len"] = len(html or "")
    items = pccz.parse_case_items(html or "")
    out["parsed"] = len(items)

    types: dict[str, int] = {}
    codes: dict[str, int] = {}
    for it in items:
        t = it.get("ajlx") or "(空)"
        types[t] = types.get(t, 0) + 1
        c = pccz.classify_case_type(it) or "(不归类)"
        codes[c] = codes.get(c, 0) + 1
    out["types"] = types
    out["codes"] = codes
    out["samples"] = [
        {k: it.get(k) for k in ("case_no", "ajlx", "date", "court", "respondents", "applicants")}
        for it in items[:3]
    ]
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="pccz 只读探测")
    ap.add_argument("--keyword", default="", help="检索词；空则用样本词逐个试")
    ap.add_argument("--keywords", default="", help="逗号分隔多个检索词")
    args = ap.parse_args()

    kws = [s.strip() for s in (args.keywords or "").replace("，", ",").split(",") if s.strip()]
    if args.keyword:
        kws = [args.keyword]
    if not kws:
        kws = ["破产", "朗基", "协信"]

    results = []
    for kw in kws:
        r = probe(kw)
        results.append(r)
        print(f"\n=== 检索词「{kw}」 ===")
        print(f"  可达      : {r['ok']}")
        if r["error"]:
            print(f"  错误      : {r['error']}")
            continue
        print(f"  响应长度  : {r['raw_len']}")
        print(f"  解析条目  : {r['parsed']}")
        print(f"  案件类型  : {r['types']}")
        print(f"  因子归类  : {r['codes']}")
        for s in r["samples"]:
            print(f"    - {s['case_no']} | {s['ajlx']} | {s['date']} | {s['court']}")
            print(f"      被申请人={s['respondents']} 申请人={s['applicants']}")

    print("\nRESULT_JSON=" + json.dumps(results, ensure_ascii=False))
    return 0 if any(r["ok"] for r in results) else 2


if __name__ == "__main__":
    raise SystemExit(main())
