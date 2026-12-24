# -*- coding: utf-8 -*-
"""采集器⑥爱企查（aiqicha.baidu.com）——查询型主力，Playwright 持久 profile。

一次性动作：python -X utf8 collectors/aiqicha.py --login
  → 弹出有头浏览器到爱企查首页 → 用百度 App 扫码登录 → 登录后回终端说一声
  → 脚本检测到登录态写入 cookie 持久保存，此后 headless 免登录

探测：python -X utf8 collectors/aiqicha.py --discover
日批：python -X utf8 collectors/aiqicha.py [--limit N]

产出字段（回写 Base 被执行/限高/终本/经营异常 + signals）：风险四标签计数、
被执行/失信/限高/终本明细（案号金额）、经营异常、股权冻结。
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from bootstrap import get_conn  # noqa: E402

CONFIG_PATH = Path(r"D:\risk-sentinel\config.json")
HOME = "https://aiqicha.baidu.com/"
PROFILE = Path(r"D:\risk-sentinel\chrome-profiles\aiqicha")
DONE_FILE = Path(r"D:\risk-sentinel\logs\aiqicha_login_done.txt")


def new_ctx(headless: bool = True):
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
    return pw, ctx, page


def is_logged_in(page) -> bool:
    """登录态判据：页面存在用户名/头像入口，无「请登录」。"""
    try:
        body = page.inner_text("body")
        return ("请登录" not in body[:2000]) and ("登录/注册" not in body[:2000])
    except Exception:
        return False


def login() -> dict:
    pw, ctx, page = new_ctx(headless=False)
    try:
        page.goto(HOME, timeout=45000, wait_until="domcontentloaded")
        time.sleep(4)
        if is_logged_in(page):
            return {"status": "already_logged_in"}
        # 点登录按钮（多样式探测）
        for sel in ("text=登录", "a:has-text('登录')", "button:has-text('登录')",
                    ".login-btn", "[data-sign='login']"):
            try:
                page.click(sel, timeout=2500)
                break
            except Exception:
                continue
        print("WAIT_QR: 请在浏览器窗口用百度 App 扫码登录；完成后创建 logs\\aiqicha_login_done.txt", flush=True)
        for _ in range(600):  # 最多 10 分钟
            if DONE_FILE.exists():
                DONE_FILE.unlink()
                break
            time.sleep(1)
        page.goto(HOME, timeout=45000, wait_until="domcontentloaded")
        time.sleep(3)
        ok = is_logged_in(page)
        return {"status": "logged_in" if ok else "login_failed"}
    finally:
        ctx.close()
        pw.stop()


def discover(keyword: str = "朗基地产集团有限公司") -> dict:
    pw, ctx, page = new_ctx(headless=True)
    out = {}
    try:
        page.goto(f"{HOME}s?q={keyword}", timeout=45000,
                  wait_until="domcontentloaded")
        time.sleep(5)
        out["logged_in"] = is_logged_in(page)
        out["url"] = page.url
        html = page.content()
        i = html.find("__INITIAL_STATE__")
        if i >= 0:
            s = html[i + len("__INITIAL_STATE__"):]
            e = s.find("</script>")
            out["state_head"] = s[:e][:800] if e > 0 else s[:800]
        out["body_sample"] = page.inner_text("body")[:400].replace("\n", " | ")
        page.screenshot(path=str(Path(r"D:\risk-sentinel\logs") / "aiqicha_discover.png"))
    finally:
        ctx.close()
        pw.stop()
    return out


if __name__ == "__main__":
    if "--login" in sys.argv:
        print(json.dumps(login(), ensure_ascii=False))
    elif "--discover" in sys.argv:
        print(json.dumps(discover(), ensure_ascii=False, indent=1)[:2000])
    else:
        print("用 --login / --discover；日批待端点定型后实现")
