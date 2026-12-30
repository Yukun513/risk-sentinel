# -*- coding: utf-8 -*-
"""天眼查明细适配器：补采「企业 × 因子」的第二层明细。

背景与分工
----------
第一层只拿到各因子的计数（如「失信被执行人 3 条」），T1 填数字即可。
但 T3 要的是一条条具体事件（案号、法院、原告、被告、执行标的、金额……），
计数变多时必须回源取明细。有 11 个因子在第一层没有可用的明细接口，
天眼查是其中 6 个的唯一现成通道，故单独成适配器。

为什么不重写解析
----------------
``scripts/collect_tyc_details_all.py`` 里的 ``parse_tables()`` 已经适配了
天眼查 13 类事件页面的表头差异（列序不固定、同名表头歧义），并在生产跑过。
表头解析属于「脏知识」，重写一遍只会引入新的错位风险，因此这里直接复用，
本模块只负责三件事：拿到企业主页 URL → 打开明细页 → 把行转成 RawItem。

URL 从哪来
----------
生产库 ``data/coverage_raw.json`` 里目前**没有** ``tyc.url``（只有 aiqicha 段），
所以不能假设它存在。这里按三级兜底取主页 URL：
  1. coverage_raw.json 里已有的 tyc.url；
  2. 库里 aqc_snapshot 的 pid 拼爱企查无意义，跳过；
  3. 现场搜 tianyancha.com/search?key=企业名，用 find_company_link 抓第一条。
第 3 级是主路径，因为它不依赖任何前置数据是否齐备。

CDP 与降级
----------
浏览器登录态是唯一无法自动化的环节（天眼查有验证码/短信），只能复用
一个已登录的 Chrome。地址取 cfg.sources.cdp_url → 环境变量 RISK_CDP_URL
→ 默认 127.0.0.1:9222，不硬编码到代码里。
CDP 连不上时返回 status='skipped' 并说明原因，绝不让整轮采集崩掉——
凌晨无人值守时，「这一路没采到」远好过「整批全丢」。
"""
from __future__ import annotations

import json
import random
import sys
import time
from pathlib import Path

from ..collector.base import CollectResult, RawItem
from ...common.pace import PaceState

ROOT = Path(__file__).resolve().parents[3]

# 本适配器能解析的因子编号 → 天眼查事件类型。
# 与 scripts/collect_tyc_details_all.py 的 FACTOR_TYPES 保持同源语义，
# 但这里只列「本适配器声称支持」的，避免声称支持却解析不出东西。
SUPPORTED_FACTORS: dict[str, tuple[str, ...]] = {
    "12": ("严重违法失信",),
    "14": ("欠税公告",),
    "21": ("失信被执行人",),
    "22": ("限制高消费",),
    "23": ("终本案件",),
    # 以下因子天眼查有页面但 parse_tables 暂无对应表头分支，
    # 先登记为「通道可用、解析未覆盖」，不参与声明支持。
}
# 明确不支持的（按老大决策填「无明细」，不在此处强行凑数）：
# 13 虽在天眼查有页面但无解析分支，且爱企查明细被配额墙拦，两层都取不到明细；
# 16 曾错配询价评估表（2026-12-30 撤映射），现由爱企查 /c/randominspectionAjax +
# /c/doublecheckupAjax 供给，不再走天眼查。
UNSUPPORTED_FACTORS = ("13", "15", "29", "30", "31")

DEFAULT_CDP = "http://127.0.0.1:9222"
CHANNEL = "tyc"

# 明细页后缀：司法 + 经营风险，覆盖上述 6 类事件
PAGE_SUFFIXES = ("/sifa", "/jingxian")


def _cdp_url(cfg: dict) -> str:
    """CDP 地址：配置优先，其次环境变量，最后默认 9222。"""
    import os

    src = (cfg.get("sources") or {}) if cfg else {}
    return (src.get("cdp_url")
            or os.environ.get("RISK_CDP_URL")
            or DEFAULT_CDP)


def _import_parse_tables():
    """从脚本源文件里抽取纯函数 parse_tables，绕开模块级的飞书初始化副作用。

    为什么不能直接 ``import collect_tyc_details_all``：
    那个脚本在模块顶层执行 ``BASE = require_base_token(_S)``，token 缺失时
    ``raise SystemExit``——这是 BaseException，连 ``except Exception`` 都接不住，
    会直接终止整个采集进程。生产机的 token 配置不由我们掌握，
    而 ``parse_tables`` 本身是纯函数（只依赖 num/date_of/_typ_matches 三个纯函数
    和一个常量表），没有任何理由跟着飞书配置一起死。

    因此这里用 AST 精确抽取这几个定义单独执行，既复用了已验证的表头解析逻辑，
    又让适配器在没有飞书配置的机器上依然可用。
    """
    import ast  # noqa: PLC0415

    path = ROOT / "scripts" / "collect_tyc_details_all.py"
    if not path.exists():
        raise ImportError(f"未找到 {path}")
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    want_funcs = {"num", "date_of", "_typ_matches", "parse_tables"}
    mod = ast.Module(body=[], type_ignores=[])
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in want_funcs:
            mod.body.append(node)
        elif isinstance(node, ast.Assign):
            # 只取 FACTOR_TYPES 这类纯常量表，跳过 BASE/T2/_S 等依赖外部状态的名字
            tgt = node.targets[0]
            if isinstance(tgt, ast.Name) and tgt.id in {"FACTOR_TYPES", "COVERED"}:
                mod.body.append(node)
    if len(mod.body) < len(want_funcs):
        got = {n.name for n in mod.body if isinstance(n, ast.FunctionDef)}
        raise ImportError(f"脚本结构变化，未能抽取完整函数：缺 {want_funcs - got}")

    ns: dict = {"re": __import__("re")}
    exec(compile(mod, str(path), "exec"), ns)  # noqa: S102
    return ns["parse_tables"]


