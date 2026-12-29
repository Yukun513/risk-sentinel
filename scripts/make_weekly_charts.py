# -*- coding: utf-8 -*-
"""生成《关联企业重大事项变化周报》配图（静态 PNG，供飞书文档插图）。

输入：data/_t1_now.ndjson（T1 企业总表）、data/_t2_now.ndjson（T2 异常总表）
输出：reports/charts/weekly_dashboard.png、reports/charts/risk_panorama.png
"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyBboxPatch, Rectangle

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports" / "charts"
OUT.mkdir(parents=True, exist_ok=True)

START, END = "2026-12-21", "2026-12-27"

# ---- design tokens（dataviz 参考调色板）----
SURFACE = "#ffffff"
TEXT = "#191919"
TEXT2 = "#666666"
GRID = "#e8e8e8"
BLUE = "#257de0"
STATUS = {"P0": "#dc3c3d", "P1": "#f18a59", "P2": "#fbb315", "无": "#0aac23"}

plt.rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei"]
plt.rcParams["axes.unicode_minus"] = False


def _date(r: dict) -> str:
    v = r.get("事件日期")
    if isinstance(v, list):
        v = v[0] if v else None
    return v[:10] if isinstance(v, str) else ""


def _lvl(r: dict) -> str:
    v = r.get("严重度")
    if isinstance(v, list):
        return v[0] if v else ""
    return str(v or "")


import re


def _valid_case(text: str) -> str:
    """提取有效案号；过滤「不动产证明」等非案号字段。"""
    if not text:
        return ""
    m = re.search(r"[（(]\s*(\d{4})\s*[）)]\s*([^\s，,；;]{2,24}?号)", text)
    if not m:
        return ""
    body = m.group(2)
    if "证明" in body:
        return ""
    return f"{m.group(1)}{body}"


def _dedupe(rows: list[dict]) -> list[dict]:
    """按 公司+日期+事件类型 归并；同组内有效案号>=2 时保留多个案件，否则合并为一条。"""
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        t = r.get("事件二级") or ""
        if "终本" in t:
            bucket = "终本"
        elif "开庭" in t:
            bucket = "开庭"
        else:
            bucket = "裁判文书"
        groups[(r.get("企业名称"), _date(r), bucket)].append(r)

    out: list[dict] = []
    for key, recs in groups.items():
        by_case: dict[str, dict] = {}
        no_case: list[dict] = []
        for r in recs:
            c = _valid_case(r.get("案号/文号") or "") or _valid_case(str(r.get("事件摘要") or ""))
            if c:
                by_case.setdefault(c, r)
            else:
                no_case.append(r)
        if len(by_case) >= 2:
            out.extend(by_case.values())
            # 同组无案号的记录视为重复来源，不再单列
        elif len(by_case) == 1:
            out.append(next(iter(by_case.values())))
        else:
            out.append(no_case[0])
    return out


SHORT = {
    "朗基地产集团有限公司": "朗基地产集团",
    "成都朗博企业管理有限公司": "成都朗博",
    "成都中电投资管理有限公司": "成都中电投资",
    "成都朗基恒兴建设集团有限公司": "成都朗基恒兴建设",
    "成都市望锦汇地产有限公司": "成都市望锦汇地产",
    "成都朗基恒泰商业管理有限公司": "成都朗基恒泰商管",
    "成都朗淮企业管理有限公司": "成都朗淮",
    "成都朗吉企业管理有限公司": "成都朗吉",
    "陕西大江置业有限公司": "陕西大江置业",
    "成都创享朗鸿企业管理中心（有限合伙）": "成都创享朗鸿",
    "成都奥源投资管理有限公司": "成都奥源投资",
    "四川朗鸿房地产开发有限公司": "四川朗鸿房地产",
    "宁波远懿昌邦投资管理合伙企业（有限合伙）": "宁波远懿昌邦",
    "宁波梅山保税港区桓志企业管理咨询有限公司": "宁波梅山桓志",
    "深圳忠瑞投资发展有限公司": "深圳忠瑞投资",
    "西安百益实业有限公司": "西安百益实业",
    "西安百益兴东置业有限公司": "西安百益兴东置业",
    "深圳市中鼎实业有限公司": "深圳市中鼎实业",
    "上海协信小镇建设发展有限公司": "上海协信小镇",
    "重庆嘉源企业管理咨询有限公司": "重庆嘉源企管",
    "佛澳城置业（佛山）有限公司": "佛澳城置业(佛山)",
    "佛澳城开发建设（佛山）有限公司": "佛澳城开发建设(佛山)",
    "重庆协信控股集团阿卡迪亚房地产开发有限公司": "重庆协信阿卡迪亚",
    "重庆远沃房地产开发有限公司": "重庆远沃房地产",
    "成都达悦实业有限公司": "成都达悦实业",
    "重庆朗同房地产开发有限公司": "重庆朗同房地产",
    "四川荃森实业股份有限公司": "四川荃森实业",
    "宁波远吉朗融投资管理合伙企业（有限合伙）": "宁波远吉朗融",
    "宁波梅山保税港区远灏企业管理咨询有限公司": "宁波梅山远灏",
    "重庆正弘朗源置业发展有限公司": "重庆正弘朗源置业",
    "成都市朗源房地产开发有限公司": "成都市朗源房地产",
}


def _clean_ax(ax, grid_axis="x"):
    for s in ("top", "right", "left", "bottom"):
        ax.spines[s].set_visible(False)
    ax.tick_params(colors=TEXT2, labelsize=9, length=0)
    ax.xaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    if grid_axis == "y":
        ax.xaxis.grid(False)
        ax.yaxis.grid(True, color=GRID, linewidth=0.8)


def make_dashboard(events: list[dict], t1: list[dict]):
    fig, axes = plt.subplots(2, 2, figsize=(12.2, 7.4))
    fig.patch.set_facecolor(SURFACE)
    fig.subplots_adjust(left=0.19, right=0.97, top=0.86, bottom=0.10, hspace=0.48, wspace=0.30)

    # (a) 按公司（去重事件）
    ax = axes[0][0]
    by_co = Counter(r["企业名称"] for r in events)
    items = sorted(by_co.items(), key=lambda x: x[1])
    names = [SHORT.get(k, k) for k, _ in items]
    vals = [v for _, v in items]
    bars = ax.barh(names, vals, color=BLUE, height=0.56)
    for b, (k, v) in zip(bars, items):
        lvl = "P1" if any(_lvl(r) == "P1" for r in events if r["企业名称"] == k) else "P2"
        ax.text(v + 0.12, b.get_y() + b.get_height() / 2, f"{v} 起 · {lvl}", va="center", fontsize=9, color=TEXT)
    ax.set_xlim(0, max(vals) + 1.6)
    ax.set_title("本周新增事件（去重后）按公司", fontsize=12, color=TEXT, loc="left", pad=10, fontweight="bold")
    _clean_ax(ax)

    # (b) 按日期
    ax = axes[0][1]
    dates = ["12-21", "12-22", "12-23", "12-24", "12-25"]
    by_day = Counter(_date(r)[5:] for r in events)
    vals = [by_day.get(d, 0) for d in dates]
    bars = ax.bar(dates, vals, color=BLUE, width=0.5)
    for b, v in zip(bars, vals):
        ax.text(b.get_x() + b.get_width() / 2, v + 0.12, str(v), ha="center", fontsize=10, color=TEXT)
    ax.set_ylim(0, max(vals) + 1.2)
    ax.set_title("披露节奏：12-23 最集中（4 起）", fontsize=12, color=TEXT, loc="left", pad=10, fontweight="bold")
    _clean_ax(ax, grid_axis="y")

    # (c) 事件类型
    ax = axes[1][0]
    by_type = Counter()
    for r in events:
        t = r.get("事件二级") or ""
        if "终本" in t:
            by_type["终本案件"] += 1
        elif "开庭" in t:
            by_type["开庭公告"] += 1
        else:
            by_type["裁判文书/法院公告"] += 1
    items = sorted(by_type.items(), key=lambda x: x[1])
    bars = ax.barh([k for k, _ in items], [v for _, v in items], color=BLUE, height=0.5)
    for b, (_, v) in zip(bars, items):
        ax.text(v + 0.15, b.get_y() + b.get_height() / 2, f"{v} 起", va="center", fontsize=9.5, color=TEXT)
    ax.set_xlim(0, max(by_type.values()) + 1.8)
    ax.set_title("事件类型：终本案件占 8/11", fontsize=12, color=TEXT, loc="left", pad=10, fontweight="bold")
    _clean_ax(ax)

    # (d) 31 家当前最高风险分布
    ax = axes[1][1]
    order = ["P0", "P1", "P2", "无"]
    cnt = Counter((r.get("当前最高风险") or ["无"])[0] for r in t1)
    vals = [cnt.get(k, 0) for k in order]
    bars = ax.barh(order[::-1], vals[::-1], color=[STATUS[k] for k in order[::-1]], height=0.55)
    for b, v in zip(bars, vals[::-1]):
        ax.text(v + 0.2, b.get_y() + b.get_height() / 2, f"{v} 家", va="center", fontsize=9.5, color=TEXT)
    ax.set_xlim(0, max(vals) + 2.2)
    ax.set_title("31 家主体当前最高风险：P0 13 家", fontsize=12, color=TEXT, loc="left", pad=10, fontweight="bold")
    _clean_ax(ax)

    fig.text(0.04, 0.955, "本周风险一图看懂", fontsize=18, color=TEXT, fontweight="bold")
    fig.text(0.04, 0.925, "统计周期 2026-12-21 ~ 12-27 · 数据截至 2026-12-29 09:35 · 来源：T1/T2 台账", fontsize=9.5, color=TEXT2)
    fig.text(0.04, 0.025, "注：事件按公司+案号去重；P1/P2 为台账严重度；风险等级为 T1 当前最高风险快照。", fontsize=8.5, color=TEXT2)
    fig.savefig(OUT / "weekly_dashboard.png", dpi=170, facecolor=SURFACE)
    plt.close(fig)


def make_panorama(events: list[dict], t1: list[dict]):
    new_cnt = Counter(r["企业名称"] for r in events)
    order_risk = {"P0": 0, "P1": 1, "P2": 2, "无": 3}
    rows = []
    for r in t1:
        name = r["企业名称"]
        risk = (r.get("当前最高风险") or ["无"])[0]
        rows.append((order_risk.get(risk, 9), -new_cnt.get(name, 0), name, risk, new_cnt.get(name, 0), r.get("异常总条数") or 0))
    rows.sort()

    cols, n = 5, len(rows)
    nrows = (n + cols - 1) // cols
    fig = plt.figure(figsize=(12.2, 8.4))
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
        card = FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.012,rounding_size=0.03",
                              linewidth=1.6 if highlight else 0.9,
                              edgecolor=STATUS.get(risk, "#cccccc") if highlight else "#e3e3e3",
                              facecolor="#fffaf8" if highlight else "#ffffff", zorder=1)
        ax.add_patch(card)
        ax.add_patch(Rectangle((x, y), 0.045, h, color=STATUS.get(risk, "#cccccc"), zorder=2, linewidth=0))
        ax.text(x + 0.10, y + h - 0.20, SHORT.get(name, name), fontsize=9.6, color=TEXT, fontweight="bold" if highlight else "normal", va="center")
        ax.text(x + 0.10, y + h - 0.47, f"{risk} · 异常 {total} 条", fontsize=8.4, color=STATUS.get(risk, TEXT2) if risk != "P2" else "#8a5a00", va="center")
        if new > 0:
            badge = FancyBboxPatch((x + w - 0.32, y + 0.10), 0.26, 0.22, boxstyle="round,pad=0.01,rounding_size=0.04",
                                   facecolor="#dc3c3d", edgecolor="none", zorder=3)
            ax.add_patch(badge)
            ax.text(x + w - 0.19, y + 0.21, f"本周 +{new}", fontsize=7.6, color="white", ha="center", va="center", zorder=4)
        else:
            ax.text(x + w - 0.06, y + 0.21, "本周无新增", fontsize=7.4, color="#9a9a9a", ha="right", va="center")

    fig.text(0.04, 0.955, "31 家监测主体风险全景", fontsize=18, color=TEXT, fontweight="bold")
    fig.text(0.04, 0.925, "按当前最高风险排序 · 红框/红色角标 = 本周有新增事件 · 数据截至 2026-12-29 09:35", fontsize=9.5, color=TEXT2)

    # legend
    lx = 0.04
    for k, label in [("P0", "P0 高"), ("P1", "P1 中高"), ("P2", "P2 中"), ("无", "无异常")]:
        fig.patches.append(plt.Circle((lx, 0.035), 0.006, color=STATUS[k], transform=fig.transFigure, figure=fig))
        fig.text(lx + 0.012, 0.026, label, fontsize=8.6, color=TEXT2)
        lx += 0.11
    fig.text(0.50, 0.026, "注：风险等级取 T1 当前最高风险快照；异常条数为 T1 异常总条数。", fontsize=8.2, color=TEXT2)
    fig.savefig(OUT / "risk_panorama.png", dpi=170, facecolor=SURFACE)
    plt.close(fig)


def main():
    t2 = [json.loads(l) for l in open(ROOT / "data" / "_t2_now.ndjson", encoding="utf-8")]
    t1 = [json.loads(l) for l in open(ROOT / "data" / "_t1_now.ndjson", encoding="utf-8")]
    win = [r for r in t2 if START <= _date(r) <= END]
    events = _dedupe(win)
    print("window records", len(win), "unique events", len(events))
    make_dashboard(events, t1)
    make_panorama(events, t1)
    print("charts written to", OUT)


if __name__ == "__main__":
    main()
