# -*- coding: utf-8 -*-
"""中登网（动产融资统一登记公示系统）可接入性探测：评估 29/30/31 抵押担保因子。

只读探测，不落库、不绕验证码。判断四件事：
  1. 站点是否可达（DNS / TLS / HTTP 状态）；
  2. 查询入口是表单页还是 API，是否需要登录；
  3. 查询是否强制图形验证码（若强制，则自动查询不可行，与 zxgk 同类）；
  4. 若返回结构化数据，字段能否映射到 29 动产抵押 / 30 不动产抵押 / 31 对外担保。

用法：
    python -X utf8 scripts/probe_zhongdeng.py
"""
from __future__ import annotations

import json
import re
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

TARGETS = [
    ("主站", "https://www.zhongdengwang.org.cn"),
    ("公示查询入口", "https://www.zhongdengwang.org.cn/query/queryList.do"),
    ("登记公示首页", "https://www.zhongdengwang.org.cn/"),
]

CAPTCHA_HINTS = ("验证码", "captcha", "vcode", "checkCode", "verifyCode", "yzm")
LOGIN_HINTS = ("登录", "login", "passport", "sso", "注册")


def fetch(url: str, timeout: int = 20) -> dict:
    out = {"url": url, "ok": False, "status": 0, "len": 0,
           "final_url": "", "error": "", "title": "",
           "captcha": [], "login": [], "has_form": False, "has_script_api": []}
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
    })
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            raw = r.read()
            out["status"] = r.status
            out["final_url"] = r.geturl()
            try:
                html = raw.decode("utf-8")
            except UnicodeDecodeError:
                html = raw.decode("gbk", errors="ignore")
            out["len"] = len(html)
            out["ok"] = True
            m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
            out["title"] = (m.group(1).strip()[:80] if m else "")
            low = html.lower()
            out["captcha"] = [h for h in CAPTCHA_HINTS if h.lower() in low]
            out["login"] = [h for h in LOGIN_HINTS if h.lower() in low]
            out["has_form"] = "<form" in low
            out["has_script_api"] = sorted({
                u for u in re.findall(r'["\'](/[a-zA-Z0-9_\-/]*?(?:query|search|list|ajax)[a-zA-Z0-9_\-/]*\.(?:do|action|json))["\']', html)
            })[:8]
    except urllib.error.HTTPError as e:
        out["status"] = e.code
        out["error"] = f"HTTPError {e.code}"
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {str(e)[:140]}"
    return out


def main() -> int:
    results = []
    print("=== 中登网可达性探测 ===")
    for label, url in TARGETS:
        r = fetch(url)
        r["label"] = label
        results.append(r)
        print(f"\n[{label}] {url}")
        print(f"  可达     : {r['ok']}  status={r['status']}  len={r['len']}")
        if r["error"]:
            print(f"  错误     : {r['error']}")
        if r["final_url"] and r["final_url"] != url:
            print(f"  跳转至   : {r['final_url']}")
        if r["title"]:
            print(f"  标题     : {r['title']}")
        if r["ok"]:
            print(f"  含表单   : {r['has_form']}")
            print(f"  验证码线索: {r['captcha'] or '(无)'}")
            print(f"  登录线索   : {r['login'] or '(无)'}")
            print(f"  疑似查询API: {r['has_script_api'] or '(无)'}")

    print("\n" + "=" * 60)
    reachable = [r for r in results if r["ok"]]
    print(f"可达 {len(reachable)}/{len(results)} 个目标")
    print("\nRESULT_JSON=" + json.dumps(results, ensure_ascii=False))
    return 0 if reachable else 2


if __name__ == "__main__":
    raise SystemExit(main())
