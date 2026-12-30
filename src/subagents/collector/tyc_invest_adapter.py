# -*- coding: utf-8 -*-
"""天眼查「对外投资」明细适配器（因子 32，/sinvest 页面）。

- 计数仍由爱企查/商业页 total 提供（第一层）；
- 当 32 有增量时，用 CDP 登录态打开天眼查企业页的「查看全部对外投资」链接（/sinvest/{id}-{hash}），
  解析被投资企业、状态、成立日期、持股比例、认缴出资额等，写 factor_detail；
- 无 CDP/无页面/无表格时返回 skipped/partial，不编造明细。
"""
from __future__ import annotations

import json
import random
import re
import time
from pathlib import Path
from urllib.parse import quote

from ..collector.base import CollectResult, RawItem
from ...common.pace import PaceState

ROOT = Path(__file__).resolve().parents[3]
CHANNEL = "tyc_invest"
DEFAULT_CDP = "http://127.0.0.1:9222"


def _cdp_url(cfg: dict) -> str:
    import os
    src = (cfg.get("sources") or {}) if cfg else {}
    return src.get("cdp_url") or os.environ.get("RISK_CDP_URL") or DEFAULT_CDP


def _load_tyc_urls() -> dict[str, str]:
    p = ROOT / "data" / "coverage_raw.json"
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for name, rec in (raw or {}).items():
        url = ((rec or {}).get("tyc") or {}).get("url")
        if url:
            out[name] = url
    return out


def _num(v: str) -> float | None:
    m = re.search(r"[\d,]+(?:\.\d+)?", str(v or ""))
    if not m:
        return None
    try:
        n = float(m.group(0).replace(",", ""))
        if "万" in str(v):
            n *= 10000
        elif "亿" in str(v):
            n *= 100000000
        return n
    except (TypeError, ValueError):
        return None


def _find_invest_url(page, base: str) -> str:
    page.goto(base, timeout=30000, wait_until="domcontentloaded")
    page.wait_for_timeout(2500)
    href = page.evaluate(
        """() => {
          const a=[...document.querySelectorAll('a')].find(x=>(x.innerText||'').includes('查看全部对外投资'));
          return a ? a.href : '';
        }"""
    )
    if href:
        return href
    # 兜底：从当前页面找 /sinvest/ 链接
    return page.evaluate(
        "() => { const a=[...document.querySelectorAll('a')].find(x=>(x.href||'').includes('/sinvest/')); return a?a.href:''; }"
    ) or ""


def _parse_invest_tables(tables: list[dict], name: str, url: str) -> list[RawItem]:
    items: list[RawItem] = []
    for t in tables or []:
        head = [str(h or "") for h in (t.get("head") or [])]
        if "被投资企业名称" not in " ".join(head) and "被投资企业" not in " ".join(head):
            continue
        idx = {h: i for i, h in enumerate(head)}
        for row in t.get("rows") or []:
            cells = row.get("cells") if isinstance(row, dict) else row
            if not isinstance(cells, list) or not cells:
                continue
            def _get(*keys):
                for k in keys:
                    if k in idx and idx[k] < len(cells):
                        v = str(cells[idx[k]] or "").strip()
                        if v and v not in ("-", "--"):
                            return v
                return ""
            investee = _get("被投资企业名称", "被投资企业")
            # 天眼查该列常把橙色简称拼在完整企业名前（"远吉朗融 宁波远吉...（有限合伙）"）；
            # 取包含公司/企业/合伙/中心/厂/院/所的完整名称，去掉前缀简称与风险标签。
            m = re.search(r"([\u4e00-\u9fa5A-Za-z0-9（）()·]{4,}(?:有限责任公司|股份有限公司|有限公司|合伙企业（有限合伙）|合伙企业\(有限合伙\)|企业|中心|厂|院|所))", investee)
            if m:
                investee = m.group(1)
            else:
                investee = re.sub(r"(失信被执行人|限制高消费|被执行人|股权出质)+$", "", investee).strip()
            if not investee:
                continue
            status = _get("状态")
            found_date = _get("成立日期")
            ratio = _get("持股比例")
            subscribed = _get("认缴出资额")
            region = _get("所属地区")
            industry = _get("所属行业")
            summary = "；".join(x for x in [
                f"被投资企业：{investee}", f"状态：{status}" if status else "",
                f"成立日期：{found_date}" if found_date else "",
                f"持股比例：{ratio}" if ratio else "",
                f"认缴出资额：{subscribed}" if subscribed else "",
                f"所属地区：{region}" if region else "",
                f"所属行业：{industry}" if industry else "",
            ] if x)
            source_id = f"{investee}|{found_date}|{ratio}"
            items.append(RawItem(
                source=CHANNEL,
                source_id=source_id,
                title=f"对外投资｜{name}｜{investee}",
                occur_date=found_date[:10],
                url=url,
                amount=_num(subscribed),
                raw_text=summary,
                extra={
                    "factor_code": "32",
                    "entity_name": name,
                    "defendant": investee,
                    "asset": "股权（对外投资）",
                    "execution_target": subscribed,
                    "publish_date": found_date[:10],
                    "announcement_type": "对外投资",
                },
            ))
    return items


