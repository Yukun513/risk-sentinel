# -*- coding: utf-8 -*-
"""人民法院公告网（rmfygg.court.gov.cn）在线适配器。

移植自哨兵 collectors/rmfygg.py，改造为「只采集、只产出 RawItem」：
- 逐企业按名称搜索（searchContent），每页硬上限 15 条，翻页 ≤ 5
- 只保留可进入 35 因子的公告类型（NOTICE_GROUP）：
  * 破产组（破产文书/清算公告/破产公告/债权人会议）→ 27（破产申请审查节点归 26）
  * 诉讼组（起诉状副本及开庭传票/开庭传票 → 18；起诉状副本、上诉状副本 → 17；
    裁判文书/裁判文书（执行）→ 19；执行文书/执行公告 → 20（口径近似）；拍卖/变卖公告 → 25）
- 公示催告、送达公告、遗失声明、行政处罚通知书等非 35 因子类型一律跳过

端点（2026-12-24 实测）：
POST /web/rmfyportal/noticeinfo?p_p_id=noticelist_WAR_rmfynoticeListportlet
     &p_p_lifecycle=2&p_p_resource_id=initNoticeList&...
body: _noticelist_..._searchContent={企业名} + aoData(DataTable, iDisplayStart/Length≤15)
返回 JSON: data[]{noticeContent, tosendPeople, noticeCode, court, publishDate, noticeType, uuid}
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request

from src.common.pace import PaceState

from .base import CollectResult, RawItem

# 真实案号：必须带年份括号 + 「号」结尾，排除纯数字公告 id
CASE_NO_RE = re.compile(
    r"[（(]\s*(?:19|20)\d{2}\s*[)）]\s*[\u4e00-\u9fa5]{0,6}\d{0,6}"
    r"[\u4e00-\u9fa5]{1,6}\d{0,6}号"
)

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
PORTLET = "_noticelist_WAR_rmfynoticeListportlet_"
URL = (
    "https://rmfygg.court.gov.cn/web/rmfyportal/noticeinfo"
    "?p_p_id=noticelist_WAR_rmfynoticeListportlet&p_p_lifecycle=2&p_p_state=normal"
    "&p_p_mode=view&p_p_resource_id=initNoticeList&p_p_cacheability=cacheLevelPage"
    "&p_p_col_id=column-1&p_p_col_count=1"
)
PAGE_SIZE = 15
MAX_PAGES = 5

# 公告类型 → 监控分组。未列出的类型（遗失声明、行政处罚通知书、破产财产拍卖公告等）
# 一律不进监控，避免噪声灌入台账。
NOTICE_GROUP = {
    # 破产类 → 一级「破产」
    "破产文书": "bankruptcy",
    "清算公告": "bankruptcy",
    "破产公告": "bankruptcy",
    "债权人会议": "bankruptcy",
    # 诉讼类 → 一级「司法执行」
    "起诉状副本及开庭传票": "litigation",
    "起诉状副本、上诉状副本": "litigation",
    "上诉状副本": "litigation",
    "开庭传票": "litigation",
    # 公示催告、送达公告不属于 T1 的 35 个风险因子，不纳入监控以免产生孤儿二级事件
    "裁判文书": "litigation",
    "裁判文书（执行）": "litigation",
    "执行文书": "litigation",
    "执行公告": "litigation",
    # 2026-12-30 实测新增：公告网把「执行」与「拍卖」合并成一个类型名，
    # 与上面两个单类型名并存（成都中电投资实测出现 2 条）。
    # 未收录时 25 司法拍卖会稳定零产出，且这些公告会被当噪声丢掉。
    # 注意：该类型名下混杂两种内容——真拍卖处置与纯执行裁定，
    # 不能只看类型名归 25，须按正文细分，见 _refine_notice_type()。
    "执行文书、拍卖": "litigation",
    "拍卖公告": "litigation",
    "变卖公告": "litigation",
}

# 「执行文书、拍卖」合并类型名 → 按正文细分真实类型。
# 实测同类型名下两种内容并存：
#   1) 查封+评估+起拍价+拍卖裁定（成都中电投资 2026 川0108执3967号）→ 确为司法拍卖，归 25；
#   2) 案外人执行异议裁定、中止执行（同企业 2024 川0108执异908号）→ 属执行裁定，归 20。
# 若一律归 25，会把「中止执行」错报成「股权/资产被拍卖」，属实质性误判。
_MERGED_NOTICE = "执行文书、拍卖"
_AUCTION_BODY_HINTS = ("起拍价", "评估价", "变卖价", "司法拍卖网络平台", "拍卖公告", "公开拍卖")


def _refine_notice_type(nt: str, content: str) -> str:
    """把合并类型名按正文细分为可归因的标准类型；其他类型原样返回。"""
    if nt != _MERGED_NOTICE:
        return nt
    body = content or ""
    if any(k in body for k in _AUCTION_BODY_HINTS):
        return "拍卖公告"
    return "执行文书"


def _post(body: dict) -> dict:
    data = urllib.parse.urlencode(body).encode("utf-8")
    req = urllib.request.Request(
        URL,
        data=data,
        headers={
            "User-Agent": UA,
            "X-Requested-With": "XMLHttpRequest",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Referer": "https://rmfygg.court.gov.cn/web/rmfyportal/noticeinfo",
        },
    )
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.loads(r.read().decode("utf-8"))


def _ao(start: int, length: int = PAGE_SIZE) -> str:
    return json.dumps(
        [
            {"name": "sEcho", "value": 1},
            {"name": "iDisplayStart", "value": start},
            {"name": "iDisplayLength", "value": length},
        ]
    )


def search_company(name: str, pace: PaceState | None = None) -> list[dict]:
    items: list[dict] = []
    seen: set[str] = set()
    for page in range(MAX_PAGES):
        if pace is not None:
            if pace.quota_left("rmfygg") <= 0:
                break
            pace.wait("rmfygg")
        try:
            r = _fetch_page(name, page)
        except Exception as e:  # noqa: BLE001
            if pace is not None:
                pace.record("rmfygg", valid=False)
            raise e
        if pace is not None:
            pace.record("rmfygg", valid=True)
        batch = r.get("data") or []
        for it in batch:
            uid = it.get("uuid")
            if uid and uid not in seen:
                seen.add(uid)
                items.append(it)
        if len(batch) < PAGE_SIZE or len(items) >= int(r.get("iTotalDisplayRecords") or 0):
            break
    return items


def _fetch_page(name: str, page: int) -> dict:
    body = {
            PORTLET + k: v
            for k, v in {
                "content": "",
                "searchContent": name,
                "courtParam": "",
                "IEVersion": "ie",
                "flag": "search",
                "noticeType": "",
                "noticeTypeVal": "",
                "noticeSource": "",
                "sourceTypeVal": "",
                "isWebCountNotice": "",
                "aoData": _ao(page * PAGE_SIZE),
        }.items()
    }
    return _post(body)


def _real_case_no(*texts: str) -> str:
    """从公告正文里提真案号；提不到返回空（绝不用公告 id 冒充案号）。"""
    for t in texts:
        if not t:
            continue
        m = CASE_NO_RE.search(t)
        if m:
            return m.group(0).strip()
    return ""


def _party_fields(text: str) -> dict:
    """从公告正文/当事人串提取原告、被告、申请人、执行标的（有标签才取，绝不猜）。"""
    out = {}
    patterns = {
        "plaintiff": r"(?:原告|上诉人|申请人)\s*[:：]\s*([^；;，,。\n]{2,60})",
        "defendant": r"(?:被告|被上诉人|被申请人|被执行人)\s*[:：]\s*([^；;，,。\n]{2,60})",
        "execution_target": r"执行标的(?:金额)?\s*[:：]?\s*([\d,，.]+\s*(?:万)?元?)",
        "asset": r"(?:标的物|涉及资产|拍卖标的|变卖标的)\s*[:：]\s*([^；;，,。\n]{2,80})",
    }
    import re
    for k, pat in patterns.items():
        m = re.search(pat, text or "")
        if m:
            out[k] = m.group(1).strip()
    return out


def _party_of(content: str, name: str, people: str) -> str:
    """尽力从当事人串里截出与目标企业同段的一方，供摘要使用。"""
    for seg in re.split(r"[;；、,，]", people or ""):
        if name in seg:
            return seg.strip()[:60]
    return ""


def collect(cfg: dict, entities: list[dict], pace: PaceState,
            conn=None, today: str = "") -> CollectResult:
    items: list[RawItem] = []
    errs: list[str] = []
    ok_n = 0
    for ent in entities:
        if (ent.get("status") or "active") != "active":
            continue
        if pace.should_stop("rmfygg"):
            errs.append("连续无效页达阈值，本轮停手")
            break
        if pace.quota_left("rmfygg") <= 0:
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
        # 有响应即算有效：搜到 0 条是该企业无公告，属合法结果（不代表无风险）
        ok_n += 1
        for it in raw:
            party = it.get("tosendPeople") or ""
            content = it.get("noticeContent") or ""
            if name not in party and name not in content:
                continue
            nt = it.get("noticeType") or ""
            group = NOTICE_GROUP.get(nt)
            if not group:
                continue  # 非监控类型跳过
            # 合并类型名（执行文书、拍卖）按正文细分为真拍卖或执行裁定，
            # 避免把「中止执行」的裁定错报成司法拍卖。
            raw_nt = nt
            nt = _refine_notice_type(nt, content)
            uid = it.get("uuid") or ""
            ncode = it.get("noticeCode") or ""
            real_case = _real_case_no(content, party)
            # 标题必须含企业名（normalizer 按标题做主体匹配）；
            # 用「类型｜企业名｜案号或日期」结构化拼装，避免无标点长句被硬截断。
            tail = real_case or (it.get("publishDate") or "")[:10]
            title = f"{nt}｜{name}" + (f"｜{tail}" if tail else "")
            items.append(
                RawItem(
                    source="rmfygg",
                    source_id=ncode or uid,
                    title=title,
                    occur_date=(it.get("publishDate") or "")[:10],
                    url=(
                        f"https://rmfygg.court.gov.cn/web/rmfyportal/noticedetail"
                        f"?t={uid}&paramStr={uid}"
                    )
                    if uid
                    else "",
                    case_no=real_case,
                    court=it.get("court") or "",
                    raw_text=content,
                    extra={
                        "announcement_type": nt,
                        # 平台原始类型名：合并类型被细分时，靠它回溯公告网真实口径
                        "notice_type_raw": raw_nt,
                        "uuid": uid,
                        "notice_code": ncode,
                        "group": group,
                        "tosend_people": party,
                        "related_persons": party,
                        **_party_fields(f"{party} {content}"),
                    },
                )
            )
    status = "ok" if not errs else ("partial" if ok_n else "failed")
    return CollectResult("rmfygg", items, status, "; ".join(errs)[:500])