def _import_find_link():
    """复用搜索结果页的企业主页链接解析（同样避开脚本的模块级副作用）。

    ``find_company_link`` 只操作 playwright 的 page 对象，是纯函数，
    单独抽出来即可，不必 import 整个 collect_commercial。
    """
    import ast  # noqa: PLC0415

    path = ROOT / "scripts" / "collect_commercial.py"
    if not path.exists():
        raise ImportError(f"未找到 {path}")
    src = path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next((n for n in tree.body
               if isinstance(n, ast.FunctionDef) and n.name == "find_company_link"), None)
    if fn is None:
        raise ImportError("collect_commercial.py 中未找到 find_company_link")
    mod = ast.Module(body=[fn], type_ignores=[])
    ns: dict = {}
    exec(compile(mod, str(path), "exec"), ns)  # noqa: S102
    return ns["find_company_link"]


def _load_tyc_urls(path: Path | None = None) -> dict[str, str]:
    """从 coverage_raw.json 读已有的天眼查主页 URL；缺失时返回空字典。"""
    p = path or (ROOT / "data" / "coverage_raw.json")
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out: dict[str, str] = {}
    for name, rec in (raw or {}).items():
        url = ((rec or {}).get("tyc") or {}).get("url")
        if url:
            out[name] = url
    return out


def _dump_tables_js() -> str:
    """在页面里抓所有表格的表头与行（与生产脚本保持同一份抽取逻辑）。"""
    return """() => {
      const ts=[...document.querySelectorAll('table')];
      return ts.map(t=>{
        const trs=[...t.querySelectorAll('tr')];
        const head=trs[0]?[...trs[0].cells].map(c=>(c.innerText||'').replace(/\\s+/g,' ').trim()):[];
        const rows=trs.slice(1).map(tr=>({cells:[...tr.cells].map(c=>(c.innerText||'').replace(/\\s+/g,' ').trim()),links:[...tr.querySelectorAll('a')].map(a=>a.href)}));
        return {head, rows};
      });
    }"""


# factor 事件类型 → 因子编号（反向查表，用于给 RawItem 打 factor_code）
_TYP_TO_CODE: dict[str, str] = {}
for _code, _typs in SUPPORTED_FACTORS.items():
    for _t in _typs:
        _TYP_TO_CODE[_t] = _code


def _code_of_type(typ: str) -> str:
    """把 parse_tables 给出的「事件二级」映射回因子编号。"""
    if typ in _TYP_TO_CODE:
        return _TYP_TO_CODE[typ]
    for t, c in _TYP_TO_CODE.items():
        if typ.startswith(t):
            return c
    return ""


def _row_to_item(row: dict, name: str, code: str) -> RawItem | None:
    """parse_tables 的一行 → RawItem。缺原链的行直接丢（表三 CHECK 会拒）。"""
    url = str(row.get("原文链接") or "").strip()
    if not url:
        return None
    typ = str(row.get("事件二级") or "")
    fcode = _code_of_type(typ)
    if not fcode:
        return None
    case_no = str(row.get("案号/文号") or "")
    occur = str(row.get("事件日期") or "")[:10]
    # 标题必须含企业名，下游 normalizer 靠标题做主体匹配
    title = f"{typ}｜{name}" + (f"｜{case_no}" if case_no else "")
    return RawItem(
        source=CHANNEL,
        source_id=case_no or f"{typ}|{occur}|{name}",
        title=title,
        occur_date=occur,
        url=url,
        amount=row.get("涉及金额"),
        case_no=case_no,
        court=str(row.get("法院/机关") or ""),
        raw_text=str(row.get("事件摘要") or ""),
        extra={
            "factor_code": fcode,
            "event_type": typ,
            "summary": str(row.get("事件摘要") or ""),
            "defendant": str(row.get("被告/被申请人") or ""),
            "execution_target": str(row.get("执行标的") or ""),
            "confidence": int(row.get("置信度") or 75),
            "credit_code": code,
        },
    )


