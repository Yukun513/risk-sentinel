# -*- coding: utf-8 -*-
"""采集器①破产重整案件信息网（pccz.court.gov.cn）——逐企业查询，纯 requests。

2026-12-24 傍晚架构修正：日期翻页模式在"单日公告量 >50 页（≈500 条）"时触顶
（17:30 例行轮询实证 partial），改为 **按企业名 cbt 搜索**（同 rmfygg 模式）：
gglb 支持 `cbt=标题关键词`，31 家 × 3 轮/日 = 93 请求/日，永不触顶。

端点：POST /pcajxxw/pcgg/gglb  参数 lx=0&wslx=0&ajlx=&cbt={企业名}&pageNum=N
返回 HTML 片段每页 10 条；标题含案号+当事人+阶段；详情 pcgg/ggxq?id=公告ID。

首跑基线：runs 表无 pccz ok 记录时，首轮全部静默入库（pushed=1），防历史公告轰炸。
"""
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from bootstrap import get_conn  # noqa: E402
import notifier  # noqa: E402
import pace  # noqa: E402
import signal_engine  # noqa: E402

CONFIG_PATH = Path(r"D:\risk-sentinel\config.json")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36")
BASE = "https://pccz.court.gov.cn/pcajxxw/pcgg/"

ITEM_RE = re.compile(
    r'title="([^"]{8,120})"[^>]*>.*?class="ajlx">\s*([^<]+?)\s*</span>.*?'
    r'class="date">([^<]+)</span>', re.S)
ID_RE = re.compile(r'ggxq\?id=([a-fA-F0-9]{8,40})')


def fetch_page(cbt: str, page: int) -> str:
    body = urllib.parse.urlencode({
        "lx": "0", "wslx": "0", "ajlx": "", "cbt": cbt, "pageNum": page,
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
    out = []
    for b in re.split(r"<li[^>]*class=\"clearfix\"", html)[1:]:
        t = ITEM_RE.search(b)
        ids = ID_RE.findall(b)
        if t and ids:
            out.append({"title": t.group(1).strip(), "ajlx": t.group(2).strip(),
                        "date": t.group(3).strip(), "id": ids[0]})
    return out


def search_company(name: str, max_pages: int = 5) -> list[dict]:
    """按企业名搜索公告（标题含企业名即命中），翻页≤max_pages。"""
    items, seen = [], set()
    for page in range(1, max_pages + 1):
        html = None
        for attempt in range(3):
            try:
                html = fetch_page(name, page)
                break
            except Exception:
                time.sleep(8 * (attempt + 1))
        if html is None:
            break
        batch = parse_items(html)
        for it in batch:
            if it["id"] not in seen:
                seen.add(it["id"])
                items.append(it)
        if len(batch) < 10:
            break
    return items


def run(limit: int | None = None) -> dict:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    conn = get_conn(cfg["db_path"])
    batch = pace.due_companies(conn, "pccz", limit)
    started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # 首跑基线判定：历史上没有 pccz 的 ok/partial run → 本轮静默灌库
    prior = conn.execute(
        "SELECT COUNT(*) FROM runs WHERE channel='pccz' AND status IN ('ok','partial')"
    ).fetchone()[0]
    baseline = prior == 0
    ok_n = err_n = new_signals = 0
    p0_pushed = 0
    PUSH_FLOOD_CAP = 10  # 单轮 P0 推送上限，超出转静默落库（防历史公告刷屏）
    for comp in batch:
        if pace.hit_invalid_stop("pccz"):
            break
        pace.wait_query("pccz")
        try:
            items = search_company(comp["name"])
        except Exception as e:
            err_n += 1
            pace.record_query(conn, "pccz", comp["id"], valid=False)
            notifier.log(f"pccz error {comp['name']}: {e}")
            continue
        pace.record_query(conn, "pccz", comp["id"], valid=True)
        ok_n += 1
        for it in items:
            # 标题精确包含企业名才命中（cbt 可能被分词拉进弱相关条目）
            if comp["name"] not in it["title"].replace(" ", ""):
                continue
            frag = signal_engine.save_evidence(
                cfg, comp["name"], it["id"], json.dumps(it, ensure_ascii=False))
            this_silent = baseline or (p0_pushed >= PUSH_FLOOD_CAP)
            r = signal_engine.ingest(
                conn, cfg, company=comp["name"], signal_type="bankruptcy",
                ref=it["id"], source="pccz", title=it["title"],
                url=f"https://pccz.court.gov.cn/pcajxxw/pcgg/ggxq?id={it['id']}",
                detail={"ajlx": it["ajlx"], "date": it["date"]},
                evidence_path=frag, silent=this_silent)
            if r["action"] == "new":
                new_signals += 1
                if r["severity"] == "P0" and not this_silent:
                    p0_pushed += 1
    status = "ok" if err_n == 0 else "partial"
    note = "baseline(静默灌库)" if baseline else f"batch={len(batch)}"
    conn.execute(
        "INSERT INTO runs(channel, started_at, ended_at, status, companies_ok, "
        "companies_empty, companies_error, new_signals, note) VALUES(?,?,?,?,?,?,?,?,?)",
        ("pccz", started, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), status,
         ok_n, 0, err_n, new_signals, note))
    conn.commit()
    conn.close()
    return {"channel": "pccz", "mode": "by-company", "batch": len(batch),
            "ok": ok_n, "err": err_n, "new_signals": new_signals,
            "baseline": baseline}


if __name__ == "__main__":
    limit = None
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])
    print(json.dumps(run(limit), ensure_ascii=False))
