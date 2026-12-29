# -*- coding: utf-8 -*-
"""爱企查（aiqicha.baidu.com）在线适配器 —— 查询型，纯 requests + 登录 cookie。

移植自哨兵 collectors/aiqicha.py，改造为「只采集、只产出 RawItem」：

监控语义（总量 delta，因免费账号查不到司法明细）：
  每家企业每轮取 (self_risk, union_risk, open_status)，与本地快照 aqc_snapshot 比对：
  - open_status 变更（存续→注销/吊销/迁出）→ status_change
  - self_risk 变化 → risk_change（明细归因需 VIP，卡片注明）
  - 无变化 → 只更新快照，不产事件

⚠️ 快照写在本地 risk_monitor.db 的 aqc_snapshot 表，由本适配器负责读写。
这是唯一需要写本地库的适配器，因为 delta 必须跨运行比对。

cookie 来源：Playwright 持久 profile（chrome-profiles/aiqicha）。
headless 会被百度「调试窗口」检测拦截，但 requests+cookie 完全畅通。
"""
from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import Any

from src.common.pace import PaceState

from .base import CollectResult, RawItem

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

SNAPSHOT_SCHEMA = """
CREATE TABLE IF NOT EXISTS aqc_snapshot (
  entity_name TEXT PRIMARY KEY,
  self_risk INTEGER,
  union_risk INTEGER,
  open_status TEXT,
  pid TEXT,
  reg_no TEXT,
  updated_at TEXT
);
"""


def _profile_dir(cfg: dict) -> Path:
    p = cfg.get("sources", {}).get("aiqicha_profile") or "chrome-profiles/aiqicha"
    return Path(p)


def export_cookies(profile: Path) -> list[dict]:
    """从 Playwright 持久 profile 导出登录 cookie（含 BDUSS）。"""
    from playwright.sync_api import sync_playwright

    profile.mkdir(parents=True, exist_ok=True)
    pw = sync_playwright().start()
    ctx = pw.chromium.launch_persistent_context(
        str(profile), headless=True, args=["--no-proxy-server"], user_agent=UA, locale="zh-CN"
    )
    try:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://aiqicha.baidu.com/", timeout=45000, wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        return ctx.storage_state().get("cookies", [])
    finally:
        ctx.close()
        pw.stop()


def make_session(profile: Path):
    import requests

    cookies = export_cookies(profile)
    if not cookies:
        return None
    sess = requests.Session()
    for c in cookies:
        sess.cookies.set(c["name"], c["value"], domain=c.get("domain", ".baidu.com"))
    sess.headers.update({"User-Agent": UA, "Referer": "https://aiqicha.baidu.com/"})
    return sess


def search_company(sess, name: str) -> dict[str, Any] | None:
    """搜索并精确匹配企业。返回 {pid,self_risk,union_risk,open_status,reg_no,logged_in}。

    返回 None 表示页面结构无法解析（视为失败）；精确匹配不到时返回 pid='' 的条目。
    """
    r = sess.get("https://aiqicha.baidu.com/s?q=" + urllib.parse.quote(name), timeout=25)
    h = r.text
    marker = "window.pageData = "
    i = h.find(marker)
    if i < 0:
        return None
    try:
        d = json.JSONDecoder().raw_decode(h[i + len(marker):])[0]
    except Exception:  # noqa: BLE001
        return None
    rl = (d.get("result") or {}).get("resultList") or []
    for ent in rl:
        title = (ent.get("titleName") or "").replace("<em>", "").replace("</em>", "")
        if title == name:
            risk = ent.get("risk") or {}
            return {
                "pid": ent.get("pid", ""),
                "self_risk": risk.get("selfRiskTotal"),
                "union_risk": risk.get("unionRiskTotal"),
                "open_status": ent.get("openStatus", ""),
                "reg_no": ent.get("regNo", ""),
                "logged_in": d.get("isLogin"),
            }
    return {
        "pid": "",
        "self_risk": None,
        "union_risk": None,
        "open_status": "",
        "reg_no": "",
        "logged_in": d.get("isLogin"),
    }


def _prev_snapshot(conn, name: str) -> dict | None:
    if conn is None:
        return None
    row = conn.execute(
        "SELECT self_risk, union_risk, open_status FROM aqc_snapshot WHERE entity_name=?",
        (name,),
    ).fetchone()
    return dict(row) if row else None


