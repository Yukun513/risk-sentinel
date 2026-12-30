# -*- coding: utf-8 -*-
"""上海票据交易所（SHCPE）披露平台适配器 —— 因子 34 商票逾期 / 信用信息未披露名单。

口径变更（2026-01-30 票交所《关于优化票据信息披露有关事项的通知》）：
- 自 2026 年 2 月起，原「承兑人逾期名单」「持续逾期名单」（typeCode=acpt-overdue-list /
  credit-unsettled-list）停发，接口返回 code=400；
- 改为按月发布《信用信息未披露名单》（typeCode=delay-rel-settle-month-list），
  对象是「当月有承兑业务/逾期/月末承兑余额但未在规定期限完整披露信用信息」的承兑人。

因此本适配器采集的是**月频官方名单**，不是逐家查询：
1. GET 首页建立会话（拿到 Cookie）；
2. POST /ent/public/article/enttodolist 取期次列表，定位最新一期（或指定 articleId）；
3. POST /ent/public/article/detail 取附件；
4. POST /ent/public/article/detail/attachments/download 下载（返回 zip 壳，内含 PDF）；
5. PyMuPDF 逐页解析 PDF → (序号, 企业名称, 统一社会信用代码)；
6. 全量名单落本地表 shcpe_list_raw，再用主体的统一社会信用代码做精确匹配，
   命中写入 shcpe_entity_hit。

约定：适配器只读源、只写本地上游表（shcpe_issue / shcpe_list_raw / shcpe_entity_hit），
不判断风险等级、不写 T1/T2/T3 飞书表；表三明细由采集分层在快照变动时生成。
"""
from __future__ import annotations

import io
import re
import sys
import zipfile
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.common.timeutil import now_iso  # noqa: E402
from src.subagents.collector.base import CollectResult, RawItem  # noqa: E402
from src.subagents.collector import factor_store as store  # noqa: E402

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
BASE = "https://disclosure.cpisp.shcpe.com.cn"

# 《信用信息未披露名单》期次列表类型码（旧逾期类 typeCode 已停发，勿改回）
LIST_TYPE_CODE = "delay-rel-settle-month-list"

LIST_PATH = "/ent/public/article/enttodolist"
DETAIL_PATH = "/ent/public/article/detail"
DOWNLOAD_PATH = "/ent/public/article/detail/attachments/download"

FACTOR_CODE = "34"
SOURCE = "shcpe"

USCC_RE = re.compile(r"^[0-9A-Z]{18}$")
SEQ_RE = re.compile(r"^\d{1,5}$")


def article_url(article_id: str) -> str:
    """票交所披露平台文章页（前端 hash 路由，需带 articleId 才可定位期次）。"""
    return f"{BASE}/#/public/article/detail?articleId={article_id}"


def make_session() -> requests.Session:
    """建立免登录会话；必须 trust_env=False 绕过本机代理。"""
    s = requests.Session()
    s.trust_env = False
    s.headers.update({
        "User-Agent": UA,
        "Referer": BASE + "/",
        "Origin": BASE,
        "Accept": "application/json, text/plain, */*",
    })
    s.get(BASE + "/", timeout=25)
    return s


def _post_json(sess, path: str, payload: dict, timeout: int = 30) -> dict:
    r = sess.post(
        BASE + path,
        json=payload,
        headers={"Content-Type": "application/json;charset=UTF-8"},
        timeout=timeout,
    )
    try:
        d = r.json()
    except ValueError as e:
        raise RuntimeError(f"票交所 {path} 返回非 JSON（HTTP {r.status_code}）") from e
    if str(d.get("code")) not in ("0", "200", "None") and d.get("code") not in (0, 200):
        raise RuntimeError(f"票交所 {path} code={d.get('code')} msg={d.get('message') or d.get('msg')}")
    return d


def list_issues(sess, size: int = 15) -> list[dict]:
    """返回《信用信息未披露名单》各期次（新→旧）。"""
    d = _post_json(sess, LIST_PATH, {
        "typeCode": LIST_TYPE_CODE, "userType": "ADMIN", "current": 1, "size": size,
    })
    data = d.get("data") or {}
    rows = data.get("dataList") or data.get("list") or []
    return [x for x in rows if isinstance(x, dict)]


def latest_issue(sess) -> dict:
    rows = list_issues(sess)
    if not rows:
        raise RuntimeError("票交所未返回任何《信用信息未披露名单》期次")
    return rows[0]


def fetch_issue_detail(sess, article_id: str) -> dict:
    d = _post_json(sess, DETAIL_PATH, {"articleId": article_id})
    return d.get("data") or {}


