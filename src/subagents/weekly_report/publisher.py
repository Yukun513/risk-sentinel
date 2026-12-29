# -*- coding: utf-8 -*-
"""周报发布：写飞书文档（同周期重跑则覆盖）、发飞书链接、记录发布状态。"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from src.common.runtime import REPO_ROOT
from src.common.timeutil import now_iso
from src.subagents.weekly_report import lark

STATE_PATH = REPO_ROOT / "data" / "weekly_reports.json"


def load_state() -> dict:
    if not STATE_PATH.exists():
        return {}
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def _prepare_content(md_path: Path) -> Path:
    """去掉一级标题、把本地图片路径改成 lark-cli 可上传的 @./ 形式。"""
    text = Path(md_path).read_text(encoding="utf-8")
    lines = text.splitlines()
    if lines and lines[0].startswith("# "):
        lines = lines[1:]
    body = "\n".join(lines).lstrip("\n")
    body = body.replace("](./reports/", "](@./reports/").replace("](reports/", "](@./reports/")
    tmp = REPO_ROOT / "reports" / f"_weekly_feishu_{os.getpid()}.md"
    tmp.write_text(body, encoding="utf-8")
    return tmp


def publish_doc(title: str, md_path: Path, doc_id: str | None = None) -> dict:
    tmp = _prepare_content(md_path)
    try:
        rel = tmp.relative_to(REPO_ROOT)
        if doc_id:
            d = lark.run(
                [
                    "docs", "+update",
                    "--doc", doc_id,
                    "--command", "overwrite",
                    "--doc-format", "markdown",
                    "--content", f"@./{rel.as_posix()}",
                ],
                cwd=REPO_ROOT,
                timeout=600,
            )
        else:
            d = lark.run(
                [
                    "docs", "+create",
                    "--title", title,
                    "--doc-format", "markdown",
                    "--content", f"@./{rel.as_posix()}",
                ],
                cwd=REPO_ROOT,
                timeout=600,
            )
    finally:
        tmp.unlink(missing_ok=True)
    doc = (d.get("data") or {}).get("document") or {}
    return {"document_id": doc.get("document_id") or doc_id, "url": doc.get("url") or "", "action": "update" if doc_id else "create"}


def send_text(cfg: dict, text: str) -> dict:
    fs = cfg["feishu"]
    d = lark.run(
        [
            "im", "+messages-send",
            *(["--chat-id", fs["report_chat_id"]] if fs.get("report_chat_id")
              else ["--user-id", fs["report_user_id"]]),
            "--as", fs.get("identity", "user"),
            "--text", text,
        ],
        timeout=120,
    )
    return {"message_id": (d.get("data") or {}).get("message_id", "")}


def record_report(period_key: str, record: dict) -> None:
    state = load_state()
    state[period_key] = {**state.get(period_key, {}), **record, "updated_at": now_iso()}
    save_state(state)