def audit_rows(rows: list[dict]) -> dict:
    """体检一批解析结果，找出「解析成功但关键字段为空」的行。

    为什么要这个：parse_tables 里所有分支都按固定列号取值（c[7]、c[5]……），
    天眼查一旦调整页面列序，取到的就会是相邻列的文本——不抛错、不中断，
    只是日期变空、法院变成别的东西。这种「静默失真」比采集失败更危险：
    入库后看起来有明细，实际字段是错的，人工核对时才会发现。
    这里在入库前统计空值比例，超过一半就说明列序已经变了，值得报警。
    """
    total = len(rows)
    if not total:
        return {"total": 0, "missing": {}, "suspect": False}
    missing: dict[str, int] = {}
    for field in ("事件日期", "案号/文号", "法院/机关"):
        n = sum(1 for r in rows if not str(r.get(field) or "").strip())
        if n:
            missing[field] = n
    suspect = any(n * 2 >= total for n in missing.values())
    return {"total": total, "missing": missing, "suspect": suspect}


def _browser_session(cdp: str):
    """连上已登录的 Chrome。失败抛异常，由 collect 转成 skipped。"""
    from playwright.sync_api import sync_playwright  # noqa: PLC0415

    pw = sync_playwright().start()
    try:
        browser = pw.chromium.connect_over_cdp(cdp)
    except Exception:
        pw.stop()
        raise
    ctx = browser.contexts[0] if browser.contexts else browser.new_context()
    return pw, browser, ctx


def _resolve_url(page, name: str, known: dict[str, str], find_link) -> str:
    """三级兜底取企业主页 URL；取不到返回空串。"""
    url = known.get(name) or ""
    if url:
        return url
    from urllib.parse import quote  # noqa: PLC0415

    page.goto(f"https://www.tianyancha.com/search?key={quote(name)}",
              timeout=30000, wait_until="domcontentloaded")
    page.wait_for_timeout(2500)
    return find_link(page, name, "/company/") or ""


def collect(cfg: dict, entities: list[dict], pace: PaceState,
            conn=None, today: str = "") -> CollectResult:
    """按「企业」采集天眼查明细，产出 RawItem。

    与其它适配器一致：只读源、只产 RawItem，不判等级、不写 T3。
    浏览器不可用时返回 skipped，调用方据此把该因子标为「明细待补」。
    """
    items: list[RawItem] = []
    errs: list[str] = []
    cdp = _cdp_url(cfg)
    try:
        tyc = _import_parse_tables()
        find_link = _import_find_link()
    except ImportError as e:
        return CollectResult(source=CHANNEL, items=[], status="failed",
                             error=f"解析脚本不可用：{e}")

    known = _load_tyc_urls()
    try:
        pw, browser, ctx = _browser_session(cdp)
    except Exception as e:  # noqa: BLE001
        return CollectResult(
            source=CHANNEL, items=[], status="skipped",
            error=(f"CDP 不可用（{cdp}）：{str(e)[:160]}。"
                   "该通道需已登录的 Chrome，本轮跳过，明细记「待补」。"),
        )

    page = None
    ok_n = 0
    try:
        page = ctx.new_page()
        for ent in entities:
            if (ent.get("status") or "active") != "active":
                continue
            name = ent.get("name") or ""
            if not name:
                continue
            # 天眼查无 PACED_CHANNELS 注册，节流在此自行控制
            pace.wait(CHANNEL)
            if pace.should_stop(CHANNEL):
                errs.append("连续无效达阈值，本轮停手")
                break
            if pace.quota_left(CHANNEL) <= 0:
                errs.append("日配额用尽，欠账顺延次日")
                break
            try:
                base = _resolve_url(page, name, known, find_link)
                if not base:
                    errs.append(f"{name}: 未找到天眼查主页")
                    pace.record(CHANNEL, valid=False)
                    continue
                tables: list[dict] = []
                for suffix in PAGE_SUFFIXES:
                    page.goto(base + suffix, timeout=30000,
                              wait_until="domcontentloaded")
                    page.wait_for_timeout(4000)
                    tables += page.evaluate(_dump_tables_js())
                    time.sleep(random.uniform(6, 9))
                rows = tyc.parse_tables(
                    tables, name, ent.get("credit_code") or "",
                    ent.get("status_text") or "",
                    only_factors=sorted(SUPPORTED_FACTORS),
                )
                ok_n += 1
                pace.record(CHANNEL, valid=True)
                audit = audit_rows(rows)
                if audit["suspect"]:
                    # 列序可疑：仍把行收进来（有原链总比丢掉强），
                    # 但要留痕，便于排查「为什么日期全是空」。
                    errs.append(
                        f"{name}: 字段疑似错位 {audit['missing']}（{audit['total']} 行）")
                for r in rows:
                    it = _row_to_item(r, name, ent.get("credit_code") or "")
                    if it:
                        items.append(it)
            except Exception as e:  # noqa: BLE001
                errs.append(f"{name}: {str(e)[:120]}")
                pace.record(CHANNEL, valid=False)
                continue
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
    return CollectResult(source=CHANNEL, items=items, status=status,
                        error="；".join(errs[:5]))
