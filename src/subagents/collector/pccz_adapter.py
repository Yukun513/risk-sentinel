# -*- coding: utf-8 -*-
"""破产重整案件信息网（pccz.court.gov.cn）在线适配器。

移植自哨兵 collectors/pccz.py，改造为「只采集、只产出 RawItem」：
- 逐企业按名称搜索（cbt 参数），仅保留标题含企业全名的公告
- 分页上限 5 页；单企业请求失败重试 3 次（退避 8s/16s/24s）
- 连续 2 家企业无有效响应 → 判定站点异常，本轮停手

端点：POST /pcajxxw/pcgg/gglb  lx=0&wslx=0&ajlx=&cbt={企业名}&pageNum=N
返回 HTML 片段，每页 10 条；详情 ggxq?id=公告ID。

已知召回缺陷（2026-12-29 全量实测确认）：
cbt 对企业长全称召回极差（多家在 T1 有破产记录的企业全名搜返回 0 页 pageinit(0,1)，
简称如「成都中电」可搜出清申案件公告，但这类公告标题常只有案号、不含企业全名），
叠加「标题须含企业全名」过滤后本链路 31 家全量实测命中 0 条。
后续需改为简称/别名检索 + 抓详情正文匹配当事人；当前 26/27 破产实际有效来源为 rmfygg 破产组。
"""
from __future__ import annotations

import re
import time
import urllib.parse
import urllib.request
from datetime import date, timedelta

from src.common.pace import PaceState

from .base import CollectResult, RawItem

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
BASE = "https://pccz.court.gov.cn/pcajxxw/pcgg/"
MAX_PAGES = 5
RETRY_BACKOFF = (8, 16, 24)

ITEM_RE = re.compile(
    r'title="([^"]{8,120})"[^>]*>.*?class="ajlx">\s*([^<]+?)\s*</span>.*?'
    r'class="date">([^<]+)</span>',
    re.S,
)
ID_RE = re.compile(r"ggxq\?id=([a-fA-F0-9]{8,40})")

# 标题里的案号，如 （2026）川01破申3号 / (2025)川0106破3号
CASE_NO_RE = re.compile(r"[（(（]\s*\d{4}\s*[)）]\s*[\u4e00-\u9fa5A-Za-z0-9]{1,20}?(?:破申|破|民破|清申|清算|民算)\d*号?")


def _fetch_page(cbt: str, page: int) -> str:
    body = urllib.parse.urlencode(
        {"lx": "0", "wslx": "0", "ajlx": "", "cbt": cbt, "pageNum": page}
    ).encode("utf-8")
    req = urllib.request.Request(
        BASE + "gglb",
        data=body,
        headers={
            "User-Agent": UA,
            "X-Requested-With": "XMLHttpRequest",
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": BASE + "ggdh?lx=0",
        },
    )
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.read().decode("utf-8", errors="replace")


def parse_items(html: str) -> list[dict]:
    out = []
    for block in re.split(r'<li[^>]*class="clearfix"', html)[1:]:
        m = ITEM_RE.search(block)
        ids = ID_RE.findall(block)
        if m and ids:
            out.append(
                {
                    "title": m.group(1).strip(),
                    "ajlx": m.group(2).strip(),
                    "date": m.group(3).strip(),
                    "id": ids[0],
                }
            )
    return out


def search_company(name: str, pace: PaceState | None = None) -> list[dict]:
    """按企业名搜索，翻页 ≤ MAX_PAGES，返回去重条目。失败抛异常。

    传入 pace 时每次翻页请求前都等待间隔、成功后计入日配额，失败计一次无效。
    """
    items: list[dict] = []
    seen: set[str] = set()
    for page in range(1, MAX_PAGES + 1):
        if pace is not None:
            if pace.quota_left("pccz") <= 0:
                break
            pace.wait("pccz")
        html = None
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                html = _fetch_page(name, page)
                break
            except Exception as e:  # noqa: BLE001
                last_err = e
                if attempt < 2:
                    time.sleep(RETRY_BACKOFF[attempt])
        if html is None:
            if pace is not None:
                pace.record("pccz", valid=False)
            raise last_err or RuntimeError("pccz fetch failed")
        if pace is not None:
            pace.record("pccz", valid=True)
        batch = parse_items(html)
        for it in batch:
            if it["id"] not in seen:
                seen.add(it["id"])
                items.append(it)
        if len(batch) < 10:
            break
    return items


def _case_no(title: str, ajlx: str = "") -> str:
    m = CASE_NO_RE.search(f"{title} {ajlx}")
    return m.group(0).strip() if m else ""


_REL_RE = re.compile(r"(\d+)\s*(分钟|小时|天)前")
_ABS_RE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")


def normalize_date(s: str, today: date | None = None) -> str:
    """把 pccz 的相对时间（'33分钟前' / '2天前'）与绝对日期统一为 YYYY-MM-DD。

    相对时间只精确到日：分钟/小时级归当日，天级往前推。无法解析返回空串。
    """
    s = (s or "").strip()
    if not s:
        return ""
    m = _ABS_RE.search(s)
    if m:
        y, mo, d = m.groups()
        return f"{int(y):04d}-{int(mo):02d}-{int(d):02d}"
    base = today or date.today()
    m = _REL_RE.search(s)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        if unit in ("分钟", "小时"):
            return base.isoformat()
        return (base - timedelta(days=n)).isoformat()
    return ""


def collect(cfg: dict, entities: list[dict], pace: PaceState,
            conn=None, today: str = "") -> CollectResult:
    items: list[RawItem] = []
    errs: list[str] = []
    ok_n = 0
    for ent in entities:
        if (ent.get("status") or "active") != "active":
            continue
        if pace.should_stop("pccz"):
            errs.append("连续无效页达阈值，本轮停手")
            break
        if pace.quota_left("pccz") <= 0:
            errs.append("日配额已用尽，欠账顺延次日")
            break
        name = ent.get("name", "")
        if not name:
            continue
        try:
            raw = search_company(name, pace=pace)
        except Exception as e:  # noqa: BLE001
            errs.append(f"{name}: {e}")
            continue
        ok_n += 1
        for it in raw:
            # cbt 可能被分词拉进弱相关条目，标题必须精确包含企业名
            if name not in it["title"].replace(" ", ""):
                continue
            items.append(
                RawItem(
                    source="pccz",
                    source_id=it["id"],
                    title=it["title"],
                    occur_date=normalize_date(it["date"]),
                    url=f"https://pccz.court.gov.cn/pcajxxw/pcgg/ggxq?id={it['id']}",
                    case_no=_case_no(it["title"], it.get("ajlx", "")),
                    raw_text=it["title"],
                    extra={
                        "announcement_type": it.get("ajlx", ""),
                        "publish_date": it.get("date", ""),
                    },
                )
            )
    status = "ok" if not errs else ("partial" if ok_n else "failed")
    return CollectResult("pccz", items, status, "; ".join(errs)[:500])
