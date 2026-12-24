# -*- coding: utf-8 -*-
"""采集器④信用中国（creditchina.gov.cn）——查询型，Playwright，日批滚动。

防护实况（2026-12-24 探测）：加速乐 WAF（JS 挑战，curl 403）。
策略：Playwright chromium（自带内核）+ --no-proxy-server（政务站直连，brf 教训）+
持久 profile（JS 挑战过的 cookie 留住，后续轮次免挑战）。

待探测（--discover）：站内搜索的真实端点与结果页结构。
字段目标：失信 / 行政处罚 / 重大税收违法 / 欠税 → 回写 Base 对应列 + signals。
运行：
    python -X utf8 collectors/creditchina.py --discover   # 端点探测
    python -X utf8 collectors/creditchina.py [--limit N]  # 日批
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from bootstrap import get_conn  # noqa: E402

CONFIG_PATH = Path(r"D:\risk-sentinel\config.json")
HOME = "https://www.creditchina.gov.cn/"
PROFILE = Path(r"D:\risk-sentinel\chrome-profiles\creditchina")


def new_page(headless: bool = True):
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    PROFILE.mkdir(parents=True, exist_ok=True)
    ctx = pw.chromium.launch_persistent_context(
        str(PROFILE),
        headless=headless,
        args=["--no-proxy-server", "--disable-blink-features=AutomationControlled"],
        user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
        viewport={"width": 1440, "height": 900},
        locale="zh-CN")
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    return pw, browser_or_none(ctx), ctx, page


def browser_or_none(ctx):
    return None  # persistent_context 无独立 browser 对象，close 用 ctx


def discover(keyword: str = "朗基地产集团有限公司") -> dict:
    """探测：加载首页→找搜索框→提交→抓网络请求与落地页结构。"""
    pw, browser, ctx, page = new_page(headless=False)  # 探测期用有头，肉眼可跟
    reqs = []
    page.on("request", lambda r: reqs.append(r.url) if ("api" in r.url or "search" in r.url or "json" in r.url) else None)
    out = {}
    try:
        page.goto(HOME, timeout=45000, wait_until="domcontentloaded")
        page.wait_for_timeout(6000)  # 加速乐挑战窗口
        out["title"] = page.title()
        out["body_len"] = len(page.content())
        inputs = page.eval_on_selector_all(
            "input", "els => els.map(e => ({id: e.id, ph: e.placeholder, cls: e.className, type: e.type}))")
        out["inputs"] = inputs
        # 尝试填搜索框并回车
        target = None
        for i in inputs:
            if i["type"] in ("text", "search") or "搜" in (i.get("ph") or ""):
                target = i
                break
        if target:
            sel = f"#{target['id']}" if target["id"] else f"input[placeholder='{target['ph']}']"
            page.fill(sel, keyword)
            page.keyboard.press("Enter")
            page.wait_for_timeout(8000)
            out["after_url"] = page.url
            out["after_title"] = page.title()
        out["api_reqs"] = [u for u in reqs if "creditchina" in u][:15]
    finally:
        ctx.close()
        pw.stop()
    return out


if __name__ == "__main__":
    if "--discover" in sys.argv:
        print(json.dumps(discover(), ensure_ascii=False, indent=1))
    else:
        print("日批模式待端点定型后实现（先跑 --discover）")
