# -*- coding: utf-8 -*-
"""风控哨兵·统一任务入口（所有 schtasks 任务调这个）。

用法：
    python -X utf8 run_task.py sync                      # 清单同步（各任务启动时自动带跑）
    python -X utf8 run_task.py pccz                      # 破产网轮询一轮
    python -X utf8 run_task.py rmfygg [--limit N]        # 法院公告网日批
    python -X utf8 run_task.py aiqicha [--limit N]       # 爱企查日批
    python -X utf8 run_task.py daily                     # 18:00 三色卡 + 文档
    python -X utf8 run_task.py heartbeat                 # 08:30 心跳自检
    python -X utf8 run_task.py weekly                    # 周五周报
    python -X utf8 run_task.py catchup                   # 开机兜底：各渠道超时效先补
"""
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from bootstrap import get_conn  # noqa: E402
import base_write  # noqa: E402
import lark_cli  # noqa: E402
import notifier  # noqa: E402
import watchlist  # noqa: E402

COLLECT_TASKS = ("pccz", "rmfygg", "aiqicha")
DAY_BATCH_OVERDUE_HOURS = 26  # 日批超一天半未成 → catchup 补跑


def jlog(msg: str) -> None:
    notifier.log(msg)


def do_sync() -> bool:
    r = watchlist.sync()
    if r.get("ok"):
        jlog(f"sync: +{r['added']} ~{r['updated']} active={r['active_total']}")
        return True
    jlog(f"sync failed: {r.get('error')}")
    return False


def opt_limit(args: list[str]) -> int | None:
    return int(args[args.index("--limit") + 1]) if "--limit" in args else None


def last_ok_age_hours(conn, channel: str) -> float:
    row = conn.execute(
        "SELECT MAX(ended_at) FROM runs WHERE channel=? AND status IN ('ok','partial')",
        (channel,)).fetchone()[0]
    if not row:
        return 1e9
    d = datetime.strptime(row[:19], "%Y-%m-%d %H:%M:%S")
    return (datetime.now() - d).total_seconds() / 3600


def do_catchup(conn, cfg: dict) -> None:
    """开机兜底：各渠道超时效才补跑，避免重复劳动。"""
    if last_ok_age_hours(conn, "pccz") > cfg["poll"]["max_age_hours"]:
        jlog("catchup: pccz overdue, running")
        from collectors import pccz
        pccz.run()
    if last_ok_age_hours(conn, "rmfygg") > DAY_BATCH_OVERDUE_HOURS:
        jlog("catchup: rmfygg overdue, running")
        from collectors import rmfygg
        rmfygg.run()
    if last_ok_age_hours(conn, "aiqicha") > DAY_BATCH_OVERDUE_HOURS:
        jlog("catchup: aiqicha overdue, running")
        from collectors import aiqicha
        aiqicha.run()


def do_collect(conn, cfg: dict, task: str, args: list[str]) -> dict:
    """跑一个采集渠道 + 轮末 Base 回写。"""
    if task == "pccz":
        h = cfg["poll"]["active_hours"]
        if not (h[0] <= datetime.now().hour < h[1]):
            jlog(f"pccz skipped: outside active hours {h}")
            return {"channel": "pccz", "skipped": "outside active hours"}
        from collectors import pccz
        r = pccz.run()
    elif task == "aiqicha":
        from collectors import aiqicha
        r = aiqicha.run(opt_limit(args))
    else:
        from collectors import rmfygg
        r = rmfygg.run(opt_limit(args))
    jlog(json.dumps(r, ensure_ascii=False))
    try:
        bw = base_write.run(task)
        jlog("base_write: " + json.dumps(bw, ensure_ascii=False))
    except Exception as e:  # 回写失败不影响采集结果
        jlog(f"base_write failed: {e}")
    return r


def main() -> None:
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return
    task = args[0]

    if task == "sync":
        do_sync()
        return

    cfg = lark_cli.load_config()
    conn = get_conn(cfg["db_path"])
    try:
        if task == "catchup":
            do_catchup(conn, cfg)
        elif task == "heartbeat":
            from heartbeat import run as hb_run
            jlog("heartbeat: " + json.dumps(hb_run(), ensure_ascii=False))
        elif task == "weekly":
            from weekly_report import run as weekly_run
            jlog("weekly: " + json.dumps(weekly_run(), ensure_ascii=False))
        elif task == "daily":
            from daily_digest import run as digest_run
            jlog("daily: " + json.dumps(digest_run(), ensure_ascii=False))
        elif task in COLLECT_TASKS:
            do_sync()  # 失败不阻断采集，用本地快照兜底
            print(json.dumps(do_collect(conn, cfg, task, args), ensure_ascii=False))
        else:
            print(f"unknown task: {task}\n{__doc__}")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
