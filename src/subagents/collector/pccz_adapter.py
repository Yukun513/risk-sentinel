# -*- coding: utf-8 -*-
"""全国企业破产重整案件信息网（pccz.court.gov.cn）在线适配器 —— 公开案件库版。

2026-12-29 重构：从「公开公告库 gglb」迁移到「公开案件库 gkajlb」。

为什么弃用公告库 gglb：
- gglb 的 cbt 仅检索公告标题，而标题常只有案号（如「（2025）川01清申32号」），
  按企业全称搜多家 T1 有破产记录企业返回 0 页（pageinit(0,1)），31 家全量实测命中 0 条。
- gglb 部分正文挂在 PDF 附件中（需下载解析 PDF），链路重。

公开案件库 gkajlb 实测优势：
- 端点：POST /pcajxxw/gkaj/gkajlb，参数 start/end(起止日期)、cbt(检索词)、lx(案件类型)、pageNum。
- 每行直接返回结构化字段：案号、ajlx(破产审查案件/破产案件/强制清算...)、date、经办法院、
  被申请人列表、申请人列表 —— 无需下载 PDF 即可精确核对当事人。
- 案号与立案日期按「案/阶段」组织：破产审查案件对应因子 26 破产申请，破产案件对应因子 27 破产受理重整清算。

防误判铁律：
1. 仅匹配「被申请人」（债务人一方）字段，绝不因目标企业出现在「申请人」（债权人）中而判其破产；
2. 匹配优先级：全称精确匹配 > 名称仅差法律组织形式后缀（有限公司↔股份有限公司，核心字号行业地域全同）>
   简称检索召回后仍需过上述当事人规则；
   反例：清单「成都中电投资管理有限公司」用简称「成都中电」会召回「成都中电线缆有限责任公司」，
   核心名不同，当事人匹配直接拒绝。
"""
from __future__ import annotations

import re
import time
import urllib.parse

import requests

from src.common.pace import PaceState

from .base import CollectResult, RawItem

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
SITE = "https://pccz.court.gov.cn"
BASE = f"{SITE}/pcajxxw/pcgg/"
CASE_PAGE = f"{SITE}/pcajxxw/gkaj/gkaj?lx=999"
CASE_LIST_URL = f"{SITE}/pcajxxw/gkaj/gkajlb"
CASE_DETAIL_URL = f"{SITE}/pcajxxw/gkaj/gkajxq"

MAX_PAGES = 3
PAGE_SIZE = 10
RETRY_BACKOFF = (4, 8, 16)

# 案件类型 → 标准因子编号（仅收破产申请与破产受理/案件；强制清算/上诉/监督不混入破产口径）
TYPE_TO_FACTOR = {
    "破产审查案件": "26",
    "破产案件": "27",
}

ID_RE = re.compile(r"gkajxq\?id=([^&\"'\s]+)")
ABS_DATE_RE = re.compile(r"(\d{4})-(\d{1,2})-(\d{1,2})")

# 常见行政区划前缀（名称中不带「省/市」字的简称写法），用于生成简称检索词
_REGION_PREFIX_RE = re.compile(
    r"^(?:中国[（(][^)）]+[）)]|"
    r"四川|成都|重庆|陕西|西安|浙江|宁波|广东|深圳|佛山|上海|北京|天津|山西|山东|江苏|苏州|南京|"
    r"湖北|武汉|湖南|长沙|河南|郑州|河北|石家庄|安徽|合肥|福建|厦门|福州|江西|南昌|辽宁|沈阳|大连|"
    r"吉林|黑龙江|贵州|贵阳|云南|昆明|广西|南宁|甘肃|兰州|青海|海南|海口|内蒙古|宁夏|银川|新疆|西藏)"
)


def _norm_text(s: str) -> str:
    return re.sub(r"\s+", "", s or "")


def _strip_org_suffix(s: str) -> str:
    """仅去除末尾法律组织形式后缀（不动行业/地域字），用于有限公司↔股份公司等价归一。"""
    t = _norm_text(s)
    for suf in ("股份有限公司", "有限责任公司", "有限公司"):
        if t.endswith(suf):
            return t[: -len(suf)]
    return t


def make_short_keyword(name: str) -> str:
    """从企业全称提取用于案件库 cbt 兜底检索的核心简称（长度 ≥4 才返回）。"""
    s = (name or "").strip()
    if not s:
        return ""
    # 去自贸区括号前缀（如「中国（四川）自由贸易试验区」→ 先去括号部分再迭代去地域）
    s = re.sub(r"^中国[（(][^)）]+[）)]", "", s)
    prev = None
    while prev != s:
        prev = s
        s = _REGION_PREFIX_RE.sub("", s)
        s = re.sub(r"^[\u4e00-\u9fa5]{2,4}(?:省|市|自治区)", "", s)
        s = re.sub(r"(?:自由贸易试验区|自贸试验区)$", "", s)
    s = _strip_org_suffix(s)
    s = re.sub(r"集团$", "", s)
    return s if len(s) >= 4 else ""


