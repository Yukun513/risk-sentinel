# -*- coding: utf-8 -*-
"""周报子 Agent 入口：拉数据 → 去重 → 出图 → 写报告 → 发布飞书 → 发链接。"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from pathlib import Path

from src.common.runtime import REPO_ROOT, load_config
from src.common.timeutil import now_cst
from src.subagents.weekly_report import charts, data, publisher, report


def period_from_week(week: str) -> tuple[str, str, str]:
    m = re.fullmatch(r"(\d{4})-?W(\d{1,2})", week.strip(), re.I)
    if not m:
        raise ValueError(f"无效周格式: {week}（示例 2026-W52）")
    y, w = int(m.group(1)), int(m.group(2))
    mon = date.fromisocalendar(y, w, 1)
    return mon.isoformat(), (mon + timedelta(days=6)).isoformat(), f"{y}-W{w:02d}"


def resolve_period(week: str | None = None, start: str | None = None, end: str | None = None, today: date | None = None) -> tuple[str, str, str]:
    if week:
        return period_from_week(week)
    if start or end:
        if not (start and end):
            raise ValueError("--start 和 --end 需同时提供")
        return start, end, f"{start}_{end}"
    today = today or now_cst().date()
    s = today - timedelta(days=6)
    return s.isoformat(), today.isoformat(), f"{s.isoformat()}_{today.isoformat()}"


def _rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return str(path)


def run(
    week: str | None = None,
    start: str | None = None,
    end: str | None = None,
    publish: bool = False,
    send: bool = False,
    offline: bool = False,
    cfg_path: str | None = None,
    generated_at: str | None = None,
    out_dir: Path | None = None,
    t1_rows: list[dict] | None = None,
    t2_rows: list[dict] | None = None,
    t3_rows: list[dict] | None = None,
) -> dict:
    cfg = load_config(cfg_path)
    s, e, key = resolve_period(week, start, end)
    generated_at = generated_at or now_cst().strftime("%Y-%m-%d %H:%M")
    reports_dir = Path(out_dir) if out_dir else REPO_ROOT / "reports"
    reports_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = REPO_ROOT / "data" / "weekly" / key
    cache_dir.mkdir(parents=True, exist_ok=True)

    if t1_rows is None:
        t1_path = cache_dir / "t1.ndjson"
        if offline:
            t1_rows = data.load_cached(t1_path)
        else:
            t1_rows = data.fetch_table(cfg, "t1", t1_path)
    if t2_rows is None:
        t2_path = cache_dir / "t2.ndjson"
        if offline:
            t2_rows = data.load_cached(t2_path)
        else:
            t2_rows = data.fetch_table(cfg, "t2", t2_path)
    if t3_rows is None:
        for k in ("t3", "T3"):
            if k in (cfg.get("feishu", {}).get("tables") or {}):
                t3_path = cache_dir / "t3.ndjson"
                if offline:
                    if t3_path.exists():
                        t3_rows = data.load_cached(t3_path)
                else:
                    try:
                        t3_rows = data.fetch_table(cfg, k, t3_path)
                    except Exception:
                        t3_rows = []
                break

    window_rows = data.filter_window(t2_rows, s, e)
    events = data.sort_events(data.dedupe(window_rows))

    chart_dir = reports_dir / "charts"
    dash_path = chart_dir / f"{key}_dashboard.png"
    pano_path = chart_dir / f"{key}_panorama.png"
    charts.make_dashboard(events, t1_rows, s, e, dash_path, generated_at)
    charts.make_panorama(events, t1_rows, s, e, pano_path, generated_at)

    md = report.build_report(
        t1_rows, t2_rows, events, s, e, generated_at,
        chart_dashboard=_rel(dash_path),
        chart_panorama=_rel(pano_path),
        t3_rows=t3_rows,
    )
    md_path = reports_dir / f"关联企业重大事项变化周报_{key}.md"
    md_path.write_text(md, encoding="utf-8")

    result = {
        "period_key": key,
        "start": s,
        "end": e,
        "generated_at": generated_at,
        "entities": len(t1_rows),
        "window_records": len(window_rows),
        "events": len(events),
        "companies": len({data.as_text(r.get("企业名称")) for r in events}),
        "report_path": str(md_path),
        "chart_dashboard": str(dash_path),
        "chart_panorama": str(pano_path),
        "published": False,
        "doc_url": "",
        "message_id": "",
    }

    if publish:
        title = f"关联企业重大事项变化周报（{s} ~ {e}）"
        state = publisher.load_state()
        doc_id = (state.get(key) or {}).get("doc_id")
        pub = publisher.publish_doc(title, md_path, doc_id=doc_id)
        result.update({"published": True, "doc_id": pub.get("document_id"), "doc_url": pub.get("url"), "doc_action": pub.get("action")})
        publisher.record_report(
            key,
            {
                "doc_id": pub.get("document_id"),
                "url": pub.get("url"),
                "start": s,
                "end": e,
                "generated_at": generated_at,
                "companies": result["companies"],
                "events": result["events"],
            },
        )
        if send and pub.get("url"):
            text = (
                f"合作主体风险监测 · 周报已生成\n"
                f"{title}\n"
                f"本周 {result['entities']} 家主体中 {result['companies']} 家有新增，共 {result['events']} 起事件。\n"
                f"{pub['url']}"
            )
            try:
                msg = publisher.send_text(cfg, text)
                result["message_id"] = msg.get("message_id", "")
            except Exception as ex:  # 发送失败不影响文档产出
                result["send_error"] = str(ex)
    return result
