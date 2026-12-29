# -*- coding: utf-8 -*-
"""周报配图：本周风险一图看懂 + 31 家主体风险全景（静态 PNG）。"""
from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Rectangle

from src.subagents.weekly_report.data import as_text, date_of, event_bucket, level_of, short_name

SURFACE = "#ffffff"
TEXT = "#191919"
TEXT2 = "#666666"
GRID = "#e8e8e8"
BLUE = "#257de0"
STATUS = {"P0": "#dc3c3d", "P1": "#f18a59", "P2": "#fbb315", "无": "#0aac23"}

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False


def _clean_ax(ax, grid_axis: str = "x") -> None:
    for s in ("top", "right", "left", "bottom"):
        ax.spines[s].set_visible(False)
    ax.tick_params(colors=TEXT2, labelsize=9, length=0)
    ax.xaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    if grid_axis == "y":
        ax.xaxis.grid(False)
        ax.yaxis.grid(True, color=GRID, linewidth=0.8)


def _date_list(start: str, end: str) -> list[str]:
    d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
    out = []
    while d0 <= d1:
        out.append(d0.isoformat())
        d0 += timedelta(days=1)
    return out


def make_dashboard(events: list[dict], t1: list[dict], start: str, end: str, out_path: Path, generated_at: str) -> None:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fig, axes = plt.subplots(2, 2, figsize=(12.2, 7.4))
    fig.patch.set_facecolor(SURFACE)
    fig.subplots_adjust(left=0.20, right=0.97, top=0.86, bottom=0.10, hspace=0.50, wspace=0.30)

    # (a) 按公司
    ax = axes[0][0]
    by_co = Counter(as_text(r.get("企业名称")) for r in events)
    items = sorted(by_co.items(), key=lambda x: (x[1], x[0]))
    names = [short_name(k) for k, _ in items] or ["本周无新增"]
    vals = [v for _, v in items] or [0]
    bars = ax.barh(names, vals, color=BLUE, height=0.56)
    for b, (k, v) in zip(bars, items):
        lv = "P1" if any(level_of(r) == "P1" for r in events if as_text(r.get("企业名称")) == k) else "P2"
        ax.text(v + max(vals) * 0.02 + 0.08, b.get_y() + b.get_height() / 2, f"{v} 起 · {lv}", va="center", fontsize=9, color=TEXT)
    ax.set_xlim(0, max(vals) + max(1.6, max(vals) * 0.35))
    ax.set_title(f"本周新增事件（去重后）按公司：{len(events)} 起", fontsize=12, color=TEXT, loc="left", pad=10, fontweight="bold")
    _clean_ax(ax)

    # (b) 按日期
    ax = axes[0][1]
    days = _date_list(start, end)
    labels = [d[5:] for d in days]
    by_day = Counter(date_of(r) for r in events)
    vals = [by_day.get(d, 0) for d in days]
    bars = ax.bar(labels, vals, color=BLUE, width=0.5)
    for b, v in zip(bars, vals):
        if v:
            ax.text(b.get_x() + b.get_width() / 2, v + 0.1, str(v), ha="center", fontsize=9, color=TEXT)
    ax.set_ylim(0, max(vals or [0]) + 1.2)
    ax.set_title("披露节奏：按事件日期", fontsize=12, color=TEXT, loc="left", pad=10, fontweight="bold")
    _clean_ax(ax, grid_axis="y")

    # (c) 事件类型
    ax = axes[1][0]
    by_type = Counter(event_bucket(r) for r in events)
    label_map = {"终本": "终本案件", "裁判文书": "裁判文书/法院公告", "开庭": "开庭公告"}
    items = sorted(((label_map.get(k, k), v) for k, v in by_type.items()), key=lambda x: x[1])
    if not items:
        items = [("无新增", 0)]
    bars = ax.barh([k for k, _ in items], [v for _, v in items], color=BLUE, height=0.5)
    for b, (_, v) in zip(bars, items):
        ax.text(v + max([v for _, v in items] + [1]) * 0.03 + 0.08, b.get_y() + b.get_height() / 2, f"{v} 起", va="center", fontsize=9.5, color=TEXT)
    ax.set_xlim(0, max([v for _, v in items] + [1]) + max(1.8, max(v for _, v in items) * 0.35))
    ax.set_title(f"事件类型：终本案件占 {by_type.get('终本', 0)}/{len(events)}", fontsize=12, color=TEXT, loc="left", pad=10, fontweight="bold")
    _clean_ax(ax)

    # (d) 当前最高风险分布
    ax = axes[1][1]
    order = ["P0", "P1", "P2", "无"]
    cnt = Counter((r.get("当前最高风险") or ["无"])[0] if isinstance(r.get("当前最高风险"), list) else (r.get("当前最高风险") or "无") for r in t1)
    vals = [cnt.get(k, 0) for k in order]
    bars = ax.barh(order[::-1], vals[::-1], color=[STATUS[k] for k in order[::-1]], height=0.55)
    for b, v in zip(bars, vals[::-1]):
        ax.text(v + 0.2, b.get_y() + b.get_height() / 2, f"{v} 家", va="center", fontsize=9.5, color=TEXT)
    ax.set_xlim(0, max(vals + [1]) + 2.2)
    ax.set_title(f"{len(t1)} 家主体当前最高风险：P0 {cnt.get('P0', 0)} 家", fontsize=12, color=TEXT, loc="left", pad=10, fontweight="bold")
    _clean_ax(ax)

    fig.text(0.04, 0.955, "本周风险一图看懂", fontsize=18, color=TEXT, fontweight="bold")
    fig.text(0.04, 0.925, f"统计周期 {start} ~ {end} · 数据截至 {generated_at} · 来源：T1/T2 台账", fontsize=9.5, color=TEXT2)
    fig.text(0.04, 0.025, "注：事件按公司+案号去重；P1/P2 为台账严重度；风险等级为 T1 当前最高风险快照。来源为法院公告网(rmfygg)的执行/裁判类记录属公告近似口径，非官方全量明细。", fontsize=8.5, color=TEXT2)
    fig.savefig(out_path, dpi=170, facecolor=SURFACE)
    plt.close(fig)