def _split_parties(text: str) -> list[str]:
    parts = re.split(r"[,，、;；]", text or "")
    return [p.strip() for p in parts if p and p.strip()]


def parse_case_items(html: str) -> list[dict]:
    """解析公开案件库列表 HTML 片段 → 结构化案件条目列表。"""
    out: list[dict] = []
    for block in re.split(r'<li[^>]*class="clearfix"', html)[1:]:
        m_id = ID_RE.search(block)
        if not m_id:
            continue
        m_case = re.search(r'<a[^>]*title="([^"]+)"[^>]*>', block) or re.search(r'<h4[^>]*>(.*?)</h4>', block, re.S)
        case_no = re.sub(r"\s+", "", m_case.group(1)) if m_case else ""
        m_type = re.search(r'class="ajlx">([^<]*)<', block)
        m_date = re.search(r'class="date">([^<]*)<', block)
        m_court = re.search(r"经办法院\s*[:：]\s*([^<\n]+)", block)

        applicants: list[str] = []
        respondents: list[str] = []
        debtors: list[str] = []
        for attr_title in re.findall(r'title="([^"]+)"', block):
            if attr_title.startswith("申请人"):
                applicants.extend(_split_parties(attr_title.split(":", 1)[-1].split("：", 1)[-1]))
            elif attr_title.startswith("被申请人"):
                respondents.extend(_split_parties(attr_title.split(":", 1)[-1].split("：", 1)[-1]))
            elif attr_title.startswith(("债务人", "当事人")):
                debtors.extend(_split_parties(attr_title.split(":", 1)[-1].split("：", 1)[-1]))
        # 兼容个别未带 title 属性的纯文本渲染
        if not applicants and not respondents and not debtors:
            for pm in re.finditer(r"<p[^>]*>(.*?)</p>", block, re.S):
                txt = re.sub(r"<[^>]+>", "", pm.group(1)).strip()
                if txt.startswith("申请人"):
                    applicants.extend(_split_parties(txt.split(":", 1)[-1].split("：", 1)[-1]))
                elif txt.startswith("被申请人"):
                    respondents.extend(_split_parties(txt.split(":", 1)[-1].split("：", 1)[-1]))

        out.append({
            "id": m_id.group(1).strip(),
            "case_no": case_no,
            "ajlx": (m_type.group(1).strip() if m_type else ""),
            "date": (m_date.group(1).strip() if m_date else ""),
            "court": (m_court.group(1).strip() if m_court else ""),
            "applicants": applicants,
            "respondents": respondents,
            "debtors": debtors,
        })
    return out


def classify_case_type(item: dict) -> str:
    """返回标准因子编号 '26' / '27'；非破产申请/破产案件类型返回 ''（不混入 35 因子）。"""
    ajlx = (item.get("ajlx") or "").strip()
    if ajlx in TYPE_TO_FACTOR:
        return TYPE_TO_FACTOR[ajlx]
    # 类型标签缺失时仅按案号中的「破申」兜底识别 26，其余不乱猜
    cno = item.get("case_no") or ""
    if not ajlx and "破申" in cno:
        return "26"
    return ""


def match_party(ent: dict, item: dict) -> tuple[bool, str, str]:
    """核对目标企业是否为案件的「被申请人/债务人」一方。

    返回 (是否匹配, 匹配依据, 命中的被申请人名称)。绝不使用「申请人」字段。
    """
    parties = item.get("respondents") or item.get("debtors") or []
    exact_names = {_norm_text(ent.get("name", ""))} | {
        _norm_text(a) for a in (ent.get("aliases") or []) if a
    }
    ent_org = _strip_org_suffix(ent.get("name", ""))
    alias_orgs = {_strip_org_suffix(a) for a in (ent.get("aliases") or []) if a}

    for p in parties:
        np = _norm_text(p)
        if np and np in exact_names:
            return True, "exact", p
    for p in parties:
        op = _strip_org_suffix(p)
        # 组织形式变体（有限公司↔股份公司）要求去后缀后主体核心串完全相等且足够长，防泛匹配
        if len(op) >= 4 and (op == ent_org or op in alias_orgs):
            return True, "org_form_variant", p
    return False, "", ""