def download_attachment_pdf(sess, article_id: str, attachment: dict) -> bytes:
    """下载附件并解出 PDF 字节；接口返回 zip 壳（内层文件名 cp437 存储，按 utf-8/gbk 还原）。"""
    r = sess.post(
        BASE + DOWNLOAD_PATH,
        json={"attachmentId": attachment.get("attachmentId"), "articleId": article_id},
        headers={"Content-Type": "application/json;charset=UTF-8"},
        timeout=120,
    )
    if r.status_code != 200 or not r.content:
        raise RuntimeError(f"票交所附件下载失败：HTTP {r.status_code}")
    raw = r.content
    if raw[:4] == b"%PDF":
        return raw
    if raw[:2] != b"PK":
        raise RuntimeError(f"票交所附件既非 zip 也非 PDF：magic={raw[:4]!r}")
    z = zipfile.ZipFile(io.BytesIO(raw))
    names = [n for n in z.namelist() if not n.endswith("/")]
    pdfs = [n for n in names if n.lower().endswith(".pdf")]
    target = pdfs[0] if pdfs else names[0]
    data = z.read(target)
    if data[:4] != b"%PDF":
        raise RuntimeError(f"票交所 zip 内文件非 PDF：{target}")
    return data


def parse_list_pdf(pdf: bytes | str | Path) -> list[dict]:
    """解析《信用信息未披露名单》PDF → [{seq, name, uscc}]。

    PDF 版式：正文按「序号 / 企业名称（长名跨行）/ 统一社会信用代码（18 位）」三行一组；
    每页页首页码与表头需跳过；正文之后是「金融机构名称」附表，遇到即截断。
    末尾个别行源 PDF 本身缺企业名称（仅有信用代码），允许 name 为空、仍按 uscc 入库。
    """
    import fitz  # PyMuPDF

    if isinstance(pdf, (bytes, bytearray)):
        doc = fitz.open(stream=bytes(pdf), filetype="pdf")
    else:
        doc = fitz.open(str(pdf))

    rows: list[dict] = []
    seen: set[int] = set()
    try:
        for pg in doc:
            lines = [x.strip() for x in pg.get_text().splitlines() if x.strip()]
            i = 0
            while i < len(lines) and lines[i] != "序号":
                i += 1
            i += 1
            while i < len(lines) and lines[i] in ("企业名称", "统一社会信用代码"):
                i += 1
            cur: int | None = None
            buf: list[str] = []
            stop = False
            while i < len(lines):
                ln = lines[i]
                if ln == "序号" or ln == "金融机构名称":
                    stop = True  # 主表结束（或进入金融机构附表）
                    break
                if ln in ("企业名称", "统一社会信用代码"):
                    i += 1
                    continue
                if cur is None and SEQ_RE.match(ln):
                    cur = int(ln)
                    buf = []
                    i += 1
                    continue
                if cur is not None and USCC_RE.match(ln.upper().replace(" ", "")):
                    name = "".join(buf).strip()
                    uscc = ln.upper().replace(" ", "")
                    if name == uscc:
                        name = ""
                    if cur not in seen:
                        rows.append({"seq": cur, "name": name, "uscc": uscc})
                        seen.add(cur)
                    cur = None
                    buf = []
                    i += 1
                    continue
                if cur is not None:
                    buf.append(ln)
                    i += 1
                    continue
                i += 1
            if stop and any(x == "金融机构名称" for x in lines):
                break
    finally:
        doc.close()
    return rows


# ---------------------------------------------------------------- 本地落库与匹配


def _issue_period(title: str, publish_date: str) -> str:
    """从标题（如「2026年11月信用信息未披露名单」）取期次 YYYY-MM；取不到退回发布日所在月。"""
    m = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月", title or "")
    if m:
        return f"{m.group(1)}-{int(m.group(2)):02d}"
    return (publish_date or "")[:7]


def _norm_name(s: str) -> str:
    return re.sub(r"[\s（）()·]", "", s or "")


def _save_issue(conn, issue: str, article_id: str, title: str, publish_date: str,
                rows: list[dict], url: str) -> None:
    at = now_iso()
    conn.execute(
        "INSERT INTO shcpe_issue(issue, article_id, title, publish_date, total_rows, source_url, matched, fetched_at)"
        " VALUES(?,?,?,?,?,?,0,?) ON CONFLICT(issue) DO UPDATE SET"
        " article_id=excluded.article_id, title=excluded.title, publish_date=excluded.publish_date,"
        " total_rows=excluded.total_rows, source_url=excluded.source_url, fetched_at=excluded.fetched_at",
        (issue, article_id, title, publish_date, len(rows), url, at),
    )
    conn.execute("DELETE FROM shcpe_list_raw WHERE issue=?", (issue,))
    conn.executemany(
        "INSERT INTO shcpe_list_raw(issue, seq, entity_name, credit_code) VALUES(?,?,?,?)",
        [(issue, r["seq"], r["name"], r["uscc"]) for r in rows],
    )
    conn.commit()


