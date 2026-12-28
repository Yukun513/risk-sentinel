# -*- coding: utf-8 -*-
"""风控哨兵·统一任务入口（所有 schtasks 任务调这个）。

用法：
    python -X utf8 run_task.py sync                      # 清单同步（各任务启动时自动带跑）
    python -X utf8 run_task.py pccz                      # 破产网轮询一轮
    python -X utf8 run_task.py rmfygg [--limit N]        # 法院公告网日批
    python -X utf8 run_task.py catchup                   # 开机兜底：各渠道超时效先补
"""
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import notifier  # noqa: E402
import watchlist  # noqa: E402

CONFIG_PATH = Path(r"D:\risk-sentinel\config.json")


def jlog(msg: str):
    notifier.log(msg)


def do_sync() -> bool:
    r = watchlist.sync()
    if r.get("ok"):
        jlog(f"sync: +{r['added']} ~{r['updated']} active={r['active_total']}")
        return True
    jlog(f"sync failed: {r.get('error')}")
    return False


def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return
    task = args[0]
    if task != "catchup" and task != "sync":
        pass  # 采集任务启动时顺带同步清单（失败不阻断采集，用本地快照兜底）

    if task == "sync":
        do_sync()
        return

    from bootstrap import get_conn
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    conn = get_conn(cfg["db_path"])

    def last_ok_age_hours(channel: str) -> float:
        row = conn.execute(
            "SELECT MAX(ended_at) FROM runs WHERE channel=? AND status IN ('ok','partial')",
            (channel,)).fetchone()[0]
        if not row:
            return 1e9
        d = datetime.strptime(row[:19], "%Y-%m-%d %H:%M:%S")
        return (datetime.now() - d).total_seconds() / 3600

    if task == "catchup":
        max_age = cfg["poll"]["max_age_hours"]
        from collectors import pccz
        if last_ok_age_hours("pccz") > max_age:
            jlog("catchup: pccz overdue, running")
            pccz.run()
        rmf = last_ok_age_hours("rmfygg")
        if rmf > 26:  # 日批超一天半未成
            jlog(f"catchup: rmfygg overdue ({rmf:.0f}h), running")
            from collectors import rmfygg
            rmfygg.run()
        aqc = last_ok_age_hours("aiqicha")
        if aqc > 26:
            jlog(f"catchup: aiqicha overdue ({aqc:.0f}h), running")
            from collectors import aiqicha
            aiqicha.run()
        return

    if task == "heartbeat":
        import json as _json
        from heartbeat import run as hb_run
        r = hb_run()
        jlog("heartbeat: " + _json.dumps(r, ensure_ascii=False))
        return

    if task == "weekly":
        import json as _json
        from weekly_report import run as wr_run
        r = wr_run()
        jlog("weekly: " + _json.dumps(r, ensure_ascii=False))
        return

    if task == "daily":
        from daily_digest import run as digest_run
        import json as _json
        r = digest_run()
        jlog("daily: " + _json.dumps(r, ensure_ascii=False))
        return

    if task in ("pccz", "rmfygg", "aiqicha"):
        if task == "pccz":
            h = cfg["poll"]["active_hours"]
            if not (h[0] <= datetime.now().hour < h[1]):
                jlog(f"pccz skipped: outside active hours {h}")
                return
        do_sync()  # 失败不阻断
        if task == "pccz":
            from collectors import pccz
            r = pccz.run()
        elif task == "aiqicha":
            from collectors import aiqicha
            limit = int(args[args.index("--limit") + 1]) if "--limit" in args else None
            r = aiqicha.run(limit)
        else:
            from collectors import rmfygg
            limit = int(args[args.index("--limit") + 1]) if "--limit" in args else None
            r = rmfygg.run(limit)
        jlog(json.dumps(r, ensure_ascii=False))
        try:
            import base_write
            bw = base_write.run(task)
            jlog("base_write: " + json.dumps(bw, ensure_ascii=False))
        except Exception as e:
            jlog(f"base_write failed: {e}")
        print(json.dumps(r, ensure_ascii=False))
    conn.close()


if __name__ == "__main__":
    main()
