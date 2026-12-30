# -*- coding: utf-8 -*-
"""分时段定时任务入口（Windows Task Scheduler 调用）。

槽位：
    session / aiqicha / pccz / rmfygg / tyc-counts / tyc-basic / tyc-details /
    qixin / retry / report / diff-card / manual-reminder

用法：
    python scripts/run_slot.py tyc-counts --jitter 180
    python scripts/run_slot.py diff-card
    python scripts/run_slot.py tyc-basic --dry-run
"""
from __future__ import annotations

import argparse
import json
import random
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from common_cfg import settings  # noqa: E402
from src.common import db as dbm  # noqa: E402
from src.subagents.verifier import workflow  # noqa: E402

PY = sys.executable
S = str(ROOT / "scripts")


def _rotate(names: list[str], slot: str, n: int) -> list[str]:
    if not names:
        return []
    state_dir = ROOT / "data"
    state_dir.mkdir(parents=True, exist_ok=True)
    p = state_dir / f"rotation_{slot}.json"
    try:
        cursor = int(json.loads(p.read_text(encoding="utf-8")).get("cursor", 0))
    except Exception:
        cursor = 0
    n = max(0, min(n, len(names)))
    picked = [names[(cursor + i) % len(names)] for i in range(n)]
    p.write_text(json.dumps({"cursor": (cursor + n) % len(names), "last": picked,
                             "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")},
                            ensure_ascii=False, indent=2), encoding="utf-8")
    return picked


def _names(s: dict) -> list[str]:
    try:
        ents = json.loads(Path(s["watchlist_path"]).read_text(encoding="utf-8"))
        return [e["name"] for e in ents if e.get("name")]
    except Exception:
        return []


def _py(script: str, *args: str) -> list[str]:
    return [PY, "-X", "utf8", str(ROOT / "scripts" / script), *args]


def _cli(args, *rest: str) -> list[str]:
    cmd = [PY, "-X", "utf8", "-m", "src.main_agent.cli"]
    if args.config:
        cmd += ["--config", args.config]
    return cmd + list(rest)


def _slot_commands(slot: str, args, s: dict) -> list[tuple[str, list[str]]]:
    names = _names(s)
    common = ["--config", args.config] if args.config else []
    if slot == "session":
        return [("session", _py("check_sessions.py", *common))]
    if slot == "aiqicha":
        # 凌晨槽位走主 Agent 生产流程 cli daily：registrar 统一写 T2/T3/T1/T6，但不发每日卡片（--no-card）。
        # 每日唯一卡片由 08:30 diff-card 收口后统一发送，避免凌晨 00:35 提前发卡导致卡片重复/口径不全。
        return [
            ("aiqicha-daily", _cli(args, "daily", "--sources", "aiqicha", "--no-card")),
        ]
    if slot == "pccz":
        # 改走 Collector(pccz_adapter) → registrar，不再由旧脚本直写 T2；凌晨不发卡
        return [("pccz", _cli(args, "daily", "--sources", "pccz", "--no-card"))]
    if slot == "rmfygg":
        # 改走 Collector(rmfygg_adapter) → registrar，不再由旧脚本直写 T2；凌晨不发卡
        return [("rmfygg", _cli(args, "daily", "--sources", "rmfygg", "--no-card"))]
    if slot == "tyc-counts":
        return [("tyc-counts", _py("collect_commercial.py", "--sites", "tyc", "--delay", "14", "--refresh", *common))]
    if slot == "tyc-basic":
        picked = _rotate(names, "tyc_basic", int(args.rotate or 11))
        return [("tyc-basic", _py("collect_tyc_basic.py", "--refresh", "--entities", ",".join(picked), *common))]
    if slot == "tyc-details":
        picked = _rotate(names, "tyc_details", int(args.rotate or 6))
        return [("tyc-details", _py("collect_tyc_details_all.py", "--entities", ",".join(picked), *common))]
    if slot == "qixin":
        picked = _rotate(names, "qixin", int(args.rotate or 10))
        return [("qixin", _py("collect_commercial.py", "--sites", "qixin", "--delay", "25", "--refresh",
                              "--entities", ",".join(picked), *common))]
    if slot == "retry":
        return [("retry", _py("run_supplement.py", "--sources", "tyc_detail,tyc_basic,aiqicha_detail,rmfygg,pccz",
                              "--delay", "8", *common))]
    if slot == "shcpe":
        # 月频：票交所《信用信息未披露名单》整份下载 + 主体匹配（因子 34）。
        # 幂等，可高频调用；建议每月 12–16 日之间跑一次（名单通常 10 日后发布）。
        return [("shcpe", _py("collect_shcpe.py", *common))]
    if slot == "pipeline":
        # 新三层链路：第一层快照 + 第二层按 queue 抓明细（只写 SQLite；不写飞书）
        cmd = [PY, "-X", "utf8", "-m", "src.subagents.collector.pipeline", "--layer", "all"]
        if args.config:
            cmd += ["--config", args.config]
        return [("pipeline", cmd)]
    if slot == "register-views":
        # 登记层：从 v_t3_daily / v_source_observations 写 T2/T3/T1
        return [("register-views", _py("register_layered.py", *common))]
    if slot == "diff-card":
        # 新登记链路开关：config 里 layered_registration=true 时走「三层采集视图 → 分层登记」，
        # 避免与旧 daily_diff/register_daily_summary 同时写 T2/T3 造成重复；未开启时保持旧链路。
        if (s.get("cfg") or {}).get("layered_registration"):
            cmd = [PY, "-X", "utf8", "-m", "src.subagents.collector.pipeline", "--layer", "all"]
            if args.config:
                cmd += ["--config", args.config]
            return [
                ("pipeline", cmd),
                ("register-views", _py("register_layered.py", *common)),
                # 按 routing.primary 收口 T1 主源计数（12/13/14/16 等 tyc 主源列的当日在册数）
                ("t1_primary", _py("sync_t1_auto.py", *common)),
                ("daily_card", _py("daily_card.py", *common)),
            ]
        # 08:30 旧链路收口：daily_diff 只算 diff 观测不写 T3（--no-t3）→ 核验 → 触发式补采（aiqicha_detail 带 --register 入表）
        # → T1 严格按 routing.primary 收口 → registrar 唯一合并重建 T3（本地新事件+计数diff）→ 每日唯一一张卡片。
        # 去掉 sync_t3_to_t2（T2 已由 registrar 写明细，避免再把公司级汇总行转回 T2 造成汇总/明细混杂）。
        return [
            ("daily_diff", _py("daily_diff.py", "--no-t3", *common)),
            ("verify_daily", _py("verify_daily.py", "--sources", "tyc,aiqicha_detail", *common)),
            ("supplement", _py("run_supplement.py", "--sources",
                               "tyc_detail,tyc_basic,aiqicha_detail,rmfygg,pccz", "--delay", "8", *common)),
            ("t1_primary", _py("sync_t1_auto.py", *common)),
            ("register_t3", _py("register_daily_summary.py", *common)),
            ("daily_card", _py("daily_card.py", *common)),
        ]
    if slot == "report":
        return []  # 由 _report() 处理
    if slot == "manual-reminder":
        return []  # 由 _manual_reminder() 处理
    raise SystemExit(f"未知 slot: {slot}")