def match_entities(conn, entities: list[dict], issue: str) -> int:
    """全量名单 vs 主体名单做一次性匹配：信用代码精确优先，缺代码才退回名称精确匹配。

    命中写 shcpe_entity_hit（每主体每期每命中行一条）；未命中不写行。
    这样 31 家主体每期都是「一次下载 + 本地匹配」，而不是逐家去平台查。
    """
    conn.execute("DELETE FROM shcpe_entity_hit WHERE issue=?", (issue,))
    rows = conn.execute(
        "SELECT seq, entity_name, credit_code FROM shcpe_list_raw WHERE issue=?", (issue,)
    ).fetchall()
    by_uscc: dict[str, list[dict]] = {}
    by_name: dict[str, list[dict]] = {}
    for r in rows:
        d = {"seq": r[0], "name": r[1] or "", "uscc": r[2] or ""}
        by_uscc.setdefault(d["uscc"], []).append(d)
        if d["name"]:
            by_name.setdefault(_norm_name(d["name"]), []).append(d)

    hits = 0
    at = now_iso()
    for ent in entities:
        if (ent.get("status") or "active") != "active":
            continue
        name = ent.get("name") or ""
        if not name:
            continue
        cc = str(ent.get("credit_code") or "").strip().upper()
        matched = by_uscc.get(cc, []) if cc else []
        if not matched:
            matched = by_name.get(_norm_name(name), [])
        for m in matched:
            conn.execute(
                "INSERT OR REPLACE INTO shcpe_entity_hit("
                " entity_name, credit_code, issue, seq, list_name, list_uscc, fetched_at)"
                " VALUES(?,?,?,?,?,?,?)",
                (name, cc or m["uscc"], issue, m["seq"], m["name"], m["uscc"], at),
            )
            hits += 1
    conn.execute("UPDATE shcpe_issue SET matched=1 WHERE issue=?", (issue,))
    conn.commit()
    return hits


def _load_watchlist(cfg: dict) -> list[dict]:
    import json

    p = Path(cfg.get("watchlist_path") or "")
    if not p.exists():
        return []
    return json.loads(p.read_text(encoding="utf-8"))


def refresh_monthly(cfg: dict, conn, article_id: str = "", force: bool = False) -> dict:
    """刷新最新一期《信用信息未披露名单》并完成主体匹配（月频、幂等）。

    - 若最新期次已入库且非 force，则跳过下载，只重跑匹配；
    - 返回 {issue, article_id, title, publish_date, total_rows, hits, skipped}。
    """
    store.ensure_upstream_tables(conn)
    sess = make_session()
    if article_id:
        detail = fetch_issue_detail(sess, article_id)
        meta = {
            "articleId": article_id,
            "title": detail.get("title") or "",
            "publishTime": detail.get("publishTime") or detail.get("publishDate") or "",
            "attachments": detail.get("attachments") or [],
        }
    else:
        meta = latest_issue(sess)
    aid = meta.get("articleId") or article_id
    title = meta.get("title") or ""
    publish_date = str(meta.get("publishTime") or meta.get("publishDate") or "")[:10]
    issue = _issue_period(title, publish_date)

    rows = conn.execute("SELECT COUNT(*) FROM shcpe_list_raw WHERE issue=?", (issue,)).fetchone()[0]
    skipped = False
    if rows and not force:
        skipped = True
        total = int(rows)
        u = conn.execute("SELECT source_url FROM shcpe_issue WHERE issue=?", (issue,)).fetchone()
        url = (u[0] if u else "") or article_url(aid)
    else:
        detail = fetch_issue_detail(sess, aid)
        atts = [a for a in (detail.get("attachments") or []) if a.get("attachmentId")]
        if not atts:
            raise RuntimeError(f"票交所期次 {aid}（{title}）无附件")
        # 优先取名称含「名单」或 PDF 的附件
        att = next((a for a in atts if "名单" in str(a.get("attachmentName") or "")), atts[0])
        pdf = download_attachment_pdf(sess, aid, att)
        parsed = parse_list_pdf(pdf)
        if not parsed:
            raise RuntimeError(f"票交所期次 {aid} PDF 解析为空，页面结构可能已变更")
        url = article_url(aid)
        _save_issue(conn, issue, aid, title, publish_date, parsed, url)
        total = len(parsed)

    hits = match_entities(conn, _load_watchlist(cfg), issue)
    return {"issue": issue, "article_id": aid, "title": title, "publish_date": publish_date,
            "total_rows": total, "hits": hits, "skipped_download": skipped}