def collect(cfg: dict, entities: list[dict], pace: PaceState,
            conn=None, today: str = "") -> CollectResult:
    items: list[RawItem] = []
    errs: list[str] = []
    known = _load_tyc_urls()
    try:
        from playwright.sync_api import sync_playwright
        pw = sync_playwright().start()
        browser = pw.chromium.connect_over_cdp(_cdp_url(cfg))
    except Exception as e:  # noqa: BLE001
        return CollectResult(source=CHANNEL, items=[], status="skipped",
                             error=f"CDP 不可用：{str(e)[:160]}")
    page = None
    ok_n = 0
    try:
        page = browser.contexts[0].new_page()
        for ent in entities:
            name = ent.get("name") or ""
            if not name:
                continue
            pace.wait(CHANNEL)
            if pace.should_stop(CHANNEL):
                errs.append("连续无效达阈值，本轮停手")
                break
            if pace.quota_left(CHANNEL) <= 0:
                errs.append("日配额用尽，欠账顺延次日")
                break
            try:
                base = known.get(name) or ""
                if not base:
                    page.goto(f"https://www.tianyancha.com/search?key={quote(name)}",
                              timeout=30000, wait_until="domcontentloaded")
                    page.wait_for_timeout(2500)
                    base = page.evaluate(
                        "() => { const a=[...document.querySelectorAll('a')].find(x=>(x.href||'').includes('/company/')); return a?a.href:''; }"
                    ) or ""
                if not base:
                    errs.append(f"{name}: 未找到天眼查主页")
                    pace.record(CHANNEL, valid=False)
                    continue
                inv_url = _find_invest_url(page, base)
                if not inv_url:
                    errs.append(f"{name}: 未找到对外投资页")
                    pace.record(CHANNEL, valid=False)
                    continue
                page.goto(inv_url, timeout=30000, wait_until="domcontentloaded")
                page.wait_for_timeout(3500)
                tables = page.evaluate("""() => {
                  const ts=[...document.querySelectorAll('table')];
                  return ts.map(t=>{
                    const trs=[...t.querySelectorAll('tr')];
                    const head=trs[0]?[...trs[0].cells].map(c=>(c.innerText||'').replace(/\\s+/g,' ').trim()):[];
                    const rows=trs.slice(1).map(tr=>({cells:[...tr.cells].map(c=>(c.innerText||'').replace(/\\s+/g,' ').trim())}));
                    return {head, rows};
                  });
                }""")
                got = _parse_invest_tables(tables, name, inv_url)
                items.extend(got)
                ok_n += 1
                pace.record(CHANNEL, valid=True)
                time.sleep(random.uniform(4, 7))
            except Exception as e:  # noqa: BLE001
                errs.append(f"{name}: {str(e)[:120]}")
                pace.record(CHANNEL, valid=False)
    finally:
        try:
            if page is not None:
                page.close()
        finally:
            try:
                browser.close()
            except Exception:  # noqa: BLE001
                pass
            pw.stop()
    status = "ok" if not errs else ("partial" if ok_n else "failed")
    return CollectResult(source=CHANNEL, items=items, status=status, error="；".join(errs[:5]))
