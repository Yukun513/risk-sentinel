# -*- coding: utf-8 -*-
"""采集器⑥爱企查（aiqicha.baidu.com）——查询型主力，纯 requests + 登录 cookie。

架构（2026-12-24 实测定型）：
- Playwright headless 会被百度"调试窗口"检测拦截（stealth 无效），但 requests+登录
  cookie 完全畅通。cookie 从 Playwright 持久 profile 导出（--login 已完成扫码）。
- 免费账号边界：司法列表明细被 limitForward 配额墙拦（list=null），但搜索结果页
  SSR 的 window.pageData.result.resultList 带 risk.selfRiskTotal/unionRiskTotal
  与 openStatus——监控所需全在。

监控设计（总量 delta）：
  每家企业每轮记录 (self_risk, union_risk, open_status) → 与 aqc_snapshot 上次快照比对
  - open_status 变更（存续→注销/吊销/迁出）→ P0 status_change
  - risk 总量变动 → P1 risk_change（明细归因需 VIP/人工，卡片注明）
  - 无变动 → 更新快照静默
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from bootstrap import get_conn  # noqa: E402
import pace  # noqa: E402
import signal_engine  # noqa: E402
import notifier  # noqa: E402

CONFIG_PATH = Path(r"D:\risk-sentinel\config.json")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
PROFILE = Path(r"D:\risk-sentinel\chrome-profiles\aiqicha")

AQ_SCHEMA_EXTRA = """
CREATE TABLE IF NOT EXISTS aqc_snapshot (
  company_id INTEGER PRIMARY KEY,
  self_risk INTEGER,
  union_risk INTEGER,
  open_status TEXT,
  pid TEXT,
  reg_no TEXT,
  updated_at TEXT
);
"""


def export_cookies() -> list[dict]:
    """从 Playwright 持久 profile 导出登录 cookie（含 BDUSS）。"""
    from playwright.sync_api import sync_playwright
    PROFILE.mkdir(parents=True, exist_ok=True)
    pw = sync_playwright().start()
    ctx = pw.chromium.launch_persistent_context(
        str(PROFILE), headless=True,
        args=["--no-proxy-server"],
        user_agent=UA, locale="zh-CN")
    try:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://aiqicha.baidu.com/", timeout=45000,
                  wait_until="domcontentloaded")
        time.sleep(3)
        return ctx.storage_state().get("cookies", [])
    finally:
        ctx.close()
        pw.stop()


def make_session() -> requests.Session | None:
    import requests
    cookies = export_cookies()
    if not cookies:
        return None
    sess = requests.Session()
    for c in cookies:
        sess.cookies.set(c["name"], c["value"], domain=c.get("domain", ".baidu.com"))
    sess.headers.update({"User-Agent": UA, "Referer": "https://aiqicha.baidu.com/"})
    return sess


def search_company(sess, name: str) -> dict | None:
    """搜索并精确匹配企业。返回 {pid, self_risk, union_risk, open_status} 或 None。"""
    import urllib.parse
    import requests
    r = sess.get("https://aiqicha.baidu.com/s?q=" + urllib.parse.quote(name),
                 timeout=25)
    h = r.text
    marker = "window.pageData = "
    i = h.find(marker)
    if i < 0:
        return None
    d = json.JSONDecoder().raw_decode(h[i + len(marker):])[0]
    is_login = d.get("isLogin")
    rl = (d.get("result") or {}).get("resultList") or []
    for ent in rl:
        title = (ent.get("titleName") or "").replace("<em>", "").replace("</em>", "")
        if title == name:
            risk = ent.get("risk") or {}
            return {"pid": ent.get("pid", ""),
                    "self_risk": risk.get("selfRiskTotal"),
                    "union_risk": risk.get("unionRiskTotal"),
                    "open_status": ent.get("openStatus", ""),
                    "reg_no": ent.get("regNo", ""),
                    "logged_in": is_login}
    return {"pid": "", "self_risk": None, "union_risk": None,
            "open_status": "", "logged_in": d.get("isLogin")}  # 精确匹配不到=无此主体


def run(limit: int | None = None) -> dict:
    import requests
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    conn = get_conn(cfg["db_path"])
    conn.executescript(AQ_SCHEMA_EXTRA)  # 首次建 aqc_snapshot 表
    try:
        conn.execute("ALTER TABLE aqc_snapshot ADD COLUMN reg_no TEXT")  # 老库补列
    except Exception:
        pass
    sess = make_session()
    if sess is None:
        conn.close()
        return {"error": "cookie export failed"}
    remain = pace.daily_limit("aiqicha") - pace.count_today(conn, "aiqicha")
    if remain <= 0:
        conn.close()
        return {"channel": "aiqicha", "batch": 0, "skipped": "daily quota full"}
    want = min(remain, limit) if limit else remain
    batch = pace.due_companies(conn, "aiqicha", want, skip_today=True)
    started = time.strftime("%Y-%m-%d %H:%M:%S")
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    ok_n = err_n = new_signals = 0
    for comp in batch:
        if pace.hit_invalid_stop("aiqicha"):
            break
        pace.wait_query("aiqicha")
        try:
            info = search_company(sess, comp["name"])
        except Exception as e:
            err_n += 1
            pace.record_query(conn, "aiqicha", comp["id"], valid=False)
            notifier.log(f"aiqicha error {comp['name']}: {e}")
            continue
        if pace.hit_invalid_stop("aiqicha"):
            break
        pace.record_query(conn, "aiqicha", comp["id"], valid=True)
        ok_n += 1
        if info is None or info.get("self_risk") is None:
            continue  # 无精确匹配主体，静默
        prev = conn.execute("SELECT self_risk, union_risk, open_status FROM "
                            "aqc_snapshot WHERE company_id=?",
                            (comp["id"],)).fetchone()
        # 更新快照
        conn.execute(
            "INSERT INTO aqc_snapshot(company_id, self_risk, union_risk, open_status, "
            "pid, reg_no, updated_at) VALUES(?,?,?,?,?,?,?) "
            "ON CONFLICT(company_id) DO UPDATE SET self_risk=excluded.self_risk, "
            "union_risk=excluded.union_risk, open_status=excluded.open_status, "
            "pid=excluded.pid, reg_no=excluded.reg_no, updated_at=excluded.updated_at",
            (comp["id"], info["self_risk"], info["union_risk"],
             info["open_status"], info["pid"], info.get("reg_no", ""), now))
        if prev is None:
            conn.commit()
            continue  # 首次扫描只建基线，不报
        # P0：存续状态变更
        if prev["open_status"] and info["open_status"] and \
                prev["open_status"] != info["open_status"]:
            r = signal_engine.ingest(
                conn, cfg, company=comp["name"], signal_type="status_change",
                ref=f"aqc_status_{comp['id']}_{now[:10]}", source="aiqicha",
                title=f"存续状态变更：{prev['open_status']} → {info['open_status']}",
                url=f"https://aiqicha.baidu.com/company_detail_{info['pid']}",
                detail={"before": prev["open_status"], "after": info["open_status"]},
                evidence_path=signal_engine.save_evidence(
                    cfg, comp["name"], f"status_{comp['id']}", json.dumps(info, ensure_ascii=False)))
            if r["action"] == "new":
                new_signals += 1
        # P1：风险总量变动
        elif prev["self_risk"] is not None and info["self_risk"] is not None and \
                int(prev["self_risk"]) != int(info["self_risk"]):
            delta = int(info["self_risk"]) - int(prev["self_risk"])
            r = signal_engine.ingest(
                conn, cfg, company=comp["name"], signal_type="risk_change",
                ref=f"aqc_risk_{comp['id']}_{now[:10]}", source="aiqicha",
                title=f"自身风险 {prev['self_risk']} → {info['self_risk']}（{delta:+d}）",
                url=f"https://aiqicha.baidu.com/company_detail_{info['pid']}",
                detail={"before": prev["self_risk"], "after": info["self_risk"],
                        "delta": delta,
                        "union_before": prev["union_risk"], "union_after": info["union_risk"]},
                evidence_path=signal_engine.save_evidence(
                    cfg, comp["name"], f"risk_{comp['id']}", json.dumps(info, ensure_ascii=False)))
            if r["action"] == "new":
                new_signals += 1
        conn.commit()
    conn.execute(
        "INSERT INTO runs(channel, started_at, ended_at, status, companies_ok, "
        "companies_empty, companies_error, new_signals, note) VALUES(?,?,?,?,?,?,?,?,?)",
        ("aiqicha", started, time.strftime("%Y-%m-%d %H:%M:%S"),
         "ok" if err_n == 0 else "partial", ok_n, 0, err_n, new_signals,
         f"batch={len(batch)}"))
    conn.commit()
    conn.close()
    return {"channel": "aiqicha", "batch": len(batch), "ok": ok_n, "err": err_n,
            "new_signals": new_signals}


if __name__ == "__main__":
    limit = None
    if "--limit" in sys.argv:
        limit = int(sys.argv[sys.argv.index("--limit") + 1])
    print(json.dumps(run(limit), ensure_ascii=False))
