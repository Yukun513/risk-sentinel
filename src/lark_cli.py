# -*- coding: utf-8 -*-
"""风控哨兵·lark-cli 调用唯一原件（node 直调 run.js）。

铁律（DECISIONS #4）：必须 node 直调 scripts/run.js，不能走 lark-cli.cmd——
cmd.exe 会把多行文本参数拆坏、吞掉 `--json @file`，且失败时仍报 ok:true（假阳性）。

用法：
    import lark_cli
    lark_cli.call(["base", "+record-list", "--base-token", t, "--table-id", tid])
    lark_cli.call_fallback([...], logger=notifier.log)   # bot 被 scope 拦 → user 重试
"""
import json
import subprocess
from pathlib import Path

CONFIG_PATH = Path(r"D:\risk-sentinel\config.json")
NODE = "node"
DEFAULT_PROFILE = "sentinel"

# bot 缺粒度 scope 时的错误特征（K1：v2 scope 未发版期靠 user 身份兜底）
SCOPE_ERROR_MARKS = ("scope", "99991672", "99991661", "99991668",
                     "Forbidden", "permission")


def load_config() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def resolve_cmd(cfg: dict | None = None) -> list[str]:
    """从 config.lark_cli 推导 node run.js 路径；推导不出则退回可执行文件本身。"""
    cfg = cfg if cfg is not None else load_config()
    cli = cfg.get("lark_cli") or ""
    if not cli:
        return ["lark-cli"]
    run_js = Path(cli).parent / "node_modules" / "@larksuite" / "cli" / "scripts" / "run.js"
    return [NODE, str(run_js)] if run_js.exists() else [cli]


def call(args: list[str], as_identity: str = "bot", cfg: dict | None = None,
         cwd: Path | str | None = None, timeout: int = 180) -> dict:
    """调一次 lark-cli。args 已含 --json 时不再追加（写操作走 --json @file）。"""
    cfg = cfg if cfg is not None else load_config()
    profile = cfg.get("bot_profile") or DEFAULT_PROFILE
    cmd = [*resolve_cmd(cfg), *args, "--as", as_identity, "--profile", profile]
    if "--json" not in args:
        cmd.append("--json")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout,
                           cwd=str(cwd) if cwd else None)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": {"message": f"timeout after {timeout}s"}}
    out = (r.stdout or "").strip()
    if not out:
        return {"ok": False, "error": {"message": (r.stderr or "empty output")[:500]}}
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"ok": False, "error": {"message": f"non-JSON stdout: {out[:400]}"}}


def run_raw(args: list[str], as_identity: str = "bot", cfg: dict | None = None,
            stdin_text: str | None = None, cwd: Path | str | None = None,
            timeout: int = 180) -> dict:
    """带 stdin 的调用（docs +update 用 --content - 从标准输入读 markdown）。"""
    cfg = cfg if cfg is not None else load_config()
    profile = cfg.get("bot_profile") or DEFAULT_PROFILE
    cmd = [*resolve_cmd(cfg), *args, "--as", as_identity, "--profile", profile]
    if "--json" not in args:
        cmd.append("--json")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout, input=stdin_text,
                           cwd=str(cwd) if cwd else None)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": {"message": f"timeout after {timeout}s"}}
    out = (r.stdout or "").strip()
    if not out:
        return {"ok": False, "error": {"message": (r.stderr or "empty output")[:500]}}
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"ok": False, "raw": out[:300] or (r.stderr or "")[:300]}


def call_fallback(args: list[str], cfg: dict | None = None,
                  cwd: Path | str | None = None, logger=None) -> dict:
    """先 bot 身份；命中 scope/权限错误则落 user 身份重试一次。"""
    r = call(args, "bot", cfg=cfg, cwd=cwd)
    if r.get("ok"):
        return r
    err = json.dumps(r.get("error", {}), ensure_ascii=False)
    if any(k in err for k in SCOPE_ERROR_MARKS):
        if logger:
            logger("lark_cli: bot scope blocked, fallback to user identity")
        return call(args, "user", cfg=cfg, cwd=cwd)
    return r