def _save_snapshot(conn, name: str, info: dict, at: str) -> None:
    if conn is None:
        return
    conn.execute(
        """INSERT INTO aqc_snapshot(entity_name, self_risk, union_risk, open_status,
                                   pid, reg_no, updated_at)
           VALUES(?,?,?,?,?,?,?)
           ON CONFLICT(entity_name) DO UPDATE SET
             self_risk=excluded.self_risk, union_risk=excluded.union_risk,
             open_status=excluded.open_status, pid=excluded.pid,
             reg_no=excluded.reg_no, updated_at=excluded.updated_at""",
        (
            name,
            info.get("self_risk"),
            info.get("union_risk"),
            info.get("open_status") or "",
            info.get("pid") or "",
            info.get("reg_no") or "",
            at,
        ),
    )
    conn.execute(
        "UPDATE entities SET open_status=? WHERE name=?",
        (info.get("open_status") or "", name),
    )
    # 不在这里单独 commit：由 orchestrator 在事件入库后统一 commit，
    # 避免快照已推进而事件未落库导致变更永久丢失。


def collect(
    cfg: dict,
    entities: list[dict],
    pace: PaceState,
    conn=None,
    today: str = "",
) -> CollectResult:
    items: list[RawItem] = []
    errs: list[str] = []
    ok_n = 0

    if conn is not None:
        conn.executescript(SNAPSHOT_SCHEMA)
        conn.commit()

    profile = _profile_dir(cfg)
    try:
        sess = make_session(profile)
    except Exception as e:  # noqa: BLE001
        return CollectResult("aiqicha", [], "failed", f"cookie 导出失败: {e}")
    if sess is None:
        return CollectResult("aiqicha", [], "failed", "cookie 为空，需先人工扫码登录")

    at = today or __import__("datetime").datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    for ent in entities:
        if (ent.get("status") or "active") != "active":
            continue
        if pace.should_stop("aiqicha"):
            errs.append("连续无效页达阈值，本轮停手")
            break
        if pace.quota_left("aiqicha") <= 0:
            errs.append("日配额已用尽，欠账顺延次日")
            break
        name = ent.get("name", "")
        if not name:
            continue
        pace.wait("aiqicha")
        try:
            info = search_company(sess, name)
        except Exception as e:  # noqa: BLE001
            pace.record("aiqicha", valid=False)
            errs.append(f"{name}: {e}")
            continue
        if info is None:
            pace.record("aiqicha", valid=False)
            errs.append(f"{name}: 页面结构不可解析")
            continue
        pace.record("aiqicha", valid=True)
        ok_n += 1

        if not info.get("pid") or info.get("self_risk") is None:
            continue  # 无精确匹配主体，静默

        prev = _prev_snapshot(conn, name)
        _save_snapshot(conn, name, info, at)
        if prev is None:
            continue  # 首扫只建基线，不报

        detail_url = f"https://aiqicha.baidu.com/company_detail_{info['pid']}"
        day = at[:10]

        # 主体资格变更（P0）
        p_status, c_status = prev.get("open_status") or "", info.get("open_status") or ""
        if p_status and c_status and p_status != c_status:
            items.append(
                RawItem(
                    source="aiqicha",
                    source_id=f"aqc_status_{name}_{day}_{p_status}_{c_status}",
                    title=f"存续状态变更：{p_status} → {c_status}｜{name}",
                    occur_date=day,
                    url=detail_url,
                    raw_text=f"{name} 存续状态由 {p_status} 变更为 {c_status}",
                    extra={
                        "announcement_type": "存续状态变更",
                        "change_type": "status_change",
                        "before": p_status,
                        "after": c_status,
                        "reg_no": info.get("reg_no", ""),
                    },
                )
            )
            continue

        # 风险总量变动（P1）
        p_risk, c_risk = prev.get("self_risk"), info.get("self_risk")
        if p_risk is not None and c_risk is not None and int(p_risk) != int(c_risk):
            delta = int(c_risk) - int(p_risk)
            items.append(
                RawItem(
                    source="aiqicha",
                    source_id=f"aqc_risk_{name}_{day}_{p_risk}_{c_risk}",
                    title=f"自身风险 {p_risk} → {c_risk}（{delta:+d}）｜{name}",
                    occur_date=day,
                    url=detail_url,
                    raw_text=(
                        f"{name} 自身风险由 {p_risk} 变为 {c_risk}（{delta:+d}）；"
                        f"关联风险 {prev.get('union_risk')} → {info.get('union_risk')}"
                    ),
                    extra={
                        "announcement_type": "风险总量变动",
                        "change_type": "risk_change",
                        "before": str(p_risk),
                        "after": str(c_risk),
                        "delta": delta,
                        "union_before": prev.get("union_risk"),
                        "union_after": info.get("union_risk"),
                        "reg_no": info.get("reg_no", ""),
                    },
                )
            )

    status = "ok" if not errs else ("partial" if ok_n else "failed")
    return CollectResult("aiqicha", items, status, "; ".join(errs)[:500])
