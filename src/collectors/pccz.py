# -*- coding: utf-8 -*-
"""采集器①破产重整案件信息网（pccz.court.gov.cn）——轮询型，纯 requests(stdlib)。

端点（2026-12-24 实测）：
- POST /pcajxxw/pcgg/gglb  参数 lx=0&wslx=0&ajlx=&start=YYYY-MM-DD&end=YYYY-MM-DD&pageNum=N
  返回 HTML 片段，每页 10 条；标题含案号+当事人；ajlx span 含「破产审查案件」（申请未受理，最早信号）。
轮询策略：start=end=上次成功日期~今天，逐页拉，标题匹配监控清单 → 信号。
"""
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from bootstrap import get_conn  # noqa: E402
import pace  # noqa: E402
import signal_engine  # noqa: E402

CONFIG_PATH = Path(r"D:\risk-sentinel\config.json")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36")
BASE = "https://pccz.court.gov.cn/pcajxxw/pcgg/"

ITEM_RE = re.compile(
    r'title="([^"]{8,120})"[^>]*>.*?class="ajlx">\s*([^<]+?)\s*</span>.*?'
    r'class="date">([^<]+)</span>', re.S)
ID_RE = re.compile(r'ggxq\?id=([a-fA-F0-9]{8,40})')


def fetch_page(start: str, end: str, page: int) -> str:
    body = urllib.parse.urlencode({
        "lx": "0", "wslx": "0", "ajlx": "", "start": start, "end": end,
        "pageNum": page,
    }).encode("utf-8")
    req = urllib.request.Request(
        BASE + "gglb", data=body, headers={
            "User-Agent": UA, "X-Requested-With": "XMLHttpRequest",
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": BASE + "ggdh?lx=0",
        })
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read().decode("utf-8", errors="replace")


def parse_items(html: str) -> list[dict]:
    """每页 HTML → [{title, ajlx, date, id}]。"""
    out = []
    blocks = re.split(r"<li[^>]*class=\"clearfix\"", html)
    for b in blocks[1:]:
        t = ITEM_RE.search(b)
        ids = ID_RE.findall(b)
        if t and ids:
            out.append({"title": t.group(1).strip(), "ajlx": t.group(2).strip(),
                        "date": t.group(3).strip(), "id": ids[0]})
    return out


def run() -> dict:
    cfg = __import__("json").loads(CONFIG_PATH.read_text(encoding="utf-8"))
    conn = get_conn(cfg["db_path"])
    # 补跑窗口：从上次成功当天起逐日拉（站点翻页硬上限 50 页/查询≈500 条，
    # 单日公告量 ~450 条 → 必须按天分窗才能越过上限、停摆多久都能补齐）
    last = conn.execute(
        "SELECT MAX(ended_at) FROM runs WHERE channel='pccz' AND status IN ('ok','partial')"
    ).fetchone()[0]
    if last:
        d0 = datetime.strptime(last[:10], "%Y-%m-%d")
    else:
        d0 = datetime.now() - timedelta(days=2)
    d1 = datetime.now()
    days = []
    d = d0
    while d <= d1:
        days.append(d.strftime("%Y-%m-%d"))
        d += timedelta(days=1)

    companies = conn.execute(
        "SELECT id, name FROM companies WHERE status='active'").fetchall()
    watch = {c["name"]: c["id"] for c in companies}

    started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    new_signals = empty_pages = pages = 0
    first_page_empty = False
    mid_page_fail = False
    import time
    for day in days:  # 按天分窗，越过 50 页硬上限
        for page in range(1, 60):
            html = None
            for attempt in range(3):  # 每页至多 3 次尝试，退避 10s
                try:
                    html = fetch_page(day, day, page)
                    break
                except Exception:
                    time.sleep(10 * (attempt + 1))
            if html is None:
                if page == 1 and day == days[0]:
                    first_page_empty = True  # 首日首页拿不到=站点异常，本轮失败
                else:
                    mid_page_fail = True  # 中途失败：已抓数据保留，按 partial 记
                break
            items = parse_items(html)
            pages += 1
            if not items:
                if page == 1 and day == days[0]:
                    first_page_empty = True  # 首日首页无条目=站点改版/被拦
                break  # 当天翻完
            frag_path = None
            for it in items:
                for name in watch:
                    if name in it["title"].replace(" ", ""):
                        if frag_path is None:
                            frag_path = signal_engine.save_evidence(
                                cfg, name, it["id"], html, ext="html")
                        r = signal_engine.ingest(
                            conn, cfg, company=name, signal_type="bankruptcy",
                            ref=it["id"], source="pccz", title=it["title"],
                            url=f"https://pccz.court.gov.cn/pcajxxw/pcgg/ggxq?id={it['id']}",
                            detail={"ajlx": it["ajlx"], "date": it["date"]},
                            evidence_path=frag_path)
                        if r["action"] == "new":
                            new_signals += 1
        if mid_page_fail or first_page_empty:
            break
    status = "failed" if first_page_empty else ("partial" if mid_page_fail else "ok")
    conn.execute(
        "INSERT INTO runs(channel, started_at, ended_at, status, companies_ok, "
        "companies_empty, companies_error, new_signals, note) VALUES(?,?,?,?,?,?,?,?,?)",
        ("pccz", started, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), status,
         pages, empty_pages, 0, new_signals, f"{d0}~{d1}"))
    conn.commit()
    n = conn.execute("SELECT COUNT(*) FROM companies WHERE status='active'").fetchone()[0]
    conn.close()
    return {"channel": "pccz", "pages": pages, "new_signals": new_signals,
            "watchlist": n, "window": f"{d0}~{d1}"}


if __name__ == "__main__":
    import json
    print(json.dumps(run(), ensure_ascii=False))
