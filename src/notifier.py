# -*- coding: utf-8 -*-
"""风控哨兵·飞书通知层（哨兵 bot，唯一出口）。

纪律（继承濒危系统）：
- python -X utf8 运行；中文结果写 UTF-8 文件，终端只打 ASCII
- lark-cli 路径硬编码；subprocess timeout=120s
- 查询失败静默不误报；推送本身失败 → 重试 1 次，再失败记日志
- 禁止输出密钥到终端

⚠️ 关键坑（2026-12-24 实测）：必须 node 直调 run.js，不能走 lark-cli.cmd shim——
cmd.exe 会把多行文本参数拆坏（消息变"-"或身份错乱）。argv 直传 node.exe 换行完好。

用法：
    import notifier
    notifier.send_text("...")              # 私信
    notifier.send_group(chat_id, "...")    # 群推送
    notifier.log(msg)                      # 本地日志
"""
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

NODE = "node"
NODE_SCRIPT = r"C:\Users\ljadmin\AppData\Roaming\npm\node_modules\@larksuite\cli\scripts\run.js"
LOG_DIR = Path(r"D:\risk-sentinel\logs")
PROFILE = "sentinel"


def log(msg: str) -> None:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with (LOG_DIR / "sentinel.log").open("a", encoding="utf-8") as f:
        f.write(f"[{stamp}] {msg}\n")


def _run_lark(args: list[str]) -> dict:
    cmd = [NODE, NODE_SCRIPT, *args, "--as", "bot", "--profile", PROFILE, "--json"]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=120)
        out = (r.stdout or "").strip()
        return json.loads(out) if out else {"ok": False, "raw_stderr": (r.stderr or "")[:500]}
    except (subprocess.TimeoutExpired, json.JSONDecodeError) as e:
        return {"ok": False, "error": str(e)}


def _send(chat_key: str, chat_value: str, text: str, retry: int = 1) -> bool:
    args = ["im", "+messages-send", chat_key, chat_value, "--text", text]
    r = _run_lark(args)
    if r.get("ok"):
        return True
    if retry > 0:
        return _send(chat_key, chat_value, text, retry - 1)
    log(f"PUSH-FAIL: {json.dumps(r, ensure_ascii=False)[:500]}")
    return False


def send_text(text: str, retry: int = 1) -> bool:
    """私信推送（notify_open_id，哨兵应用作用域）。"""
    cfg = json.loads((Path(r"D:\risk-sentinel\config.json")).read_text(encoding="utf-8"))
    return _send("--user-id", cfg["notify_open_id"], text, retry)


def send_group(chat_id: str, text: str, retry: int = 1) -> bool:
    """群推送。"""
    return _send("--chat-id", chat_id, text, retry)


def mget_content(message_id: str) -> str | None:
    """取回已发消息的实际送达内容（推送内容自校验用）。"""
    r = _run_lark(["im", "+messages-mget", "--message-ids", message_id])
    items = r.get("data", {}).get("items") or r.get("data", {}).get("messages") or []
    if items:
        body = items[0].get("body") or items[0]
        return body.get("content") if isinstance(body, dict) else str(body)
    return None


if __name__ == "__main__":
    ok = send_text(sys.argv[1] if len(sys.argv) > 1 else "风控哨兵通道测试")
    print("pushed" if ok else "push failed (see logs)")
