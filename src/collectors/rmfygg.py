# -*- coding: utf-8 -*-
"""采集器②人民法院公告网（rmfygg.court.gov.cn）——逐企业查询，日批，纯 requests(stdlib)。

端点（2026-12-24 实测）：
- POST /web/rmfyportal/noticeinfo?p_p_id=noticelist_WAR_rmfynoticeListportlet
      &p_p_lifecycle=2&p_p_resource_id=initNoticeList&p_p_cacheability=cacheLevelPage
      &p_p_col_id=column-1&p_p_col_count=1
- body: _noticelist_..._searchContent={企业名} + aoData(DataTable, iDisplayStart/Length≤15)
- 返回 JSON: data[]{noticeContent, tosendPeople(;-分隔当事人), noticeCode, court,
  publishDate, noticeType, uuid}
策略：每日批，逐企业 searchContent 全量搜（拿全 涉诉送达/开庭/破产文书/清算公告）。
分级：noticeType∈{破产文书,清算公告}→P0 bankruptcy；起诉状副本/开庭传票/送达公告→P2 litigation。
"""
import json
import sys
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
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
PORTLET = "_noticelist_WAR_rmfynoticeListportlet_"
URL = ("https://rmfygg.court.gov.cn/web/rmfyportal/noticeinfo"
       "?p_p_id=noticelist_WAR_rmfynoticeListportlet&p_p_lifecycle=2&p_p_state=normal"
       "&p_p_mode=view&p_p_resource_id=initNoticeList&p_p_cacheability=cacheLevelPage"
       "&p_p_col_id=column-1&p_p_col_count=1")
P0_TYPES = {"破产文书", "清算公告"}
P2_TYPES = {"起诉状副本及开庭传票", "起诉状副本、上诉状副本", "开庭传票", "送达公告",
            "公示催告"}
# 2026-12-28 实测：法院公告网还返回「裁判文书」类公告（L19 因子），此前被白名单拦掉。
# 独立映射到 judgment 类型（P2），与涉诉公告区分开，便于日报按类型分节。
JUDGMENT_TYPES = {"裁判文书"}


def _post(body: dict) -> dict:
    data = urllib.parse.urlencode(body).encode("utf-8")
    req = urllib.request.Request(URL, data=data, headers={
        "User-Agent": UA, "X-Requested-With": "XMLHttpRequest",
        "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
        "Referer": "https://rmfygg.court.gov.cn/web/rmfyportal/noticeinfo",
    })
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8"))


def _ao(start: int, length: int = 15) -> str:
    return json.dumps([
        {"name": "sEcho", "value": 1},
        {"name": "iDisplayStart", "value": start},
        {"name": "iDisplayLength", "value": length},
    ])


def search_company(name: str, max_pages: int = 5) -> list[dict]:
    """按企业名搜索，返回去重后的公告条目（每页硬上限15，翻页≤max_pages）。"""
    items, seen = [], set()
    for page in range(max_pages):
        body = {PORTLET + k: v for k, v in {
            "content": "", "searchContent": name, "courtParam": "",
            "IEVersion": "ie", "flag": "search", "noticeType": "",
            "noticeTypeVal": "", "noticeSource": "", "sourceTypeVal": "",
            "isWebCountNotice": "", "aoData": _ao(page * 15),
        }.items()}
        r = _post(body)
        batch = r.get("data") or []
        for it in batch:
            if it.get("uuid") and it["uuid"] not in seen:
                seen.add(it["uuid"])
                items.append(it)
        if len(batch) < 15 or len(items) >= int(r.get("iTotalDisplayRecords") or 0):
            break
    return items


def run(batch_limit: int | None = None) -> dict:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    conn = get_conn(cfg["db_path"])
    batch = pace.due_companies(conn, "rmfygg", batch_limit)
    started = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ok_n = empty_n = err_n = new_signals = 0
    for comp in batch:
        if pace.hit_invalid_stop("rmfygg"):
            break  # 连续 2 家失败=站点异常/被拦，本轮停手
        pace.wait_query("rmfygg")
        try:
            items = search_company(comp["name"])
        except Exception as e:
            err_n += 1
            pace.record_query(conn, "rmfygg", comp["id"], valid=False)
            notifier.log(f"rmfygg error {comp['name']}: {e}")
            continue
        if pace.hit_invalid_stop("rmfygg"):
            break  # 连续 2 家失败=站点异常/被拦，本轮停手
        # 有效页判据：有响应即算有效（搜到0条=该企业无公告，是合法结果）
        pace.record_query(conn, "rmfygg", comp["id"], valid=True)
        ok_n += 1
        hits = [it for it in items
                if comp["name"] in (it.get("tosendPeople") or "")
                or comp["name"] in (it.get("noticeContent") or "")]
        for it in hits:
            nt = it.get("noticeType") or ""
            if nt in P0_TYPES:
                stype = "bankruptcy"
            elif nt in P2_TYPES:
                stype = "litigation"
            elif nt in JUDGMENT_TYPES:
                stype = "judgment"
            else:
                continue  # 遗失声明/更正/行政处罚通知书等非监控类型跳过
            ev = signal_engine.save_evidence(
                cfg, comp["name"], it.get("noticeCode", it.get("uuid")),
                json.dumps(it, ensure_ascii=False))
            _uuid = it.get("uuid") or ""
            r = signal_engine.ingest(
                conn, cfg, company=comp["name"], signal_type=stype,
                ref=it.get("noticeCode") or _uuid, source="rmfygg",
                title=(it.get("noticeContent") or "")[:80],
                court=it.get("court") or "",
                url=(f"https://rmfygg.court.gov.cn/web/rmfyportal/noticedetail"
                     f"?t={_uuid}&paramStr={_uuid}") if _uuid else "",
                detail=it, evidence_path=ev)
            if r["action"] == "new":
                new_signals += 1
    conn.execute(
        "INSERT INTO runs(channel, started_at, ended_at, status, companies_ok, "
        "companies_empty, companies_error, new_signals, note) VALUES(?,?,?,?,?,?,?,?,?)",
        ("rmfygg", started, datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
         "ok" if err_n == 0 else "partial", ok_n, empty_n, err_n, new_signals,
         f"batch={len(batch)}"))
    conn.commit()
    conn.close()
    return {"channel": "rmfygg", "batch": len(batch), "ok": ok_n, "err": err_n,
            "new_signals": new_signals}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False))
