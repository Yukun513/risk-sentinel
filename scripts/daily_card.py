# -*- coding: utf-8 -*-
"""每日风险卡片：读取 T3 今日记录，按公司聚合发送飞书卡片/消息。"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import common_cfg  # noqa: E402

_S = common_cfg.settings()
BASE = common_cfg.require_base_token(_S)
T3 = common_cfg.require_table(_S, "t3")
IDENTITY = _S["identity"]
CHAT_ID = (_S["cfg"].get("feishu") or {}).get("report_chat_id") or "oc_01a590af30eff5a50cffca8dc90126dc"  # 风控哨兵群


def _cmd():
    node = shutil.which("node") or "node"
    runjs = Path.home() / "AppData/Roaming/npm/node_modules/@larksuite/cli/scripts/run.js"
    return [node, str(runjs)] if runjs.exists() else [shutil.which("lark-cli.cmd") or "lark-cli.cmd"]


def lark(*a):
    p = subprocess.run([*_cmd(), *a], capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = p.stdout
    try:/n        d = json.loads(out)
    except json.JSONDecodeError:/n        # lark-cli 分页时 stdout 前会带 "[page 1] fetching..." 日志行
        i = out.find("{")
        d = json.loads(out[i:]) if i >= 0 else {}
    if not d.get("ok"):
        raise RuntimeError(json.dumps(d.get("error"), ensure_ascii=False)[:300])
    return d


def rows_today():
    out = []
    for off in range(0, 2000, 200):
        r = lark("base", "+record-list", "--base-token", BASE, "--table-id", T3, "--as", IDENTITY,
                 "--limit", "200", "--offset", str(off), "--format", "json")
        d = r["data"]; f = d["fields"]; idx = {k: i for i, k in enumerate(f)}
        if not d["data"]:
            break
        for row in d["data"]:
            out.append({k: row[i] for k, i in idx.items()})
        if len(d["data"]) < 200:
            break
    today = date.today().isoformat()
    return [r for r in out if str(r.get("日期") or "")[:10] == today]


def main():
    today = date.today().isoformat()
    rows = rows_today()
    news = [r for r in rows if "有新增" in (r.get("今日状态") or [])]
    if news:
        lines = []
        for r in news:
            lines.append(f"**{r.get('企业名称')}**｜{('/'.join(r.get('严重度') or []) or '')}\n"
                         f"{r.get('事件摘要')}\n新增日期：{str(r.get('新增日期') or '')[:10]}")
        md = "\n\n".join(lines)
        title = f"企业风险日报 · {today}｜{len(news)} 家公司有新增"
        template = "red"
    else:
        md = "今日无任何公司新增。"
        title = f"企业风险日报 · {today}"
        template = "green"
    card = {"config": {"wide_screen_mode": True},
            "header": {"title": {"tag": "plain_text", "content": title}, "template": template},
            "elements": [{"tag": "markdown", "content": md}]}
    try:
        r = lark("im", "+messages-send", "--chat-id", CHAT_ID, "--as", IDENTITY,
                 "--msg-type", "interactive", "--content", json.dumps(card, ensure_ascii=False))
        print("card sent", r.get("data", {}).get("message_id"))
    except Exception as e:
        print("interactive failed, fallback markdown:", str(e)[:120])
        r = lark("im", "+messages-send", "--chat-id", CHAT_ID, "--as", IDENTITY, "--markdown", f"**{title}**\n\n{md}")
        print("markdown sent", r.get("data", {}).get("message_id"))


if __name__ == "__main__":
    main()
