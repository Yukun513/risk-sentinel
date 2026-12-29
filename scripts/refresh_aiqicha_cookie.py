# -*- coding: utf-8 -*-
"""（仅 Cookie 过期时人工执行一次）扫码登录爱企查并把 Cookie 写入独立 secrets 文件（不入库）。

Cookie 默认写入 config/secrets.json（已加入 .gitignore，并通过权限收敛仅当前用户可读），
不再明文写入 config/runtime.json；若 runtime.json 残留旧的 aiqicha_cookie 会一并清除。
load_config 会自动合并该 secrets 文件到 sources.aiqicha_cookie。

日常自动化采集（collect_aiqicha_factors.py / aiqicha_adapter）只读 Cookie 字符串发纯 requests 请求，
不启动浏览器、不需要本机 chrome profile。仅当返回 isLogin=false / 未配置 Cookie 时才需跑本脚本。

用法：python scripts/refresh_aiqicha_cookie.py [--headed]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.common.runtime import load_config  # noqa: E402
from src.subagents.collector.aiqicha_adapter import SITE, export_cookies  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--profile", default=None, help="chrome profile 目录（默认 chrome-profiles/aiqicha）")
    args = ap.parse_args()

    from playwright.sync_api import sync_playwright

    profile = Path(args.profile or "chrome-profiles/aiqicha").resolve()
    profile.mkdir(parents=True, exist_ok=True)
    print("打开浏览器，请在窗口内扫码登录爱企查；登录成功后回到终端按回车…")
    with sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(str(profile), headless=False, args=["--no-proxy-server"])
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(SITE, wait_until="domcontentloaded")
            input("等待人工确认已登录后按 Enter：")
            cookies = ctx.storage_state().get("cookies", [])
        finally:
            ctx.close()

    ck = "; ".join(f"{c['name']}={c['value']}" for c in cookies if c.get("name"))
    if "BDUSS=" not in ck:
        print("未检测到 BDUSS，登录可能未完成，未写入配置", file=sys.stderr)
        return 1

    cfg_path = Path(args.config or "config/runtime.json")
    cfg_dir = cfg_path.parent if str(cfg_path.parent) else Path(".")
    secrets_path = cfg_dir / "secrets.json"
    sec = json.loads(secrets_path.read_text(encoding="utf-8")) if secrets_path.exists() else {}
    sec["aiqicha_cookie"] = ck
    secrets_path.parent.mkdir(parents=True, exist_ok=True)
    secrets_path.write_text(json.dumps(sec, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        secrets_path.chmod(0o600)
    except Exception:
        pass

    # 若 runtime.json 中已有历史明文 Cookie，清除之，避免敏感串散落在多处
    if cfg_path.exists():
        raw_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        if (raw_cfg.get("sources") or {}).pop("aiqicha_cookie", None) is not None:
            cfg_path.write_text(json.dumps(raw_cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"Cookie 已写入独立 secrets 文件 {secrets_path}（aiqicha_cookie，长度 {len(ck)}，已 gitignore 并清理 runtime.json 明文）。"
          "load_config 会自动加载；后续采集优先 CDP/profile 新鲜 Cookie，静态 Cookie 仅兜底。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
