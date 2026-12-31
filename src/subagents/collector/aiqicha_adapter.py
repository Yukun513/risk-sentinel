# -*- coding: utf-8 -*-
"""爱企查（aiqicha.baidu.com）在线适配器 —— requests + 登录 cookie + aqc_ssr 签名。

覆盖 T1 35 因子中爱企查可支撑的部分：
- 10 经营状态变更：openStatus 快照 diff（P0）
- 01–08 工商字段/名单变更：basicAllDataAjax + directors/shares 列表快照 diff
  （免费账号工商变更记录明细列表 remainCount=0 不开放，用当前值快照 diff 替代）
- 09 实控人变更：详情页 suspectholder（疑似实控人）平台脱敏值快照 diff（P1，注明需人工复核）
- 11 经营异常、24 股权冻结、28 股权出质：/details/*Ajax 当前明细列表 + 存量 total
  首扫只建基线不产事件；之后新增明细产 list_add 事件，明细接口拿不到的新增计数产 stock_delta 兜底。
- 17 立案信息（filinginfoAjax）、18 开庭公告（opennoticeAjax）：免费明细接口（免签名头已实测可用），
  同样首扫建基线、后续新增明细逐条产 list_add 事件（非存量因子，T1 按 accumulate 累加；
  T1 侧另按归一化案号跨源去重，避免与 rmfygg 同一案件重复加数）。
  注：17/18 的爱企查 total 虽同步落 aqc_factor_base 备查，但因不在 STOCK_FACTOR_CODES 中，不会触发 max 覆盖。
- 32 对外投资：basicAllData 的 investRecordData.total 写入存量计数表供 T1 更新。
- 12 严重违法失信（/detail/illegalAjax）、14 欠税公告（/c/overduetaxsAjax）、
  16 抽查检查（/c/randominspectionAjax + /c/doublecheckupAjax，双随机检查结果抓
  /c/doublecheckupdetail 详情页内嵌 JSON）、13 行政处罚（/details/penaltiesAjax
  仅 tabs 条数，明细被 limitForward 配额墙拦截）：2026-12-30 新增，均免签名头。

重要防假数据与防串主体规则：
1. /detail/*Ajax 必须带 aqc_ssr = base64(毫秒时间戳 + 'cal110' + UA)、Zx-Open-Url、Referer，
   否则服务端 status=0 却返回随机无关企业的蜜罐数据。
2. 搜索匹配支持 expected_cc：存在同名企业时优先选 regNo == credit_code 的主体，
   避免误配已注销的同名公司（2026-12-29 陕西大江置业实测案例）。
3. 每次回写快照前必须核对 basicData.unifiedCode 与清单 credit_code 一致；不一致直接判失败，绝不写快照/事件。
4. collect 结束自行 commit 本地快照事务（独立调用本适配器也会落盘）。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
import urllib.parse
from pathlib import Path
from typing import Any

from src.common.pace import PaceState
from src.common.timeutil import now_cst, now_iso

from .base import CollectResult, RawItem

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

SITE = "https://aiqicha.baidu.com"

SNAPSHOT_SCHEMA = """
CREATE TABLE IF NOT EXISTS aqc_snapshot (
  entity_name TEXT PRIMARY KEY,
  self_risk INTEGER,
  union_risk INTEGER,
  open_status TEXT,
  pid TEXT,
  reg_no TEXT,
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS aqc_biz_snapshot (
  entity_name TEXT PRIMARY KEY,
  credit_code TEXT DEFAULT '',
  pid TEXT DEFAULT '',
  ent_name TEXT DEFAULT '',
  reg_addr TEXT DEFAULT '',
  scope TEXT DEFAULT '',
  reg_capital TEXT DEFAULT '',
  paidin_capital TEXT DEFAULT '',
  legal_person TEXT DEFAULT '',
  directors TEXT DEFAULT '[]',
  shareholders TEXT DEFAULT '[]',
  suspect_holder TEXT DEFAULT '',
  updated_at TEXT
);
CREATE TABLE IF NOT EXISTS aqc_factor_base (
  entity_name TEXT NOT NULL,
  factor_code TEXT NOT NULL,
  stock_total INTEGER DEFAULT 0,
  updated_at TEXT,
  PRIMARY KEY(entity_name, factor_code)
);
CREATE TABLE IF NOT EXISTS aqc_factor_items (
  entity_name TEXT NOT NULL,
  factor_code TEXT NOT NULL,
  item_key TEXT NOT NULL,
  summary TEXT DEFAULT '',
  is_active INTEGER DEFAULT 1,
  updated_at TEXT,
  PRIMARY KEY(entity_name, factor_code, item_key)
);
CREATE TABLE IF NOT EXISTS aqc_intel_state (
  entity_name TEXT PRIMARY KEY,
  initialized_at TEXT
);
"""

# 列表型明细规格：(factor_code, label, 接口路径元组)；一条 spec 可聚合多个接口（16 抽查检查+双随机）。
# 11/24/28 属存量因子；17/18 及 12/14/16 亦写 aqc_factor_base 计数，但 T1 侧按因子语义消费。
# 注：2026-12-30 实测这些 /details 与 /c、/detail 接口免签名头均返回真实数据；
#     路径前缀因接口而异（/details/、/c/、/detail/），故直接登记完整路径。
STOCK_LIST_SPECS = [
    ("11", "经营异常", ("/details/abnormalAjax",)),
    ("24", "股权冻结", ("/details/stockFreezeAjax",)),
    ("28", "股权出质", ("/details/equityPledgeAjax",)),
    ("17", "立案信息", ("/details/filinginfoAjax",)),
    ("18", "开庭公告", ("/details/opennoticeAjax",)),
    ("12", "严重违法失信", ("/detail/illegalAjax",)),
    ("14", "欠税公告", ("/c/overduetaxsAjax",)),
    # 16 抽查检查 = 抽查检查（/c/randominspectionAjax，自带检查结果）
    #             + 双随机抽检（/c/doublecheckupAjax，检查结果在详情页 /c/doublecheckupdetail）
    ("16", "抽查检查", ("/c/randominspectionAjax", "/c/doublecheckupAjax")),
]

# 仅计数型规格：(factor_code, label, 接口路径)。接口只返回 tabs 条数，明细被
# limitForward 配额墙拦截（loginUser 免费账号 remainCount=0），故只回写计数，不产明细。
COUNT_ONLY_SPECS = [
    ("13", "行政处罚", "/details/penaltiesAjax"),
]

BIZ_DIFF_SPECS = [
    ("01", "ent_name", "text"),
    ("02", "reg_addr", "text"),
    ("03", "scope", "text"),
    ("04", "reg_capital", "text"),
    ("05", "paidin_capital", "text"),
    ("06", "legal_person", "text"),
    ("07", "directors", "set"),
    ("08", "shareholders", "set"),
    ("09", "suspect_holder", "text"),
]

# 单个企业单因子单轮最多产出的新增明细事件数；超出部分留在库外（不标 known）顺延下轮，避免一次性灌爆下游
_MAX_NEW_EVENTS_PER_CODE = 20
# 16 抽查检查历史空摘要自愈：单家单轮最多补抓详情页条数（避免一次性涌入大量详情请求）
_MAX_XUNJIAN_HEAL_PER_ROUND = 5
# 错误/提示串落 source_state 的长度上限（原 800 会静默截断靠后企业的错误）
_MAX_ERROR_LEN = 4000


def _profile_dir(cfg: dict) -> Path:
    return Path(cfg.get("sources", {}).get("aiqicha_profile") or "chrome-profiles/aiqicha")


def _sub_interval(cfg: dict) -> float:
    return float((cfg.get("pace") or {}).get("aiqicha_sub_interval_sec", 3.0))


def _ts(today: str) -> str:
    """today 可能只传 YYYY-MM-DD（orchestrator 传入日期），统一补齐到秒级时间戳防同日幂等冲突。"""
    if today and len(today) >= 19:
        return today[:19]
    if today and len(today) == 10:
        return f"{today} {now_cst().strftime('%H:%M:%S')}"
    return now_iso()[:19]


def _short_label(code: str) -> str:
    from src.subagents.normalizer.factors import FACTORS
    return FACTORS[code].short


def _ajax_headers(pid: str, extra: dict | None = None) -> dict:
    ts = int(time.time() * 1000)
    open_url = f"{SITE}/company_detail_{pid}"
    h = {
        "X-Requested-With": "XMLHttpRequest",
        "Zx-Open-Url": open_url,
        "Referer": open_url,
        "aqc_ssr": base64.b64encode(f"{ts}cal110{UA}".encode("utf-8")).decode("ascii"),
    }
    if extra:
        h.update(extra)
    return h


def export_cookies(profile: Path) -> list[dict]:
    """读取本地 chrome profile 的 Cookie。

    目录不存在时直接返回空，不创建空 profile 去跑匿名会话（否则会拿到 BAIDUID 等
    匿名 Cookie 被当成「已登录」，导致 make_session 不回退到静态 Cookie）。
    """
    if not profile.exists():
        return []
    from playwright.sync_api import sync_playwright

    pw = sync_playwright().start()
    ctx = pw.chromium.launch_persistent_context(
        str(profile), headless=True, args=["--no-proxy-server"], user_agent=UA, locale="zh-CN"
    )
    try:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(f"{SITE}/", timeout=45000, wait_until="domcontentloaded")
        page.wait_for_timeout(3000)
        return ctx.storage_state().get("cookies", [])
    finally:
        ctx.close()
        pw.stop()


def resolve_cookie_str(cfg: dict | None = None) -> str:
    """从环境变量或配置读取 Cookie 字符串（免开浏览器）。

    优先级：环境变量 AIQICHA_COOKIE > cfg.sources.aiqicha_cookie > cfg.sources.aiqicha_cookie_file。
    """
    env_ck = os.environ.get("AIQICHA_COOKIE") or ""
    if env_ck.strip():
        return env_ck.strip()
    src = (cfg or {}).get("sources") or {}
    ck = str(src.get("aiqicha_cookie") or "").strip()
    if ck:
        # 防御：兼容历史被路径拼接污染（如 D:\...\BAIDUID=...）的 Cookie 字符串
        if "BAIDUID=" in ck and not ck.startswith("BAIDUID="):
            ck = ck[ck.index("BAIDUID="):]
        return ck
    fp = src.get("aiqicha_cookie_file") or ""
    if fp:
        p = Path(fp)
        if not p.is_absolute():
            p = Path(__file__).resolve().parents[3] / p
        if p.exists():
            return p.read_text(encoding="utf-8").strip()
    return ""


def export_cookies_cdp(cdp_url: str) -> list[dict]:
    """从已登录的 CDP Chrome 导出 cookie（复用人工登录态）。"""
    from playwright.sync_api import sync_playwright

    if not cdp_url:
        return []
    pw = sync_playwright().start()
    browser = None
    try:
        browser = pw.chromium.connect_over_cdp(cdp_url)
        if not browser.contexts:
            return []
        return browser.contexts[0].cookies()
    finally:
        # connect_over_cdp 失败（CDP Chrome 未启动）时 browser 仍是 None，也必须 stop()：
        # 否则 sync playwright 的事件循环残留在本进程，后续 export_cookies() 会抛
        # 「using Playwright Sync API inside the asyncio loop」，导致本地 chrome profile
        # 兜底一并失效、make_session 返回 None（CDP 未运行的环境中 100% 复现）。
        if browser is not None:
            try:
                browser.close()
            except Exception:  # noqa: BLE001
                pass
        pw.stop()


class BrowserSearcher:
    """requests SSR 搜索返回空结果时的兜底：用 CDP 浏览器打开搜索页读取 pageData。"""

    def __init__(self, cdp_url: str):
        from playwright.sync_api import sync_playwright

        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.connect_over_cdp(cdp_url)
        ctx = self.browser.contexts[0]
        self.page = ctx.new_page()

    def search(self, name: str, expected_cc: str = "") -> dict[str, Any] | None:
        self.page.goto(f"{SITE}/s?q=" + urllib.parse.quote(name), timeout=40000, wait_until="domcontentloaded")
        self.page.wait_for_timeout(2500)
        d = self.page.evaluate("() => window.pageData || null") or {}
        rl = ((d.get("result") or {}).get("resultList") or [])
        return _pick_search_ent(rl, name, expected_cc, d.get("isLogin"))

    def close(self) -> None:
        try:
            self.page.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.browser.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.pw.stop()
        except Exception:  # noqa: BLE001
            pass


def _has_login_cookie(cookies: list[dict] | None) -> bool:
    """浏览器导出的 Cookie 必须含非空 BDUSS 才算已登录。

    匿名会话也有 BAIDUID / _s53_d91_ 等 Cookie，只看「cookies 非空」会把未登录当已登录，
    既不会回退下一级 Cookie 来源，也会整轮「未精确匹配到主体」而误报。
    """
    return any(
        c.get("name") == "BDUSS" and str(c.get("value") or "").strip()
        for c in (cookies or []) if isinstance(c, dict)
    )


def _has_login_str(ck: str | None) -> bool:
    """Cookie 字符串是否含非空 BDUSS。"""
    m = re.search(r"(?:^|;\s*)BDUSS=([^;]+)", ck or "")
    return bool(m and m.group(1).strip())


_RETRY_MOUNTED_ATTR = "_aiqicha_retry_mounted"


def _mount_retry(sess) -> None:
    """挂载有限重试（GET 幂等请求遇 429/5xx 退避重试），降低单次抖动让整因子失败的概率。"""
    if getattr(sess, _RETRY_MOUNTED_ATTR, False):
        return
    try:
        from requests.adapters import HTTPAdapter
        from urllib3.util.retry import Retry

        retry = Retry(
            total=2,
            connect=2,
            read=2,
            status=2,
            backoff_factor=1.0,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET"}),
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        setattr(sess, _RETRY_MOUNTED_ATTR, True)
    except Exception:  # noqa: BLE001  测试替身/精简环境无 urllib3 适配器时不阻断采集
        pass


def make_session(cfg_or_profile=None, cdp_url: str = ""):
    """构建 requests 会话，Cookie 优先级：CDP 已登录 Chrome -> 本地 chrome profile -> 静态配置 Cookie 字符串。

    实测说明：静态配置 Cookie 容易因爱企查风控 token 轮换而过期，导致 /s 搜索降级返回无关蜜罐结果；
    因此优先使用浏览器实时新鲜 Cookie，静态配置 Cookie（aiqicha_cookie / AIQICHA_COOKIE）仅作无浏览器环境的兜底。
    每一级导出后都必须含非空 BDUSS（已登录）才被采用，否则继续回退下一级；三级都无有效登录态返回 None。
    兼容 make_session(profile_path) 与 make_session(cfg, cdp_url=...) 两种调用方式。
    """
    import requests

    if isinstance(cfg_or_profile, dict):
        cfg = cfg_or_profile
        profile = _profile_dir(cfg)
        if not cdp_url:
            cdp_url = (cfg.get("sources") or {}).get("cdp_url") or os.environ.get("RISK_CDP_URL") or "http://127.0.0.1:9222"
    else:
        cfg = {}
        profile = Path(cfg_or_profile) if cfg_or_profile else _profile_dir({})
        if not cdp_url:
            cdp_url = os.environ.get("RISK_CDP_URL") or "http://127.0.0.1:9222"

    sess = requests.Session()
    _mount_retry(sess)
    cookies: list[dict] = []
    if cdp_url:
        try:
            cdp_ck = export_cookies_cdp(cdp_url)
            cookies = cdp_ck if _has_login_cookie(cdp_ck) else []
        except Exception:  # noqa: BLE001
            cookies = []
    if not cookies:
        try:
            prof_ck = export_cookies(profile)
            cookies = prof_ck if _has_login_cookie(prof_ck) else []
        except Exception:  # noqa: BLE001
            cookies = []
    if cookies:
        for c in cookies:
            domain = c.get("domain", ".baidu.com")
            if "baidu.com" in domain or "aiqicha" in domain:
                sess.cookies.set(c["name"], c["value"], domain=".baidu.com")
        sess.headers.update({"User-Agent": UA, "Referer": f"{SITE}/"})
        return sess

    ck = resolve_cookie_str(cfg)
    if ck and _has_login_str(ck):
        sess.headers.update({"User-Agent": UA, "Referer": f"{SITE}/", "Cookie": ck})
        return sess
    return None


# selfIntelData（/riskv2/riskBannerTotalajax）变更动态映射：补齐列表接口覆盖不到的硬缺口。
# 注意：06 法代/01 工商/18 开庭已有更精确的工商快照或免费明细接口，不在此重复产事件，防 T1 重复累加。
def map_intel_factor(change_content: str) -> tuple[str, str] | None:
    cc = change_content or ""
    if "失信" in cc:
        return "21", "失信被执行人"
    if "限制消费令" in cc:
        return "22", "限制高消费"
    if "终本" in cc:
        return "23", "终本案件"
    if "破产" in cc:
        if "申请" in cc and "受理" not in cc:
            return "26", "破产申请"
        return "27", "破产受理重整清算"
    if "被执行人" in cc and "失信" not in cc:
        return "20", "被执行人"
    return None


def fetch_risk_intel(sess, pid: str) -> list[dict]:
    """纯 requests 拉取风险变更动态 selfIntelData（实测不受 limitForward 配额墙限制）。"""
    r = sess.get(
        f"{SITE}/riskv2/riskBannerTotalajax",
        params={"pid": pid},
        headers={"X-Requested-With": "XMLHttpRequest", "Referer": f"{SITE}/company_detail_{pid}"},
        timeout=20,
    )
    if r.status_code != 200:
        raise RuntimeError(f"riskBannerTotalajax HTTP {r.status_code}")
    d = r.json()
    data = d.get("data") or {}
    out = data.get("selfIntelData")
    return out if isinstance(out, list) else []


def _pack_search_ent(ent: dict, logged_in) -> dict[str, Any]:
    risk = ent.get("risk") or {}
    return {
        "pid": ent.get("pid", ""),
        "self_risk": risk.get("selfRiskTotal"),
        "union_risk": risk.get("unionRiskTotal"),
        "open_status": ent.get("openStatus", ""),
        "reg_no": ent.get("regNo", ""),
        "logged_in": logged_in,
    }


def _pick_search_ent(rl: list[dict], name: str, expected_cc: str = "", logged_in=None) -> dict[str, Any]:
    if expected_cc:
        for ent in rl:
            if (ent.get("regNo") or "") == expected_cc:
                return _pack_search_ent(ent, logged_in)
    for ent in rl:
        title = (ent.get("titleName") or ent.get("entName") or "")
        title = title.replace("<em>", "").replace("</em>", "")
        if title == name or (ent.get("regNo") and ent.get("regNo") == name):
            return _pack_search_ent(ent, logged_in)
    return {"pid": "", "self_risk": None, "union_risk": None,
            "open_status": "", "reg_no": "", "logged_in": logged_in, "empty": True}


def search_company(sess, name: str, expected_cc: str = "") -> dict[str, Any] | None:
    """搜索并精确匹配企业。存在同名企业时优先选 regNo == expected_cc 的主体，防串到已注销同名公司。"""
    r = sess.get(f"{SITE}/s?q=" + urllib.parse.quote(name), timeout=25)
    h = r.text
    marker = "window.pageData = "
    i = h.find(marker)
    if i < 0:
        return None
    try:
        d = json.JSONDecoder().raw_decode(h[i + len(marker):])[0]
    except Exception:  # noqa: BLE001
        return None
    rl = (d.get("result") or {}).get("resultList") or []
    return _pick_search_ent(rl, name, expected_cc, d.get("isLogin"))


def _fetch_compdata(sess, path: str, pid: str, params: dict | None = None, need_sign: bool = True) -> dict:
    q = {"pid": pid, "page": 1}
    if params:
        q.update(params)
    h = _ajax_headers(pid) if need_sign else {
        "X-Requested-With": "XMLHttpRequest", "Referer": f"{SITE}/company_detail_{pid}"
    }
    r = sess.get(f"{SITE}{path}", params=q, headers=h, timeout=25)
    d = r.json()
    if d.get("status") != 0 or not isinstance(d.get("data"), (dict, list)):
        raise RuntimeError(f"{path} status={d.get('status')} msg={d.get('msg')}")
    return d


def fetch_basic_all(sess, pid: str) -> dict:
    """拉取工商基础全量数据（带 aqc_ssr 签名头）。"""
    d = _fetch_compdata(sess, "/detail/basicAllDataAjax", pid, need_sign=True)
    data = d["data"]
    if not isinstance(data, dict) or not (data.get("basicData") or {}).get("entName"):
        raise RuntimeError("basicAllDataAjax 未返回有效工商基础数据")
    return data


def fetch_suspect_holder(sess, pid: str) -> str:
    """从详情页 pageData 取疑似实控人脱敏名（尽力而为，失败返回空串）。"""
    try:
        url = f"{SITE}/company_detail_{pid}"
        r = sess.get(url, headers={"Referer": f"{SITE}/"}, timeout=20)
        i = r.text.find("window.pageData = ")
        if i < 0:
            return ""
        pd = json.JSONDecoder().raw_decode(r.text[i + len("window.pageData = "):])[0]
        sh = ((pd.get("result") or {}).get("suspectholder") or {})
        return (sh.get("name") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def fetch_module_pages(sess, pid: str, path: str, need_sign: bool = True, max_pages: int = 5,
                       start_page: int = 1, already: int = 0, nap=None) -> list[dict]:
    """拉取分页列表直到凑满 total 或达到 max_pages。

    start_page>1 用于承接调用方已取到的第 1 页（already 为已取条数），避免第 1 页重复请求；
    每页之间通过 nap() 保持节拍，避免连续分页请求放大风控。
    """
    items: list[dict] = []
    for page in range(start_page, start_page + max_pages):
        if page > start_page and nap is not None:
            nap()
        d = _fetch_compdata(sess, path, pid, params={"page": page}, need_sign=need_sign)
        data = d.get("data") if isinstance(d.get("data"), dict) else {}
        batch = (data or {}).get("list") or []
        items.extend(x for x in batch if isinstance(x, dict))
        total = int((data or {}).get("total") or 0)
        if not batch or (total and already + len(items) >= total):
            break
    return items


_DC_DETAILS_RE = re.compile(r'"details"\s*:\s*(\[.*?\])', re.S)


def fetch_doublecheck_result(sess, pid: str, detail_url: str) -> dict:
    """双随机抽检的检查结果只在详情页 HTML 内嵌 JSON 里，按 details 聚合。

    返回 {"inspectionResult": 去重后的结果串, "inspectionAbnormal": 异常项明细}；
    请求失败或解析不到时返回空串（留空不猜，不填默认「未发现问题」）。
    """
    out = {"inspectionResult": "", "inspectionAbnormal": ""}
    if not detail_url:
        return out
    url = detail_url if detail_url.startswith("http") else f"{SITE}{detail_url}"
    try:
        r = sess.get(url, headers={"Referer": f"{SITE}/company_detail_{pid}"}, timeout=25)
        m = _DC_DETAILS_RE.search(r.text or "")
        if not m:
            return out
        details = json.loads(m.group(1))
    except Exception:  # noqa: BLE001
        return out
    results: list[str] = []
    abnormal: list[str] = []
    for d in (details if isinstance(details, list) else []):
        if not isinstance(d, dict):
            continue
        res = _clean_val(d.get("raninsCheckResName"))
        item_name = _clean_val(d.get("raninsItemName"))
        if res and res not in results:
            results.append(res)
        if res and res != "未发现问题":
            abnormal.append(f"{item_name}:{res}" if item_name else res)
    out["inspectionResult"] = "；".join(results)
    out["inspectionAbnormal"] = "；".join(dict.fromkeys(abnormal))
    return out


def fetch_opennotice_detail(sess, pid: str, detail_url: str) -> dict:
    """抓取爱企查开庭公告详情页（SSR window.pageData）中的原被告、案由、案号、法院、正文。"""
    out = {"caseNo": "", "caseReason": "", "hearingDate": "", "court": "", "plaintiff": "",
           "defendant": "", "content": "", "pureRole": "", "tribunal": ""}
    if not detail_url:
        return out
    url = detail_url if detail_url.startswith("http") else f"{SITE}{detail_url}"
    try:
        r = sess.get(url, headers={"Referer": f"{SITE}/company_detail_{pid}"}, timeout=25)
        text = r.text or ""
        key = "window.pageData = "
        i = text.find(key)
        if i < 0:
            return out
        pd = json.JSONDecoder().raw_decode(text[i + len(key):])[0]
        detail = ((pd.get("tabData") or {}).get("detail") or {})
        if not isinstance(detail, dict):
            return out
        def _name_str(v):
            if isinstance(v, list):
                names = []
                for x in v:
                    if isinstance(x, str) and x.strip():
                        names.append(x.strip())
                    elif isinstance(x, dict) and x.get("name"):
                        names.append(str(x["name"]).strip())
                return "、".join(dict.fromkeys(names))
            if isinstance(v, dict):
                names = []
                for vv in v.values():
                    names.extend(filter(None, _name_str(vv).split("、")))
                return "、".join(dict.fromkeys(names))
            return str(v).strip() if isinstance(v, str) else ""
        pl = _name_str(detail.get("plaintifflist") or detail.get("plaintiff") or
                       (detail.get("relatedCompanies") or {}).get("原告"))
        df = _name_str(detail.get("defendantlist") or detail.get("defendant") or
                       (detail.get("relatedCompanies") or {}).get("被告"))
        for k in ("caseNo", "caseReason", "hearingDate", "court", "content", "pureRole", "tribunal"):
            v = _clean_val(detail.get(k))
            if v:
                out[k] = v
        out["plaintiff"] = pl
        out["defendant"] = df
    except Exception:  # noqa: BLE001
        return out
    return out


def inflate_opennotice_items(sess, pid: str, items: list[dict], nap=None) -> list[dict]:
    """18 开庭公告：列表项只有案号/法院/开庭日，逐条打开详情页补原被告、案由和公告正文。"""
    out: list[dict] = []
    fetched = 0
    for it in items:
        it = dict(it)
        need = not (_clean_val(it.get("plaintiff")) and _clean_val(it.get("defendant")))
        if need:
            if fetched and nap is not None:
                nap()
            fetched += 1
            du = _clean_val(it.get("detailUrl"))
            if not du and it.get("dataId"):
                du = f"/detail/openNoticeDetail?pid={pid}&dataId={it['dataId']}"
            d = fetch_opennotice_detail(sess, pid, du)
            for k in ("caseNo", "caseReason", "hearingDate", "court", "content", "pureRole", "tribunal"):
                if d.get(k) and not _clean_val(it.get(k)):
                    it[k] = d[k]
            if d.get("plaintiff"):
                it["plaintiff"] = d["plaintiff"]
            if d.get("defendant"):
                it["defendant"] = d["defendant"]
            if d.get("content"):
                it["content"] = d["content"]
        out.append(it)
    return out


def _fetch_page_data(sess, pid: str, detail_url: str) -> dict:
    """打开爱企查详情页并解析 window.pageData（统一兼容顶层与 result 下两种结构）。"""
    if not detail_url:
        return {}
    url = detail_url if detail_url.startswith("http") else f"{SITE}{detail_url}"
    try:
        r = sess.get(url, headers={"Referer": f"{SITE}/company_detail_{pid}"}, timeout=25)
        text = r.text or ""
        key = "window.pageData = "
        i = text.find(key)
        if i < 0:
            return {}
        pd = json.JSONDecoder().raw_decode(text[i + len(key):])[0]
        return pd if isinstance(pd, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _names_of(v) -> str:
    """把 relatedCompanies 的 nameArr 或字符串/字符串数组统一成顿号串。"""
    if isinstance(v, list):
        names = []
        for x in v:
            if isinstance(x, str) and x.strip():
                names.append(x.strip())
            elif isinstance(x, dict) and x.get("name"):
                names.append(str(x["name"]).strip())
        return "、".join(dict.fromkeys(names))
    if isinstance(v, dict):
        if "nameArr" in v:
            return _names_of(v.get("nameArr"))
        if "name" in v and isinstance(v.get("name"), str):
            return v["name"].strip()
        names = []
        for vv in v.values():
            got = _names_of(vv)
            if got:
                names.extend(got.split("、"))
        return "、".join(dict.fromkeys(n for n in names if n))
    return str(v).strip() if isinstance(v, str) else ""


def _party_from_related(item: dict, role: str) -> str:
    rc = item.get("relatedCompanies")
    if not isinstance(rc, dict):
        return ""
    cn = {"plaintiff": "原告", "defendant": "被告"}.get(role, role)
    node = rc.get(role) or rc.get(cn)
    if isinstance(node, dict):
        return _names_of(node.get("nameArr") or node.get("names") or "")
    return _names_of(node)


def _detail_tabdata(sess, pid: str, detail_url: str) -> dict:
    pd = _fetch_page_data(sess, pid, detail_url)
    td = pd.get("tabData")
    if not isinstance(td, dict):
        td = ((pd.get("result") or {}).get("tabData") if isinstance(pd.get("result"), dict) else None)
    return td if isinstance(td, dict) else {}


def fetch_filing_detail(sess, pid: str, detail_url: str) -> dict:
    """17 立案信息详情页：案号/法院/立案日期/原告/被告/承办法官。"""
    out = {"caseNumber": "", "court": "", "filingdate": "", "plaintiff": "", "defendant": "",
           "undertakerJudge": "", "deputyJudge": ""}
    td = _detail_tabdata(sess, pid, detail_url)
    if not td:
        return out
    for k in ("caseNumber", "court", "filingdate", "undertakerJudge", "deputyJudge"):
        v = _clean_val(td.get(k))
        if v:
            out[k] = v
    out["plaintiff"] = _names_of((td.get("relatedCompanies") or {}).get("plaintiff"))
    out["defendant"] = _names_of((td.get("relatedCompanies") or {}).get("defendant"))
    return out


def inflate_filing_items(sess, pid: str, items: list[dict], nap=None) -> list[dict]:
    """17 立案信息：列表 relatedCompanies 可能有当事人，仍打开详情页核对并补全。"""
    out: list[dict] = []
    for i, it in enumerate(items):
        if i and nap is not None:
            nap()
        it = dict(it)
        pl = _party_from_related(it, "plaintiff")
        df = _party_from_related(it, "defendant")
        td = _detail_tabdata(sess, pid, _clean_val(it.get("detailUrl")))
        pl = _names_of((td.get("relatedCompanies") or {}).get("plaintiff")) or pl
        df = _names_of((td.get("relatedCompanies") or {}).get("defendant")) or df
        if pl:
            it["plaintiff"] = pl
        if df:
            it["defendant"] = df
        for k in ("caseNumber", "court", "filingdate", "undertakerJudge", "deputyJudge"):
            v = _clean_val(td.get(k))
            if v and not _clean_val(it.get(k)):
                it[k] = v
        out.append(it)
    return out


def fetch_equitypledge_detail(sess, pid: str, detail_url: str) -> dict:
    """28 股权出质详情页：出质人/质权人/出质数额/标的企业/状态/登记编号。"""
    out = {"equalityPledgor": "", "equalityPawnee": "", "pledgorAmount": "", "objectCompany": "",
           "issueDate": "", "equalityPledgeStatusCode": "", "licenseNumber": "", "remark": ""}
    td = _detail_tabdata(sess, pid, detail_url)
    if not td:
        return out
    for k in out:
        v = _clean_val(td.get(k))
        if v:
            out[k] = v
    return out


def inflate_equitypledge_items(sess, pid: str, items: list[dict], nap=None) -> list[dict]:
    """28 股权出质：列表只有出质人/质权人/状态，点详情页补出质数额、标的企业等。"""
    out: list[dict] = []
    for i, it in enumerate(items):
        if i and nap is not None:
            nap()
        it = dict(it)
        d = fetch_equitypledge_detail(sess, pid, _clean_val(it.get("detailUrl")))
        for k, v in d.items():
            if v:
                it[k] = v
        out.append(it)
    return out


def inflate_xunjian_items(sess, pid: str, code: str, items: list[dict], nap=None) -> list[dict]:
    """16 抽查检查：双随机抽检列表项不含检查结果，逐条抓详情页补 inspectionResult。

    抽查检查（randominspection）项自带 inspectionResult，无需补抓。
    调用方应只传「本轮新增」的条目：每条详情页都是一次 HTML 请求，对已入库条目重复抓取
    会放大成 N 条/家/轮。nap 用于详情请求之间的节拍。
    """
    if code != "16":
        return items
    out: list[dict] = []
    fetched = 0
    for it in items:
        it = dict(it)
        if not _clean_val(it.get("inspectionResult")) and it.get("detailUrl"):
            if fetched and nap is not None:
                nap()
            fetched += 1
            res = fetch_doublecheck_result(sess, pid, str(it["detailUrl"]))
            if res["inspectionResult"]:
                it["inspectionResult"] = res["inspectionResult"]
            if res["inspectionAbnormal"]:
                it["inspectionAbnormal"] = res["inspectionAbnormal"]
        out.append(it)
    return out


def _prev_snapshot(conn, name: str) -> dict | None:
    if conn is None:
        return None
    row = conn.execute("SELECT * FROM aqc_snapshot WHERE entity_name=?", (name,)).fetchone()
    return dict(row) if row else None


def _save_snapshot(conn, name: str, info: dict, open_status: str, at: str) -> None:
    if conn is None:
        return
    conn.execute(
        """INSERT INTO aqc_snapshot(entity_name, self_risk, union_risk, open_status, pid, reg_no, updated_at)
           VALUES(?,?,?,?,?,?,?)
           ON CONFLICT(entity_name) DO UPDATE SET
             self_risk=excluded.self_risk, union_risk=excluded.union_risk,
             open_status=excluded.open_status, pid=excluded.pid,
             reg_no=excluded.reg_no, updated_at=excluded.updated_at""",
        (name, info.get("self_risk"), info.get("union_risk"), open_status or "",
         info.get("pid") or "", info.get("reg_no") or "", at),
    )
    conn.execute("UPDATE entities SET open_status=? WHERE name=?", (open_status or "", name))


def _norm_text(v: Any) -> str:
    return _clean_val(v)


class _BufferedConn:
    """写操作缓冲器：整轮采集成功走到末尾才一次性 flush 到 SQLite。

    PaceState.record() 会在每家企业结束后 commit 当前连接；若中途直接写库，
    「aqc_factor_items 已标 known 而对应事件还没产出」的半成品会被提前提交，
    后续任一未捕获异常会让这批新增永久漏报（下次重跑时 key 已 known 不再产事件）。
    因此所有写操作先收集在内存，collect 正常走完再统一执行并 commit。
    """

    def __init__(self) -> None:
        self.ops: list[tuple[str, tuple]] = []

    def execute(self, sql: str, params: tuple | list = ()) -> None:
        self.ops.append((sql, tuple(params) if not isinstance(params, tuple) else params))

    def flush(self, conn) -> None:
        for sql, params in self.ops:
            conn.execute(sql, params)
        self.ops.clear()


def stable_source_id(prefix: str, name: str, payload: str, day: str) -> str:
    """确定性 source_id：同企业+同变更+同一天重跑得到相同 norm_key（幂等），跨天可再次上报。

    原实现把精确时间戳与序号拼进哈希，导致同一变更两次运行得到不同 norm_key、重复入 events。
    """
    h = hashlib.sha1(f"{name}|{payload}|{day}".encode("utf-8")).hexdigest()[:14]
    return f"{prefix}_{h}"


def build_biz_profile(basic: dict, suspect_holder: str = "") -> dict:
    bd = basic.get("basicData") or {}
    paidin = _norm_text(bd.get("paidinCapital")) or _norm_text(bd.get("realCapital"))
    directors = sorted({
        f"{str(x.get('name')).strip()}({x.get('positionTitle') or x.get('title') or ''})"
        for x in (basic.get("directorsData") or {}).get("list") or []
        if x.get("name")
    })
    shareholders = sorted({
        str(x.get("name")).strip()
        for x in (basic.get("shareholdersData") or {}).get("list") or []
        if x.get("name")
    })
    return {
        "credit_code": (_norm_text(bd.get("unifiedCode")) or _norm_text(bd.get("regNo"))),
        "ent_name": _norm_text(bd.get("entName")),
        "open_status": _norm_text(bd.get("openStatus")),
        "reg_addr": _norm_text(bd.get("regAddr")),
        "scope": _norm_text(bd.get("scope")),
        "reg_capital": _norm_text(bd.get("regCapital")),
        "paidin_capital": paidin,
        "legal_person": _norm_text(bd.get("legalPerson")),
        "directors": directors,
        "shareholders": shareholders,
        "suspect_holder": _norm_text(suspect_holder),
    }


def _load_biz_snapshot(conn, name: str) -> dict | None:
    if conn is None:
        return None
    row = conn.execute("SELECT * FROM aqc_biz_snapshot WHERE entity_name=?", (name,)).fetchone()
    if not row:
        return None
    d = dict(row)
    for k in ("directors", "shareholders"):
        try:
            d[k] = json.loads(d.get(k) or "[]")
        except Exception:  # noqa: BLE001
            d[k] = []
    return d


def _save_biz_snapshot(conn, name: str, pid: str, prof: dict, at: str) -> None:
    if conn is None:
        return
    conn.execute(
        """INSERT INTO aqc_biz_snapshot(
             entity_name, credit_code, pid, ent_name, reg_addr, scope, reg_capital,
             paidin_capital, legal_person, directors, shareholders, suspect_holder, updated_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(entity_name) DO UPDATE SET
             credit_code=excluded.credit_code, pid=excluded.pid, ent_name=excluded.ent_name,
             reg_addr=excluded.reg_addr, scope=excluded.scope, reg_capital=excluded.reg_capital,
             paidin_capital=excluded.paidin_capital, legal_person=excluded.legal_person,
             directors=excluded.directors, shareholders=excluded.shareholders,
             suspect_holder=excluded.suspect_holder, updated_at=excluded.updated_at""",
        (name, prof["credit_code"], pid, prof["ent_name"], prof["reg_addr"], prof["scope"],
         prof["reg_capital"], prof["paidin_capital"], prof["legal_person"],
         json.dumps(prof["directors"], ensure_ascii=False),
         json.dumps(prof["shareholders"], ensure_ascii=False),
         prof["suspect_holder"], at),
    )


def _short_diff_title(factor_short: str, before: str, after: str, name: str, limit: int = 95) -> str:
    t = f"{factor_short}：{before} → {after}｜{name}"
    if len(t) <= limit:
        return t
    return f"{factor_short}｜{name}"


def _item_key(code: str, item: dict) -> str:
    # stockFreezeKey：24 股权冻结的稳定主键（实测字段）。缺它时退化为整条 JSON 哈希，
    # 冻结状态由「冻结」变「解冻」会导致哈希漂移，被误判成一条新增记录。
    for k in ("dataId", "filingInfoId", "id", "itemId", "stockId", "stockFreezeKey"):
        if item.get(k):
            return str(item[k])
    return hashlib.sha1(json.dumps(item, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _clean_val(v: Any) -> str:
    """清洗字符串值；爱企查无数据常以 '-' / '--' 占位，统一归空防脏案号/标题。"""
    s = "" if v is None else str(v).strip()
    return "" if s in ("-", "--") else s


def _opennotice_summary(item: dict) -> str:
    """18 开庭公告摘要：案号、法院、原告、被告、案由（缺失项不编造）。"""
    case_no = _clean_val(item.get("caseNo") or item.get("caseNumber"))
    court = _clean_val(item.get("court") or item.get("courtName"))
    plaintiff = _clean_val(item.get("plaintiff"))
    if not plaintiff and isinstance(item.get("plaintifflist"), list):
        plaintiff = "、".join(str(x).strip() for x in item["plaintifflist"] if str(x).strip())
    defendant = _clean_val(item.get("defendant"))
    if not defendant and isinstance(item.get("defendantlist"), list):
        defendant = "、".join(str(x).strip() for x in item["defendantlist"] if str(x).strip())
    reason = _clean_val(item.get("caseReason") or item.get("cause"))
    if not reason and _clean_val(item.get("content")):
        reason = _clean_val(item.get("content"))[:80]
    hearing = _clean_val(item.get("hearingDate") or item.get("date"))
    parts = []
    if case_no:
        parts.append(f"案号：{case_no}")
    if court:
        parts.append(f"法院：{court}")
    if plaintiff:
        parts.append(f"原告：{plaintiff}")
    if defendant:
        parts.append(f"被告：{defendant}")
    if reason:
        parts.append(f"案由：{reason}")
    if hearing:
        parts.append(f"开庭：{hearing}")
    return "｜".join(parts)[:300]


def _item_summary(code: str, item: dict) -> str:
    if code == "28":
        pledgor = _clean_val(item.get("equalityPledgor"))
        pawnee = _clean_val(item.get("equalityPawnee"))
        st = _clean_val(item.get("equalityPledgeStatusCode"))
        amt = _clean_val(item.get("pledgorAmount"))
        obj = _clean_val(item.get("objectCompany"))
        parts = []
        if pledgor:
            parts.append(f"出质人：{pledgor}")
        if pawnee:
            parts.append(f"质权人：{pawnee}")
        if obj:
            parts.append(f"标的企业：{obj}")
        if amt:
            parts.append(f"出质数额：{amt}")
        if st:
            parts.append(f"状态：{st}")
        return "｜".join(parts)[:300]
    if code == "24":
        # 2026-12-30 实测 /details/stockFreezeAjax 真实字段（pid=48917359411380，total=10）：
        # beExecutedPerson / equalityAmount / status / notificationNumber / typeAndStatus。
        # 旧实现取的 executor / equityAmount / freezeStartDate 三个键接口均不返回，
        # 导致 24 号因子 summary 100% 为空（aqc_factor_items 存量 21 条全空）。
        parts = [
            _clean_val(item.get("beExecutedPerson")),
            _clean_val(item.get("equalityAmount")),
            _clean_val(item.get("status") or item.get("typeAndStatus")),
            _clean_val(item.get("notificationNumber")),
        ]
        return " ".join(p for p in parts if p)[:120]
    if code == "17":
        case_no = _clean_val(item.get("caseNumber") or item.get("caseNo"))
        court = _clean_val(item.get("court") or item.get("courtName"))
        pl = _clean_val(item.get("plaintiff")) or _party_from_related(item, "plaintiff")
        df = _clean_val(item.get("defendant")) or _party_from_related(item, "defendant")
        dt = _clean_val(item.get("date") or item.get("filingdate"))
        parts = []
        if case_no:
            parts.append(f"案号：{case_no}")
        if court:
            parts.append(f"法院：{court}")
        if pl:
            parts.append(f"原告：{pl}")
        if df:
            parts.append(f"被告：{df}")
        if dt:
            parts.append(f"立案：{dt}")
        return "｜".join(parts)[:300]
    if code == "18":
        return _opennotice_summary(item)
    if code == "12":
        parts = [
            _clean_val(item.get("enterReason")), _clean_val(item.get("authority")),
            _clean_val(item.get("enterDate")),
            (f"移出:{_clean_val(item.get('leaveDate'))}" if _clean_val(item.get("leaveDate")) else ""),
        ]
        return " ".join(p for p in parts if p)[:120]
    if code == "14":
        parts = [
            _clean_val(item.get("taxType")), _clean_val(item.get("overdueAmount")),
            _clean_val(item.get("taxBureau")), _clean_val(item.get("date")),
        ]
        return " ".join(p for p in parts if p)[:120]
    if code == "16":
        parts = [
            _clean_val(item.get("inspectionDate") or item.get("insDate")),
            _clean_val(item.get("inspectionAuthority") or item.get("insauth")),
            _clean_val(item.get("inspectionResult")),
        ]
        return " ".join(p for p in parts if p)[:120]
    return " ".join(str(v) for v in list(item.values())[:6] if isinstance(v, (str, int)) and len(str(v)) < 60)[:120]


def _detail_event_fields(code: str, item: dict | None, day: str) -> tuple[str, str, str, str]:
    """从列表项提取 (occur_date, case_no, court, title_detail)，供 list_add 事件透传结构化字段。"""
    item = item or {}
    if code == "17":
        case_no = _clean_val(item.get("caseNumber"))
        court = _clean_val(item.get("court"))
        occur = _clean_val(item.get("date"))[:10] or day
        detail_txt = " ".join(x for x in (case_no, court) if x) or "新增立案"
        return occur, case_no, court, detail_txt
    if code == "18":
        case_no = _clean_val(item.get("caseNo"))
        court = _clean_val(item.get("court"))
        hd = _clean_val(item.get("hearingDate"))
        occur = hd[:10] or day
        detail_txt = _opennotice_summary(item) or "新增开庭"
        return occur, case_no, court, detail_txt
    if code == "12":
        auth = _clean_val(item.get("authority"))
        reason = _clean_val(item.get("enterReason"))
        occur = _clean_val(item.get("enterDate"))[:10] or day
        detail_txt = " ".join(x for x in (reason, auth) if x) or "新增严重违法失信"
        return occur, "", auth, detail_txt
    if code == "14":
        auth = _clean_val(item.get("taxBureau"))
        txt = " ".join(x for x in (
            _clean_val(item.get("taxType")), _clean_val(item.get("overdueAmount")), auth) if x)
        occur = _clean_val(item.get("date"))[:10] or day
        return occur, "", auth, txt or "新增欠税公告"
    if code == "16":
        auth = _clean_val(item.get("inspectionAuthority") or item.get("insauth"))
        date = _clean_val(item.get("inspectionDate") or item.get("insDate"))
        res = _clean_val(item.get("inspectionResult"))
        occur = date[:10] or day
        detail_txt = " ".join(x for x in (date, auth, res) if x) or "新增抽查检查"
        return occur, "", auth, detail_txt
    return day, "", "", ""


def collect(cfg: dict, entities: list[dict], pace: PaceState,
            conn=None, today: str = "") -> CollectResult:
    items: list[RawItem] = []
    errs: list[str] = []
    warns: list[str] = []
    ok_n = 0

    if conn is not None:
        conn.executescript(SNAPSHOT_SCHEMA)
        conn.commit()
    # 本轮所有写库操作先入内存缓冲，走完整轮才统一 flush + commit（见 _BufferedConn 说明）。
    buf = _BufferedConn()
    wconn = buf if conn is not None else None

    sub_interval = _sub_interval(cfg)
    cdp_url = (cfg.get("sources") or {}).get("cdp_url") or os.environ.get("RISK_CDP_URL") or "http://127.0.0.1:9222"
    try:
        sess = make_session(cfg, cdp_url=cdp_url)
    except Exception as e:  # noqa: BLE001
        return CollectResult("aiqicha", [], "failed", f"session 初始化失败: {e}")
    if sess is None:
        return CollectResult(
            "aiqicha", [], "failed",
            "爱企查无有效登录态（CDP 9222 / chrome-profiles/aiqicha / 静态 Cookie 均未提供含 BDUSS 的已登录 Cookie）："
            "请在 chrome-profiles/aiqicha 或 CDP Chrome 登录一次，"
            "或在 config/secrets.json 的 aiqicha_cookie / 环境变量 AIQICHA_COOKIE 配置 Cookie",
        )
    searcher: BrowserSearcher | None = None

    day_ts = _ts(today)
    day = day_ts[:10]

    def _nap():
        if sub_interval:
            time.sleep(sub_interval)

    for ent in entities:
        if (ent.get("status") or "active") != "active":
            continue
        if pace.should_stop("aiqicha"):
            errs.append("连续无效页达阈值，本轮停手")
            break
        if pace.quota_left("aiqicha") <= 0:
            errs.append("日配额已用尽，欠账顺延次日")
            break
        name = ent.get("name", "")
        if not name:
            continue
        expected_cc = (ent.get("credit_code") or "").strip()

        try:
            pace.wait("aiqicha")
            info = search_company(sess, name, expected_cc=expected_cc)
            if info is None or not info.get("pid"):
                # requests SSR 搜索偶发返回空 resultList：用已登录 CDP 浏览器打开搜索页兜底
                if searcher is None:
                    try:
                        searcher = BrowserSearcher(cdp_url)
                    except Exception as e:  # noqa: BLE001
                        searcher = None
                        errs.append(f"{name}: 浏览器搜索不可用 {str(e)[:60]}")
                if searcher is not None:
                    _nap()
                    info = searcher.search(name, expected_cc=expected_cc) or info
            if (info is None or not info.get("pid")) and expected_cc and expected_cc != name:
                _nap()
                info = search_company(sess, expected_cc)
                if (info is None or not info.get("pid")) and searcher is not None:
                    _nap()
                    info = searcher.search(expected_cc) or info
        except Exception as e:  # noqa: BLE001
            pace.record("aiqicha", valid=False)
            errs.append(f"{name}: {e}")
            continue

        if info is None:
            pace.record("aiqicha", valid=False)
            errs.append(f"{name}: 页面结构不可解析")
            continue
        if not info.get("pid") or info.get("self_risk") is None:
            pace.record("aiqicha", valid=False)
            if info.get("logged_in") is False:
                errs.append(f"{name}: 未精确匹配到主体（isLogin=false，疑 Cookie 登录态失效，"
                            "请重新扫码或开启 CDP 已登录 Chrome）")
            else:
                errs.append(f"{name}: 未精确匹配到主体")
            continue

        pid = info["pid"]
        ent_sub_errs: list[str] = []
        try:
            _nap()
            basic = fetch_basic_all(sess, pid)
            prof = build_biz_profile(basic, "")
            if expected_cc and prof["credit_code"] and prof["credit_code"] != expected_cc:
                raise RuntimeError(f"工商返回信用代码不一致({prof['credit_code']}≠{expected_cc})，疑似异常数据")
            prof["ent_name"] = prof["ent_name"] or name
        except Exception as e:  # noqa: BLE001
            pace.record("aiqicha", valid=False)
            errs.append(f"{name}: 工商数据校验失败 {str(e)[:80]}")
            continue

        _nap()
        prof["suspect_holder"] = fetch_suspect_holder(sess, pid)
        sh_complete = True
        d_complete = True
        try:
            sh_data = basic.get("shareholdersData") or {}
            sh_complete = len(prof["shareholders"]) >= int(sh_data.get("total") or 0)
            if not sh_complete:
                full_sh = fetch_module_pages(sess, pid, "/detail/sharesAjax")
                if full_sh:
                    prof["shareholders"] = sorted({str(x["name"]).strip() for x in full_sh if x.get("name")})
                sh_complete = len(prof["shareholders"]) >= int(sh_data.get("total") or 0)
            _nap()
            d_data = basic.get("directorsData") or {}
            d_complete = len(prof["directors"]) >= int(d_data.get("total") or 0)
            if not d_complete:
                full_d = fetch_module_pages(sess, pid, "/detail/directorsAjax")
                if full_d:
                    prof["directors"] = sorted({
                        f"{str(x.get('name')).strip()}({x.get('positionTitle') or x.get('title') or ''})"
                        for x in full_d if x.get("name")
                    })
                d_complete = len(prof["directors"]) >= int(d_data.get("total") or 0)
        except Exception:  # noqa: BLE001
            pass

        pace.record("aiqicha", valid=True)
        ok_n += 1

        # ---- 10 经营状态变更 ----
        prev = _prev_snapshot(conn, name)
        cur_status = info.get("open_status") or prof.get("open_status") or ""
        _save_snapshot(wconn, name, info, cur_status, day_ts)
        if prev is not None:
            p_status = prev.get("open_status") or ""
            if p_status and cur_status and p_status != cur_status:
                items.append(RawItem(
                    source="aiqicha", source_id=stable_source_id("aqc_status", name, f"{p_status}>{cur_status}", day),
                    title=f"经营状态变更：{p_status} → {cur_status}｜{name}",
                    occur_date=day, url=f"{SITE}/company_detail_{pid}",
                    raw_text=f"{name} 经营状态由 {p_status} 变更为 {cur_status}",
                    extra={"announcement_type": "经营状态变更", "change_type": "status_change",
                           "before": p_status, "after": cur_status},
                ))

        # ---- 01–09 工商快照 diff（首扫建基线不产事件）----
        biz_prev = _load_biz_snapshot(conn, name)
        if biz_prev is not None:
            for code, field, mode in BIZ_DIFF_SPECS:
                before_v = biz_prev.get(field)
                after_v = prof.get(field)
                if mode == "set":
                    if field == "directors" and not d_complete:
                        continue
                    if field == "shareholders" and not sh_complete:
                        continue
                    before_s, after_s = set(before_v or []), set(after_v or [])
                    if before_s == after_s:
                        continue
                    added = sorted(after_s - before_s)
                    removed = sorted(before_s - after_s)
                    parts = []
                    if added:
                        parts.append("新增 " + "、".join(added[:5]))
                    if removed:
                        parts.append("退出 " + "、".join(removed[:5]))
                    title = f"{_short_label(code)}变动：" + "；".join(parts) + f"｜{name}"
                    b_str = "、".join(sorted(before_s))[:500]
                    a_str = "、".join(sorted(after_s))[:500]
                else:
                    if not before_v or not after_v or before_v == after_v:
                        continue
                    b_str, a_str = str(before_v), str(after_v)
                    title = _short_diff_title(_short_label(code), b_str, a_str, name)

                items.append(RawItem(
                    source="aiqicha", source_id=stable_source_id(f"aqc_f{code}", name, f"{b_str}>{a_str}", day),
                    title=title, occur_date=day, url=f"{SITE}/company_detail_{pid}",
                    raw_text=f"{name} {_short_label(code)}变更，变更前：{b_str}，变更后：{a_str}",
                    extra={"announcement_type": _short_label(code), "change_type": "biz_change",
                           "factor_code": code, "before": b_str, "after": a_str,
                           "suspect_note": "疑似实控人为爱企查脱敏值，需人工核实完整身份" if code == "09" else ""},
                ))

        _save_biz_snapshot(wconn, name, pid, prof, day_ts)

        # ---- 11/24/28/17/18/12/14/16 明细接口 + 存量计数 ----
        for code, label, paths in STOCK_LIST_SPECS:
            try:
                _nap()
                page_items = []
                total = 0
                for path in paths:
                    lst_d = _fetch_compdata(sess, path, pid, params={"page": 1}, need_sign=False)
                    data_d = lst_d["data"] if isinstance(lst_d["data"], dict) else {}
                    t = int(data_d.get("total") or 0)
                    total += t
                    its = [x for x in (data_d.get("list") or []) if isinstance(x, dict)]
                    if len(its) < min(t, 50):
                        # 第 1 页已取，从第 2 页续拉（start_page=2），避免第 1 页重复请求
                        more_items = fetch_module_pages(
                            sess, pid, path, need_sign=False, max_pages=5,
                            start_page=2, already=len(its), nap=_nap,
                        )
                        if more_items:
                            its = its + more_items
                    page_items.extend(its)
            except Exception as e:  # noqa: BLE001
                ent_sub_errs.append(f"L{code}接口异常:{str(e)[:40]}")
                continue

            base_row = conn.execute(
                "SELECT stock_total FROM aqc_factor_base WHERE entity_name=? AND factor_code=?",
                (name, code),
            ).fetchone() if conn is not None else None
            prev_stock = int(base_row[0]) if base_row is not None else None
            if prev_stock and prev_stock > 0 and total == 0 and not page_items:
                # 接口偶发 total=0 且空列表（风控/临时错误）：若按「列表完整」处理，会把该因子存量
                # 全部置 is_active=0 并覆写 stock_total=0；下一轮接口恢复后所有既有明细会被当成
                # 新增、一次性误报 N 条 list_add。故判为无效响应：跳过更新、保留旧存量、记提示。
                warns.append(f"{name}: L{code} 返回 total=0 且空列表（此前存量 {prev_stock}），"
                             f"判为无效响应跳过本轮更新")
                continue
            complete_list = len(page_items) >= total

            cur_keys: dict[str, str] = {}
            item_by_key: dict[str, dict] = {}
            for it in page_items:
                k0 = _item_key(code, it)
                cur_keys[k0] = _item_summary(code, it)
                item_by_key[k0] = it

            deferred_keys: set[str] = set()
            healed_keys: set[str] = set()
            known_keys: set[str] = set()
            known_summary: dict[str, str] = {}
            if conn is not None and prev_stock is not None:
                known_rows = conn.execute(
                    "SELECT item_key, summary FROM aqc_factor_items "
                    "WHERE entity_name=? AND factor_code=? AND is_active=1",
                    (name, code),
                ).fetchall()
                known_keys = {r[0] for r in known_rows}
                known_summary = {r[0]: (r[1] or "") for r in known_rows}
                if complete_list:
                    new_keys = [k for k in cur_keys if k not in known_keys]
                    to_emit = new_keys[:_MAX_NEW_EVENTS_PER_CODE]
                    deferred_keys = set(new_keys[_MAX_NEW_EVENTS_PER_CODE:])
                    if deferred_keys:
                        warns.append(f"{name}: L{code} 新增 {len(new_keys)} 条超单轮上限 "
                                     f"{_MAX_NEW_EVENTS_PER_CODE}，剩余 {len(deferred_keys)} 条顺延下轮")
                    if code in ("17", "18", "28") and to_emit:
                        picked = [k for k in to_emit if k in item_by_key]
                        raw_items = [item_by_key[k] for k in picked]
                        _nap()
                        if code == "17":
                            enriched = inflate_filing_items(sess, pid, raw_items, nap=_nap)
                        elif code == "18":
                            enriched = inflate_opennotice_items(sess, pid, raw_items, nap=_nap)
                        else:
                            enriched = inflate_equitypledge_items(sess, pid, raw_items, nap=_nap)
                        for k, it in zip(picked, enriched):
                            item_by_key[k] = it
                            cur_keys[k] = _item_summary(code, it)
                    # 16 双随机详情只在新增时抓：已入库条目复用库内 summary，不再每轮全量重抓详情页。
                    # 另做一次历史自愈：库内 summary 与「未 inflate 的短摘要」完全一致时说明当时详情
                    # 抓取失败/未抓（如历史留空的检查结果），按上限补抓一次，拿到结果回写后不再重抓。
                    if code == "16":
                        heal_keys = [
                            k for k in cur_keys
                            if k in known_keys
                            and not _clean_val(item_by_key[k].get("inspectionResult"))
                            and item_by_key[k].get("detailUrl")
                            and known_summary.get(k, "") == cur_keys[k]
                        ][:_MAX_XUNJIAN_HEAL_PER_ROUND]
                        fetch_keys = to_emit + heal_keys
                        if fetch_keys:
                            _nap()
                            inflated = inflate_xunjian_items(
                                sess, pid, code, [item_by_key[k] for k in fetch_keys], nap=_nap,
                            )
                            for k, it in zip(fetch_keys, inflated):
                                item_by_key[k] = it
                                new_s = _item_summary(code, it)
                                if new_s != cur_keys[k]:
                                    cur_keys[k] = new_s
                                    if k in known_keys:
                                        healed_keys.add(k)
                    for k in to_emit:
                        s = cur_keys[k]
                        occur_d, cno, court_s, detail_txt = _detail_event_fields(code, item_by_key.get(k), day)
                        if code in ("17", "18", "12", "14", "16"):
                            title_s = f"{label}：{detail_txt}｜{name}"
                        else:
                            title_s = f"{label}新增：{s}｜{name}"
                        items.append(RawItem(
                            source="aiqicha", source_id=stable_source_id(f"aqc_add{code}", name, k, day),
                            title=title_s,
                            occur_date=occur_d, url=f"{SITE}/company_detail_{pid}",
                            case_no=cno, court=court_s,
                            raw_text=f"{name} 新增{label}记录：{s}",
                            extra={"announcement_type": label, "change_type": "list_add",
                                   "factor_code": code, "before": str(prev_stock), "after": str(total),
                                   "plaintiff": _clean_val(item_by_key.get(k, {}).get("plaintiff") or item_by_key.get(k, {}).get("applicant") or ""),
                                   "defendant": _clean_val(item_by_key.get(k, {}).get("defendant") or item_by_key.get(k, {}).get("respondent") or item_by_key.get(k, {}).get("beExecutedPerson") or item_by_key.get(k, {}).get("executedPerson") or ""),
                                   "execution_target": _clean_val(item_by_key.get(k, {}).get("executionTarget") or item_by_key.get(k, {}).get("amount") or ""),
                                   "related_persons": _clean_val(item_by_key.get(k, {}).get("legalPerson") or item_by_key.get(k, {}).get("personName") or ""),
                                   "asset": _clean_val(item_by_key.get(k, {}).get("asset") or item_by_key.get(k, {}).get("标的物") or "")},
                        ))
                    for old_k in known_keys - set(cur_keys.keys()):
                        wconn.execute(
                            "UPDATE aqc_factor_items SET is_active=0, updated_at=? WHERE entity_name=? AND factor_code=? AND item_key=?",
                            (day_ts, name, code, old_k),
                        )
                elif total > prev_stock:
                    items.append(RawItem(
                        source="aiqicha", source_id=stable_source_id(f"aqc_cnt{code}", name, f"{prev_stock}>{total}", day),
                        title=f"{label}数量增加：{prev_stock} → {total}｜{name}",
                        occur_date=day, url=f"{SITE}/company_detail_{pid}",
                        raw_text=f"{name} {label}数量由 {prev_stock} 变为 {total}（明细未完全展开，需登录核查）",
                        extra={"announcement_type": label, "change_type": "stock_delta",
                               "factor_code": code, "before": str(prev_stock), "after": str(total)},
                    ))

            if conn is not None:
                for k, s in cur_keys.items():
                    if k in deferred_keys:
                        continue  # 未处理的新增项不写库、不标 known，下轮重跑继续产出
                    if code == "16" and k in known_keys:
                        # 已入库的 16 记录保留原 summary（含已抓到的检查结果），不覆盖成未 inflate 的短摘要；
                        # 仅当历史自愈重抓后摘要发生变化时回写 summary
                        if k in healed_keys:
                            wconn.execute(
                                "UPDATE aqc_factor_items SET summary=?, is_active=1, updated_at=? "
                                "WHERE entity_name=? AND factor_code=? AND item_key=?",
                                (s, day_ts, name, code, k),
                            )
                        else:
                            wconn.execute(
                                "UPDATE aqc_factor_items SET is_active=1, updated_at=? "
                                "WHERE entity_name=? AND factor_code=? AND item_key=?",
                                (day_ts, name, code, k),
                            )
                    else:
                        wconn.execute(
                            """INSERT INTO aqc_factor_items(entity_name, factor_code, item_key, summary, is_active, updated_at)
                               VALUES(?,?,?,?,1,?)
                               ON CONFLICT(entity_name, factor_code, item_key)
                               DO UPDATE SET summary=excluded.summary, is_active=1, updated_at=excluded.updated_at""",
                            (name, code, k, s, day_ts),
                        )
                wconn.execute(
                    """INSERT INTO aqc_factor_base(entity_name, factor_code, stock_total, updated_at)
                       VALUES(?,?,?,?)
                       ON CONFLICT(entity_name, factor_code) DO UPDATE SET
                         stock_total=excluded.stock_total, updated_at=excluded.updated_at""",
                    (name, code, total, day_ts),
                )

        # ---- 13 行政处罚：仅 tabs 计数（明细被 limitForward 配额墙拦截，不产明细/事件） ----
        for code, label, path in COUNT_ONLY_SPECS:
            try:
                _nap()
                cd = _fetch_compdata(sess, path, pid, params={"page": 1}, need_sign=False)
                cdata = cd["data"] if isinstance(cd["data"], dict) else {}
                tabs = [t for t in (cdata.get("tabs") or []) if isinstance(t, dict)]
                if tabs:
                    total = sum(int(t.get("count") or 0) for t in tabs)
                else:
                    total = int(cdata.get("total") or 0)
                if conn is not None:
                    wconn.execute(
                        """INSERT INTO aqc_factor_base(entity_name, factor_code, stock_total, updated_at)
                           VALUES(?,?,?,?)
                           ON CONFLICT(entity_name, factor_code) DO UPDATE SET
                             stock_total=excluded.stock_total, updated_at=excluded.updated_at""",
                        (name, code, total, day_ts),
                    )
            except Exception as e:  # noqa: BLE001
                ent_sub_errs.append(f"L{code}接口异常:{str(e)[:40]}")

        # ---- selfIntelData 风险变更动态：新增 20 被执行 / 22 限高 / 23 终本 / 27 破产(及26申请) ----
        # 首扫只建基线（写 aqc_factor_items + aqc_intel_state），不产历史事件；后续只对新出现的 date+content 产事件。
        # 稳定 source_id（不含运行日/序号），跨日重跑也由 SQLite 主键保证幂等。
        try:
            _nap()
            intel_rows = fetch_risk_intel(sess, pid)
            inited = conn.execute(
                "SELECT 1 FROM aqc_intel_state WHERE entity_name=?", (name,)
            ).fetchone() if conn is not None else None
            known_intel: set[str] = set()
            if conn is not None:
                known_intel = {
                    r[0] for r in conn.execute(
                        "SELECT item_key FROM aqc_factor_items WHERE entity_name=? AND is_active=1 AND item_key LIKE 'intel|%'",
                        (name,),
                    ).fetchall()
                }
            to_store: list[tuple[str, str, str]] = []  # (factor_code, item_key, summary)
            for row in intel_rows:
                cd = str(row.get("changeDate") or day).strip()[:10]
                cc = str(row.get("changeContent") or "").strip()
                if not cc:
                    continue
                ik = f"intel|{cd}|{cc}"
                if ik in known_intel:
                    continue
                known_intel.add(ik)
                mapped = map_intel_factor(cc)
                if not mapped:
                    continue
                fcode, flabel = mapped
                to_store.append((fcode, ik, cc))
                if inited is None:
                    continue  # 首扫只落基线，不产历史事件
                sid = "aqc_intel_" + hashlib.sha1(f"{name}|{ik}".encode("utf-8")).hexdigest()[:20]
                items.append(RawItem(
                    source="aiqicha", source_id=sid,
                    title=f"{flabel}新增动态：{cc}（{cd}）｜{name}",
                    occur_date=cd, url=f"{SITE}/company_detail_{pid}",
                    raw_text=f"{name} 爱企查风险动态：{cd} {cc}（提示类明细，案号/金额需进企业详情页核对）",
                    extra={"announcement_type": flabel, "change_type": "risk_intel",
                           "factor_code": fcode, "sub_type": flabel,
                           "caliber_note": "爱企查风险动态提示(selfIntelData)，仅含变更类型与日期，无官方案号/金额"},
                ))
            if conn is not None:
                for fcode, ik, summary in to_store:
                    wconn.execute(
                        """INSERT OR IGNORE INTO aqc_factor_items(entity_name, factor_code, item_key, summary, is_active, updated_at)
                           VALUES(?,?,?,?,1,?)""",
                        (name, fcode, ik, summary, day_ts),
                    )
                wconn.execute(
                    "INSERT OR IGNORE INTO aqc_intel_state(entity_name, initialized_at) VALUES(?,?)",
                    (name, day_ts),
                )
        except Exception as e:  # noqa: BLE001
            ent_sub_errs.append(f"selfIntelData异常:{str(e)[:40]}")

        # ---- 32 对外投资存量计数 ----
        inv_d = basic.get("investRecordData")
        if isinstance(inv_d, dict) and inv_d.get("total") is not None and conn is not None:
            wconn.execute(
                """INSERT INTO aqc_factor_base(entity_name, factor_code, stock_total, updated_at)
                   VALUES(?,?,?,?)
                   ON CONFLICT(entity_name, factor_code) DO UPDATE SET
                     stock_total=excluded.stock_total, updated_at=excluded.updated_at""",
                (name, "32", int(inv_d.get("total") or 0), day_ts),
            )

        if ent_sub_errs:
            errs.append(f"{name}: " + "; ".join(ent_sub_errs))

    if conn is not None:
        # 走完整轮才落盘：flush 缓冲写操作 + 统一 commit（避免中途 pace.record commit 留下半成品状态）
        buf.flush(conn)
        conn.commit()
    if searcher is not None:
        searcher.close()
    status = "ok" if not errs else ("partial" if ok_n else "failed")
    detail = "; ".join(errs + warns)
    if len(detail) > _MAX_ERROR_LEN:
        detail = detail[:_MAX_ERROR_LEN] + f"...(截断，共 {len(errs)} 条错误/{len(warns)} 条提示)"
    return CollectResult("aiqicha", items, status, detail)
