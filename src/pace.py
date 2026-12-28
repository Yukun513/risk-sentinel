# -*- coding: utf-8 -*-
"""风控哨兵·限频与用量纪律（唯一原件，仿 brf qcc_pace.py 模式）。

台账落 SQLite runs/scan_state 表（跨运行共享，不写任务本地 JSON）。
铁律：空数据 ≠ 无风险——无效页一律记 empty，绝不据此写「无风险」。

用法：
    import pace
    pace.pre_check("zxgk", want=40)          # 日配额判限
    for c in batch:
        pace.wait_query("zxgk")              # 查询间隔
        ...采集...
        pace.record_query("zxgk", company_id, valid=...)
        if pace.hit_invalid_stop("zxgk"): break   # 连续无效停手
"""
import json
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from bootstrap import get_conn  # noqa: E402

CONFIG_PATH = Path(r"D:\risk-sentinel\config.json")

CST = timezone(timedelta(hours=8))

_last_query_time: dict[str, float] = {}
_invalid_streak: dict[str, int] = {}


def cfg() -> dict:
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def daily_limit(channel: str) -> int:
    """渠道级日批上限：channel_daily_max 可按渠道覆盖默认 daily_batch_max。"""
    p = cfg()["pace"]
    return int((p.get("channel_daily_max") or {}).get(channel, p["daily_batch_max"]))


def _pace_channel(channel: str) -> str:
    """查询型渠道受节奏纪律；pccz 现为逐企业搜索也纳入。"""
    return channel if channel in ("zxgk", "creditchina", "gsxt", "aiqicha",
                                  "rmfygg", "pccz") else ""


def now_cst() -> datetime:
    return datetime.now(CST)


def day_key(dt: datetime | None = None) -> str:
    return (dt or now_cst()).strftime("%Y-%m-%d")


def pre_check(conn: sqlite3.Connection, channel: str, want: int = 1) -> tuple[bool, str]:
    """日批配额判限：单渠道单日有效+无效查询合计 ≤ daily_batch_max。"""
    ch = _pace_channel(channel)
    if not ch:
        return True, "poll channel: no quota"
    day = day_key()
    dmax = daily_limit(channel)
    today_n = count_today(conn, channel)
    if today_n + want > dmax:
        return False, f"{channel} 日配额 {today_n}/{dmax} 已满——欠账顺延次日"
    return True, f"{channel} 今日 {today_n}/{dmax}"


def count_today(conn: sqlite3.Connection, channel: str) -> int:
    """今日已查企业数（含无效页），实时来源 scan_state 落账。"""
    day = day_key()
    row = conn.execute(
        "SELECT COUNT(*) FROM scan_state WHERE channel=? AND last_ok_date=?",
        (channel, day),
    ).fetchone()
    return row[0] if row else 0


def wait_query(channel: str) -> None:
    """查询型渠道最小间隔（默认 20s）。"""
    ch = _pace_channel(channel)
    if not ch:
        return
    gap = cfg()["pace"]["query_interval_sec"]
    last = _last_query_time.get(ch)
    if last is not None:
        remain = gap - (time.monotonic() - last)
        if remain > 0:
            time.sleep(remain)
    _last_query_time[ch] = time.monotonic()


def record_query(conn: sqlite3.Connection, channel: str, company_id: int,
                 valid: bool) -> None:
    """落企业级滚动台账；连续无效页计数驱动停手。"""
    day = day_key()
    conn.execute(
        "INSERT INTO scan_state(company_id, channel, last_ok_date, last_result) "
        "VALUES(?,?,?,?) ON CONFLICT(company_id, channel) DO UPDATE SET "
        "last_ok_date=excluded.last_ok_date, last_result=excluded.last_result",
        (company_id, channel, day, "ok" if valid else "empty"),
    )
    conn.commit()
    ch = _pace_channel(channel)
    if not ch:
        return
    _invalid_streak[ch] = 0 if valid else _invalid_streak.get(ch, 0) + 1


def hit_invalid_stop(channel: str) -> bool:
    """连续 2 家无效页 → 本轮停手（查询型渠道）。"""
    ch = _pace_channel(channel)
    if not ch:
        return False
    n = cfg()["pace"]["stop_after_consecutive_invalid"]
    return _invalid_streak.get(ch, 0) >= n


def due_companies(conn: sqlite3.Connection, channel: str,
                  limit: int | None = None, skip_today: bool = False) -> list[sqlite3.Row]:
    """滚动批选取：最久未有效查询的 active 企业优先（欠账优先）。

    skip_today=True 时排除当天已查过的企业（给“当天补齐”型任务用，避免重复请求）。
    """
    where = "c.status='active'"
    params: list = [channel]
    if skip_today:
        where += " AND (s.last_ok_date IS NULL OR s.last_ok_date <> ?)"
        params.append(day_key())
    params.append(limit or daily_limit(channel))
    q = conn.execute(
        "SELECT c.id, c.name, COALESCE(s.last_ok_date, '1970-01-01') AS last_ok "
        "FROM companies c LEFT JOIN scan_state s "
        "  ON s.company_id = c.id AND s.channel = ? "
        f"WHERE {where} "
        "ORDER BY last_ok ASC, c.id ASC LIMIT ?",
        params,
    )
    return q.fetchall()
