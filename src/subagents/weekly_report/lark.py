# -*- coding: utf-8 -*-
"""lark-cli 调用封装（周报子 Agent 专用）。"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path


class LarkError(RuntimeError):
    pass


def exe_cmd() -> list[str]:
    node = shutil.which("node") or "node"
    run_js = Path.home() / "AppData" / "Roaming" / "npm" / "node_modules" / "@larksuite" / "cli" / "scripts" / "run.js"
    if run_js.exists():
        return [node, str(run_js)]
    return [shutil.which("lark-cli.cmd") or "lark-cli.cmd"]


def run(args: list[str], cwd: str | Path | None = None, timeout: int = 300, require_ok: bool = True) -> dict:
    p = subprocess.run(
        [*exe_cmd(), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=str(cwd) if cwd else None,
        timeout=timeout,
    )
    out = (p.stdout or "").strip()
    try:
        d = json.loads(out)
    except Exception as e:
        raise LarkError(f"lark-cli 返回非 JSON: {out[:300]} stderr={p.stderr[:300]}") from e
    if d.get("ok") is False or (require_ok and not d.get("ok")):
        raise LarkError(f"lark-cli 失败: {d.get('error')}")
    return d