def make_panorama(events: list[dict], t1: list[dict], start: str, end: str, out_path: Path, generated_at: str) -> None:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    new_cnt = Counter(as_text(r.get("企业名称")) for r in events)
    order_risk = {"P0": 0, "P1": 1, "P2": 2, "无": 3}
    rows = []
    for r in t1:
        name = as_text(r.get("企业名称"))
        risk = (r.get("当前最高风险") or ["无"])[0] if isinstance(r.get("当前最高风险"), list) else (r.get("当前最高风险") or "无")
        total = r.get("异常总条数")
        rows.append((order_risk.get(risk, 9), -new_cnt.get(name, 0), name, risk, new_cnt.get(name, 0), total if total is not None else 0))
    rows.sort()

    cols = 5
    n = len(rows)
    nrows = max(1, (n + cols - 1) // cols)
    fig = plt.figure(figsize=(12.2, 0.98 + nrows * 1.12))
    fig.patch.set_facecolor(SURFACE)
    ax = fig.add_axes([0.02, 0.06, 0.96, 0.82])
    ax.set_xlim(0, cols)
    ax.set_ylim(0, nrows)
    ax.axis("off")

    for i, (_, _, name, risk, new, total) in enumerate(rows):
        col, row = i % cols, i // cols
        x, y = col + 0.04, nrows - row - 0.96
        w, h = 0.92, 0.86
        highlight = new > 0
        ax.add_patch(
            FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.012,rounding_size=0.03",
                           linewidth=1.6 if highlight else 0.9,
                           edgecolor=STATUS.get(risk, "#cccccc") if highlight else "#e3e3e3",
                           facecolor="#fffaf8" if highlight else "#ffffff", zorder=1)
        )
        ax.add_patch(Rectangle((x, y), 0.045, h, color=STATUS.get(risk, "#cccccc"), zorder=2, linewidth=0))
        ax.text(x + 0.10, y + h - 0.20, short_name(name), fontsize=9.6, color=TEXT, fontweight="bold" if highlight else "normal", va="center")
        ax.text(x + 0.10, y + h - 0.47, f"{risk} · 异常 {total} 条", fontsize=8.4,
                color=STATUS.get(risk, TEXT2) if risk != "P2" else "#8a5a00", va="center")
        if new > 0:
            ax.add_patch(FancyBboxPatch((x + w - 0.32, y + 0.10), 0.26, 0.22, boxstyle="round,pad=0.01,rounding_size=0.04",
                                        facecolor="#dc3c3d", edgecolor="none", zorder=3))
            ax.text(x + w - 0.19, y + 0.21, f"本周 +{new}", fontsize=7.6, color="white", ha="center", va="center", zorder=4)
        else:
            ax.text(x + w - 0.06, y + 0.21, "本周无新增", fontsize=7.4, color="#9a9a9a", ha="right", va="center")

    fig.text(0.04, 0.955, f"{len(t1)} 家监测主体风险全景", fontsize=18, color=TEXT, fontweight="bold")
    fig.text(0.04, 0.925, f"按当前最高风险排序 · 红框/红色角标 = 本周有新增事件 · 统计周期 {start} ~ {end} · 数据截至 {generated_at}", fontsize=9.5, color=TEXT2)
    lx = 0.04
    for k, label in [("P0", "P0 高"), ("P1", "P1 中高"), ("P2", "P2 中"), ("无", "无异常")]:
        fig.patches.append(plt.Circle((lx, 0.035), 0.006, color=STATUS[k], transform=fig.transFigure, figure=fig))
        fig.text(lx + 0.012, 0.026, label, fontsize=8.6, color=TEXT2)
        lx += 0.11
    fig.text(0.50, 0.026, "注：风险等级取 T1 当前最高风险快照；异常条数为 T1 异常总条数。", fontsize=8.2, color=TEXT2)
    fig.savefig(out_path, dpi=170, facecolor=SURFACE)
    plt.close(fig)
