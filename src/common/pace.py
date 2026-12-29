# -*- coding: utf-8 -*-
"""查询节奏纪律（移植自哨兵 pace.py，改为无全局状态、由调用方传 conn）。

设计要点：
- 无模块级可变状态：间隔计时器由调用方持有 PaceState 实例，便于测试与复用。
- 台账落 source_state（新架构已有的表），不另建 scan_state。
- 铁律：空数据 ≠ 无风险。无效页一律计入无效计数，绝不据此判定「无风险」。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from .timeutil import now_iso

# 查询型渠道：受最小间隔与日配额约束
PACED_CHANNELS = ("pccz", "rmfygg", "aiqicha")


@dataclass
class PaceState:
    """采集节奏状态。传入 conn + day 时，日查询计数落 SQLite 跨进程持久化。"""

    interval_sec: float = 20.0
    max_consecutive_invalid: int = 2
    daily_limit: int = 60
    conn: object | None = None
    day: str = ""
    interval_overrides: dict[str, float] = field(default_factory=dict)
    limit_overrides: dict[str, int] = field(default_factory=dict)
    _last_query: dict[str, float] = field(default_factory=dict)
    _invalid_streak: dict[str, int] = field(default_factory=dict)
    query_count: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.conn is not None and self.day:
            self.conn.execute(
                """CREATE TABLE IF NOT EXISTS pace_daily(
                     day TEXT, channel TEXT, cnt INTEGER DEFAULT 0,
                     PRIMARY KEY(day, channel))"""
            )
            self.conn.commit()
            for r in self.conn.execute(
                "SELECT channel, cnt FROM pace_daily WHERE day=?", (self.day,)
            ).fetchall():
                self.query_count[r[0]] = int(r[1])

    def wait(self, channel: str) -> None:
        if channel not in PACED_CHANNELS:
            return
        last = self._last_query.get(channel)
        interval = self.interval_overrides.get(channel, self.interval_sec)
        if last is not None:
            remain = interval - (time.monotonic() - last)
            if remain > 0:
                time.sleep(remain)
        self._last_query[channel] = time.monotonic()

    def record(self, channel: str, valid: bool) -> None:
        self.query_count[channel] = self.query_count.get(channel, 0) + 1
        if self.conn is not None and self.day:
            self.conn.execute(
                """INSERT INTO pace_daily(day, channel, cnt) VALUES(?,?,1)
                   ON CONFLICT(day, channel) DO UPDATE SET cnt = cnt + 1""",
                (self.day, channel),
            )
            self.conn.commit()
        if channel not in PACED_CHANNELS:
            return
        self._invalid_streak[channel] = 0 if valid else self._invalid_streak.get(channel, 0) + 1

    def should_stop(self, channel: str) -> bool:
        """连续无效页达阈值 → 判定为站点异常/被拦，本轮停手。"""
        if channel not in PACED_CHANNELS:
            return False
        return self._invalid_streak.get(channel, 0) >= self.max_consecutive_invalid

    def quota_left(self, channel: str) -> int:
        limit = self.limit_overrides.get(channel, self.daily_limit)
        return max(0, limit - self.query_count.get(channel, 0))

    def notes(self, channel: str) -> dict:
        return {
            "queried": self.query_count.get(channel, 0),
            "invalid_streak": self._invalid_streak.get(channel, 0),
        }


def touch_source_state(conn, source: str, status: str, error: str = "", count: int = 0) -> None:
    """记录采集源最近一次运行状态（新架构 source_state 表）。"""
    conn.execute(
        """INSERT INTO source_state(source, last_run_at, last_status, last_error, last_count)
           VALUES(?,?,?,?,?)
           ON CONFLICT(source) DO UPDATE SET
             last_run_at=excluded.last_run_at,
             last_status=excluded.last_status,
             last_error=excluded.last_error,
             last_count=excluded.last_count""",
        (source, now_iso(), status, error, count),
    )
    conn.commit()