def normalize_date(s: str, today=None) -> str:
    """案件库日期为绝对 YYYY-MM-DD；保留旧版相对时间兼容以维持工具函数契约。"""
    from datetime import date, timedelta
    m = ABS_DATE_RE.search(s or "")
    if m:
        y, mo, d = m.groups()
        return f"{int(y):04d}-{int(mo):02d}-{int(d):02d}"
    txt = (s or "").strip()
    base = today or date.today()
    mr = re.search(r"(\d+)\s*(分钟|小时|天)前", txt)
    if mr:
        n, unit = int(mr.group(1)), mr.group(2)
        return base.isoformat() if unit in ("分钟", "小时") else (base - timedelta(days=n)).isoformat()
    return ""


def _fetch_case_page(keyword: str, page: int) -> str:
    body = urllib.parse.urlencode(
        {"start": "", "end": "", "cbt": keyword, "lx": "", "pageNum": page}
    ).encode("utf-8")
    r = requests.post(
        CASE_LIST_URL,
        data=body,
        headers={
            "User-Agent": UA,
            "X-Requested-With": "XMLHttpRequest",
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": CASE_PAGE,
        },
        timeout=25,
    )
    r.raise_for_status()
    r.encoding = "utf-8"
    return r.text


def search_cases(keyword: str, pace: PaceState | None = None, max_pages: int = MAX_PAGES) -> list[dict]:
    """按检索词翻页查询公开案件库，返回按案件 id 去重的条目列表。失败抛异常。"""
    items: list[dict] = []
    seen: set[str] = set()
    for page in range(1, max_pages + 1):
        if pace is not None:
            if pace.quota_left("pccz") <= 0:
                break
            pace.wait("pccz")
        html = None
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                html = _fetch_case_page(keyword, page)
                break
            except Exception as e:  # noqa: BLE001
                last_err = e
                if attempt < 2:
                    time.sleep(RETRY_BACKOFF[attempt])
        if html is None:
            if pace is not None:
                pace.record("pccz", valid=False)
            raise last_err or RuntimeError("pccz case list fetch failed")
        if pace is not None:
            pace.record("pccz", valid=True)
        batch = parse_case_items(html)
        for it in batch:
            if it["id"] not in seen:
                seen.add(it["id"])
                items.append(it)
        if len(batch) < PAGE_SIZE:
            break
    return items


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
        name = (ent.get("name") or "").strip()
        if not name:
            continue

        matched: dict[str, tuple[dict, str, str, str]] = {}
        try:
            raw_full = search_cases(name, pace=pace)
            for it in raw_full:
                code = classify_case_type(it)
                if not code:
                    continue
                ok, basis, party = match_party(ent, it)
                if ok:
                    matched[it["id"]] = (it, code, basis, party)
            # 全称无有效命中且核心简称有效时，用简称兜底召回再经当事人规则过滤
            if not matched:
                short_kw = make_short_keyword(name)
                if short_kw and short_kw != name:
                    raw_short = search_cases(short_kw, pace=pace)
                    for it in raw_short:
                        if it["id"] in matched:
                            continue
                        code = classify_case_type(it)
                        if not code:
                            continue
                        ok, basis, party = match_party(ent, it)
                        if ok:
                            matched[it["id"]] = (it, code, basis, party)
        except Exception as e:  # noqa: BLE001
            errs.append(f"{name}: {e}")
            continue

        ok_n += 1
        for it, code, basis, party in matched.values():
            ajlx = it.get("ajlx") or ("破产审查案件" if code == "26" else "破产案件")
            cno = it.get("case_no") or ""
            court = it.get("court") or ""
            occur = normalize_date(it.get("date") or "")
            title = f"{ajlx}：{cno}｜被申请人：{ent['name']}｜经办法院：{court}" if court else f"{ajlx}：{cno}｜被申请人：{ent['name']}"
            resp_txt = "、".join(it.get("respondents") or []) or party
            app_txt = "、".join(it.get("applicants") or [])
            raw_text = (
                f"案号 {cno}，{ajlx}，经办法院：{court}，被申请人：{resp_txt}，申请人：{app_txt}。"
                f"（案件库当事人归属主体：{ent['name']}，匹配方式：{basis}）"
            )
            items.append(
                RawItem(
                    source="pccz",
                    source_id=it["id"],
                    title=title,
                    occur_date=occur,
                    url=f"{CASE_DETAIL_URL}?id={it['id']}&lx=0",
                    case_no=cno,
                    court=court,
                    raw_text=raw_text,
                    extra={
                        "announcement_type": ajlx,
                        "factor_code": code,
                        "sub_type": ajlx,
                        "publish_date": it.get("date") or "",
                        "applicants": it.get("applicants") or [],
                        "respondents": it.get("respondents") or [],
                        "match_basis": basis,
                        "case_id": it["id"],
                    },
                )
            )

    status = "ok" if not errs else ("partial" if ok_n else "failed")
    return CollectResult("pccz", items, status, "; ".join(errs)[:500])