def _report(args, s: dict) -> int:
    conn = dbm.connect(s["db_path"])
    try:
        st = workflow.stats(conn)
        print(f"[report] verification {st}")
    finally:
        conn.close()
    return 0


def _lark_cmd() -> list[str]:
    node = shutil.which("node") or "node"
    runjs = Path.home() / "AppData/Roaming/npm/node_modules/@larksuite/cli/scripts/run.js"
    return [node, str(runjs)] if runjs.exists() else [shutil.which("lark-cli.cmd") or "lark-cli.cmd"]


def _manual_reminder(args, s: dict) -> int:
    conn = dbm.connect(s["db_path"])
    try:
        tasks = workflow.list_tasks(conn, status="pending", limit=500)
        manual = [t for t in tasks if any(x.startswith("manual_") for x in (t.get("trigger_sources") or []))]
        lines = [f"{t['entity_name']}：{t['detail'].get('factor_name', t['factor_code'])}（{t['reason']}）" for t in manual[:30]]
    finally:
        conn.close()
    text = "【风险监测·周五人工核验提醒】\n" + ("\n".join(lines) if lines else "本周暂无待人工核验任务；请按惯例核验执行网/信用中国/gsxt/裁判文书/中登网。")
    print(text)
    snap = s.get("cfg", {}).get("feishu") or {}
    chat = snap.get("report_chat_id")
    if args.dry_run or not chat:
        return 0
    p = subprocess.run([*_lark_cmd(), "im", "+messages-send", "--chat-id", chat,
                        "--as", snap.get("identity", "user"), "--text", text],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    print("manual reminder sent" if p.returncode == 0 else f"manual reminder failed: {p.stdout[:200]}")
    return 0 if p.returncode == 0 else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("slot", help="session/aiqicha/pccz/rmfygg/tyc-counts/tyc-basic/tyc-details/qixin/retry/report/diff-card/manual-reminder")
    ap.add_argument("--config", default=None)
    ap.add_argument("--jitter", type=int, default=0, help="启动前随机等待 0..N 秒（错峰）")
    ap.add_argument("--rotate", type=int, default=0, help="批量槽位单次轮转公司数（默认按槽位）")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    s = settings(args.config)
    if args.jitter and not args.dry_run:
        time.sleep(random.uniform(0, args.jitter))
    print(f"==== slot={args.slot} {time.strftime('%Y-%m-%d %H:%M:%S')} ====", flush=True)
    if args.slot == "report":
        return _report(args, s)
    if args.slot == "manual-reminder":
        return _manual_reminder(args, s)
    cmds = _slot_commands(args.slot, args, s)
    rc = 0
    for name, cmd in cmds:
        print(f"[{name}] {' '.join(cmd)}", flush=True)
        if args.dry_run:
            continue
        r = subprocess.run(cmd, cwd=str(ROOT))
        if r.returncode != 0:
            print(f"[{name}] exit={r.returncode}", flush=True)
            rc = 1
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