# ---------------------------------------------------------------- 第二层明细适配


def latest_issue_row(conn) -> dict | None:
    if not store.table_exists(conn, "shcpe_issue"):
        return None
    r = conn.execute(
        "SELECT * FROM shcpe_issue ORDER BY publish_date DESC, issue DESC LIMIT 1"
    ).fetchone()
    return dict(r) if r else None


def hits_of(conn, entity_name: str, issue: str = "") -> list[dict]:
    """取某主体在某期（默认最新一期）的命中行，附带期次元信息。"""
    if not store.table_exists(conn, "shcpe_entity_hit"):
        return []
    iss = issue
    info: dict = {}
    if not iss:
        info = latest_issue_row(conn) or {}
        iss = info.get("issue") or ""
        if not iss:
            return []
    else:
        r = conn.execute("SELECT * FROM shcpe_issue WHERE issue=?", (iss,)).fetchone()
        info = dict(r) if r else {}
    rows = conn.execute(
        "SELECT h.seq, h.list_name, h.list_uscc, h.credit_code FROM shcpe_entity_hit h"
        " WHERE h.entity_name=? AND h.issue=? ORDER BY h.seq", (entity_name, iss)
    ).fetchall()
    out = []
    for r in rows:
        out.append({
            "issue": iss,
            "seq": r[0],
            "list_name": r[1] or "",
            "list_uscc": r[2] or "",
            "credit_code": r[3] or "",
            "title": info.get("title") or "",
            "publish_date": info.get("publish_date") or "",
            "article_id": info.get("article_id") or "",
            "source_url": info.get("source_url") or article_url(info.get("article_id") or ""),
        })
    return out


def collect(cfg: dict, entities: list[dict], pace=None, conn=None, today: str = "") -> CollectResult:
    """供第二层（detail_layer）调用的统一接口：从本地已落库名单产出命中明细。

    不发起网络请求 —— 月频名单已在 refresh_monthly 时整份下载并落库，
    第二层只在快照变动（0→1）时把已命中的条目转成表三明细。
    """
    items: list[RawItem] = []
    if conn is None:
        return CollectResult(source=SOURCE, items=[], status="skipped", error="缺少数据库连接")
    for ent in entities or []:
        name = ent.get("name") or ""
        if not name:
            continue
        for h in hits_of(conn, name):
            title = (f"列入{h['title'] or h['issue']}《信用信息未披露名单》第{h['seq']}项"
                     f"（承兑人：{h['list_name'] or name}）")
            items.append(RawItem(
                source=SOURCE,
                source_id=f"{h['issue']}#{h['seq']}",
                title=title,
                occur_date=h["publish_date"],
                url=h["source_url"],
                raw_text=(f"{h['issue']}《信用信息未披露名单》序号 {h['seq']}；"
                          f"企业名称：{h['list_name'] or '（源名单未列示）'}；"
                          f"统一社会信用代码：{h['list_uscc']}"),
                extra={
                    "factor_code": FACTOR_CODE,
                    "sub_type": "信用信息未披露名单",
                    "caliber": "未披露名单口径",
                    "issue": h["issue"],
                    "seq": h["seq"],
                    "list_name": h["list_name"],
                    "list_uscc": h["list_uscc"],
                    "entity_credit_code": h["credit_code"] or h["list_uscc"],
                    "publish_date": h["publish_date"],
                    "article_id": h["article_id"],
                    "level": "P1",
                    "source_name": "上海票据交易所",
                },
            ))
    return CollectResult(source=SOURCE, items=items, status="ok" if items else "empty")


def main() -> int:
    import argparse
    import json

    from src.common import db as dbm
    from src.common.runtime import load_config

    ap = argparse.ArgumentParser(description="票交所《信用信息未披露名单》月频刷新 + 主体匹配（因子 34）")
    ap.add_argument("--config", default=None)
    ap.add_argument("--article-id", default="")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    cfg = load_config(args.config)
    conn = dbm.connect(cfg["db_path"])
    try:
        st = refresh_monthly(cfg, conn, article_id=args.article_id, force=args.force)
        print(json.dumps(st, ensure_ascii=False, indent=2))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
