# -*- coding: utf-8 -*-
"""第二层：按表二「公司 + 因子」索引定向抓取明细，写入表三。

定位与边界：
- 只处理表二里 status=pending/fetching 的索引项，绝不全量重跑；
- 重点取金额、法院、原告、被告、涉及资产；案号尽力取但不强求；
- 每条明细必须带原官网链接，缺链接的条目由 factor_store.put_details 直接拒收；
- 只读框架侧模块（routing/factors/normalizer.build_event），不修改任何框架文件。

抓取分工（见 factor_policy.detail_source_of）：
- aiqicha_detail：复用 aiqicha_adapter 的会话与爱企查免费明细接口
  （11/12/14/16/17/18/24/28；16 聚合抽查检查与双随机抽检两个接口）；
- pccz        ：复用 pccz_adapter.collect（26/27），产出已带案号/经办法院/当事人；
- rmfygg      ：复用 rmfygg_adapter.collect（19/20/25），产出已带案号/法院/当事人/涉及资产。

为什么调 collect() 而不是底层 search_*：
1. 底层签名各异（pccz.search_cases 无 code 参数、rmfygg.search_company 返回裸 JSON 行），
   直接调等于在本层重写一遍站点解析与主体核对，容易出现口径漂移；
2. collect() 是既有生产路径，已包含「主体必须命中、非 35 因子类型必须丢弃」的过滤，
   保证表三明细与 events 口径一致；
3. 本层只做「按因子筛选 + 字段抽取 + 落表」，职责单一。
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.common import db as dbm  # noqa: E402
from src.common.pace import PaceState  # noqa: E402
from src.common.runtime import load_config  # noqa: E402
from src.common.timeutil import now_cst  # noqa: E402
from src.subagents.collector import factor_policy as policy  # noqa: E402
from src.subagents.collector import factor_store as store  # noqa: E402
from src.subagents.collector import aiqicha_adapter as aqc  # noqa: E402
from src.subagents.normalizer.events import build_event  # noqa: E402

# aiqicha 明细接口映射（与 aiqicha_adapter.STOCK_LIST_SPECS 一一对应；值为完整接口路径元组，
# 因路径前缀随接口而异：/details/、/c/、/detail/）。13 行政处罚仅计数、无明细，不在此表。
_AQC_PATHS = {
    "11": ("/details/abnormalAjax",),
    "24": ("/details/stockFreezeAjax",),
    "28": ("/details/equityPledgeAjax",),
    "17": ("/details/filinginfoAjax",),
    "18": ("/details/opennoticeAjax",),
    "12": ("/detail/illegalAjax",),
    "14": ("/c/overduetaxsAjax",),
    "16": ("/c/randominspectionAjax", "/c/doublecheckupAjax"),
}

# 爱企查列表项字段在不同接口下命名不一致，用候选键容错取值，取不到就留空，绝不猜
_AQC_FIELD_CANDIDATES = {
    "11": {
        "court": ("authority", "decisionOrg", "organ"),
        "publish_date": ("enterDate", "putDate", "createTime"),
        "case_no": ("decisionNo", "caseNo"),
        "summary": ("putReason", "abnormalReason", "reason"),
    },
    "12": {
        # /detail/illegalAjax 实测列：enterDate / enterReason / authority /
        # leaveDate / leaveReason / leaveAuthority
        "court": ("authority",),
        "publish_date": ("enterDate",),
    },
    "14": {
        # /c/overduetaxsAjax 实测列：taxpayerNum / taxType / overdueAmount /
        # taxBureau / date
        "court": ("taxBureau",),
        "case_no": ("taxpayerNum",),
        "publish_date": ("date",),
        "execution_target": ("overdueAmount",),
    },
    "16": {
        # 抽查检查：inspectionDate / inspectionType / inspectionResult / inspectionAuthority
        # 双随机抽检：insDate / insauth / raninsPlaneName / raninsTypeName（结果在详情页补充）
        "court": ("inspectionAuthority", "insauth"),
        "publish_date": ("inspectionDate", "insDate"),
    },
    "24": {
        # 2026-12-30 实测 /details/stockFreezeAjax 仅返回 8 个字段：
        # beExecutedPerson / equalityAmount / notificationNumber / status / type /
        # typeAndStatus / stockFreezeKey / detailUrl。
        # 因此「法院 / 冻结起始日」在该接口无对应键——留空不猜（旧版写的
        # executionCourt / court / freezeStartDate / publishDate 均为不存在的键）。
        "court": (),
        "case_no": ("notificationNumber",),
        "defendant": ("beExecutedPerson",),
        "publish_date": (),
        "execution_target": ("equalityAmount",),
    },
    "28": {
        "plaintiff": ("equalityPledgor", "pledgor"),
        "defendant": ("equalityPawnee", "pawnee"),
        "case_no": ("licenseNumber", "regNo"),
        "publish_date": ("issueDate", "publishDate"),
    },
    "17": {
        "case_no": ("caseNumber", "caseNo"),
        "court": ("court", "courtName"),
        "publish_date": ("date", "filingDate"),
        "plaintiff": ("plaintiff", "plaintiffName"),
        "defendant": ("defendant", "defendantName"),
    },
    "18": {
        "case_no": ("caseNo", "caseNumber"),
        "court": ("court", "courtName"),
        "publish_date": ("hearingDate", "date"),
        "plaintiff": ("plaintiff", "plaintiffName"),
        "defendant": ("defendant", "defendantName"),
        "asset_desc": ("caseReason", "cause"),
    },
}

_AMOUNT_RE = re.compile(r"([\d,，.]+)\s*(万)?\s*元")


def _clean(v) -> str:
    s = "" if v is None else str(v).strip()
    return "" if s in ("-", "--", "None", "null") else s


def _pick(item: dict, keys: tuple) -> str:
    for k in keys:
        v = _clean(item.get(k))
        if v:
            return v
    return ""


def _amount_of(*texts) -> float | None:
    """从文本里抽金额；「万」按 10000 换算。抽不到返回 None，绝不填 0。"""
    for t in texts:
        m = _AMOUNT_RE.search(t or "")
        if not m:
            continue
        try:
            v = float(m.group(1).replace(",", "").replace("，", ""))
        except (TypeError, ValueError):
            continue
        return v * 10000 if m.group(2) else v
    return None


def _to_number(v) -> float | None:
    """纯数字串（如欠税余额 '12345.67'）转 float；非数字返回 None，绝不填 0。"""
    s = _clean(v).replace(",", "").replace("，", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _pace_from_cfg(cfg: dict, conn=None, day: str = "") -> PaceState:
    """与 orchestrator._pace_from_cfg 同构；本层自带一份，避免依赖框架私有函数。"""
    p = cfg.get("pace") or {}
    return PaceState(
        interval_sec=float(p.get("query_interval_sec", 20)),
        max_consecutive_invalid=int(p.get("stop_after_consecutive_invalid", 2)),
        daily_limit=int(p.get("daily_limit", 60)),
        conn=conn,
        day=day,
        interval_overrides={k: float(v) for k, v in (p.get("interval_overrides_sec") or {}).items()},
        limit_overrides={k: int(v) for k, v in (p.get("daily_limit_overrides") or {}).items()},
    )


def _entity_row(conn, name: str) -> dict:
    """取主体档案（含别名），供适配器做当事人核对与 build_event 归因子。

    entities 是框架侧的表，生产库未必有（全新库、或只跑了采集侧）。
    缺表时退化成「只有名字的最小档案」，让适配器照常按名字检索，
    而不是抛 no such table 把整条队列判成失败。
    """
    if not store.table_exists(conn, "entities"):
        return {"name": name, "aliases": [], "status": "active",
                "credit_code": "", "is_core": 0, "category": ""}
    row = conn.execute("SELECT * FROM entities WHERE name=?", (name,)).fetchone()
    d = dict(row) if row else {}
    d["name"] = d.get("name") or name
    try:
        al = json.loads(d.get("aliases") or "[]")
        d["aliases"] = al if isinstance(al, list) else []
    except Exception:  # noqa: BLE001
        d["aliases"] = []
    d.setdefault("status", "active")
    d.setdefault("credit_code", "")
    d.setdefault("is_core", 0)
    d.setdefault("category", "")
    return d


# ---------------------------------------------------------------- aiqicha 明细


def _aqc_fallback_url(pid: str) -> str:
    return f"https://aiqicha.baidu.com/company_detail_{pid}" if pid else ""


def _map_aqc_item(code: str, item: dict, pid: str) -> dict:
    """把爱企查列表项映射成表三字段：金额/法院/原告/被告/涉及资产。"""
    cand = _AQC_FIELD_CANDIDATES.get(code) or {}
    detail_url = _clean(item.get("detailUrl") or item.get("url") or "")
    if detail_url.startswith("/"):
        url = f"https://aiqicha.baidu.com{detail_url}"
    elif detail_url.startswith("http"):
        url = detail_url
    else:
        url = _aqc_fallback_url(pid)

    execution_target = _pick(item, cand.get("execution_target", ()))
    out = {
        "source": "aiqicha",
        "source_item_id": aqc._item_key(code, item),
        "summary": (_pick(item, cand.get("summary", ())) or aqc._item_summary(code, item))[:300],
        "source_url": url,
        "court": _pick(item, cand.get("court", ())),
        "case_no": _pick(item, cand.get("case_no", ())),
        "plaintiff": _pick(item, cand.get("plaintiff", ())),
        "defendant": _pick(item, cand.get("defendant", ())),
        "execution_target": execution_target,
        "asset_desc": _pick(item, cand.get("asset_desc", ())),
        "amount": (_amount_of(execution_target) or _to_number(execution_target)
                   or _amount_of(_clean(item.get("equalityAmount")))),
        "publish_date": _pick(item, cand.get("publish_date", ()))[:10],
        "occur_date": _pick(item, cand.get("publish_date", ()))[:10],
        "confidence": 80,
        "level": policy.factor_level(code),
        "raw": item,
    }
    return out


def _aqc_pid(conn, sess, name: str, cache: dict) -> str:
    """取主体 pid：先查本地快照（表可能不存在），再回退到实时搜索。"""
    if name in cache:
        return cache[name]
    pid = store.fetch_pid(conn, name)
    if not pid and sess is not None:
        try:
            ent = aqc.search_company(sess, name)
            pid = (ent or {}).get("pid") or ""
        except Exception:  # noqa: BLE001
            pid = ""
    cache[name] = pid
    return pid


def _fetch_aiqicha(conn, queue: dict, sess, pid_cache: dict) -> list[dict]:
    """按索引抓爱企查明细；只取该因子对应的列表接口（16 聚合两个接口）。"""
    if sess is None:
        return []
    code = queue["factor_code"]
    paths = _AQC_PATHS.get(code)
    if not paths:
        return []
    name = queue["entity_name"]
    pid = _aqc_pid(conn, sess, name, pid_cache)
    if not pid:
        return []
    items: list[dict] = []
    for path in paths:
        # 均为免费明细接口，免签名头（与 aiqicha_adapter.collect 内调用一致）
        got = aqc.fetch_module_pages(sess, pid, path, need_sign=False, max_pages=5)
        if code == "16":
            got = aqc.inflate_xunjian_items(sess, pid, code, got)
        elif code == "17":
            got = aqc.inflate_filing_items(sess, pid, got)
        elif code == "18":
            got = aqc.inflate_opennotice_items(sess, pid, got)
        elif code == "28":
            got = aqc.inflate_equitypledge_items(sess, pid, got)
        items.extend(x for x in got if isinstance(x, dict))
    return [_map_aqc_item(code, it, pid) for it in items]


# ---------------------------------------------------------------- 本地变动即明细


def _self_detail(conn, queue: dict) -> list[dict]:
    """标量 / 名单型因子的第二层兜底：从表二的 prev/curr 还原明细行。

    正常路径下，这类因子在第一层采集时就已经把明细写进表三了（见
    snapshot_layer._self_detail_rows），不会留到第二层。本函数只用于：
    - 第一层当时取不到 pid（无原链）而跳过的；
    - 历史遗留的 pending 索引补处理。

    真正的摘要生成与行组装在 factor_store，避免两层出现两份实现。
    """
    name = queue["entity_name"]
    code = queue["factor_code"]
    prev_v = (queue.get("prev_value") or "").strip()
    curr_v = (queue.get("curr_value") or "").strip()
    if not prev_v and not curr_v:
        return []

    pid = store.fetch_pid(conn, name)
    url = _aqc_fallback_url(pid)
    if not url:
        return []  # 无原链则不落表，交由上层记 no_detail，绝不填假链接

    short = policy.factor_short(code)
    summary = store.self_change_summary(
        code, short, prev_v, curr_v,
        queue.get("change_type") or "", policy.detail_kind(code),
    )
    if not summary:
        return []
    d = store.build_self_detail(queue, summary, url, policy.factor_level(code))
    return [d] if d else []


# ---------------------------------------------------------------- 公开源明细


def _raw_to_detail(item, factor_code: str, event: dict | None) -> dict:
    """RawItem（已由适配器产出）→ 表三字段。适配器已负责案号/当事人/资产抽取。"""
    ex = item.extra or {}
    applicants = ex.get("applicants") or []
    respondents = ex.get("respondents") or []

    plaintiff = _clean(ex.get("plaintiff")) or "、".join(
        str(x).strip() for x in applicants if str(x).strip()
    )
    defendant = _clean(ex.get("defendant")) or "、".join(
        str(x).strip() for x in respondents if str(x).strip()
    )
    execution_target = _clean(ex.get("execution_target"))
    asset_desc = _clean(ex.get("asset"))

    publish = _clean(ex.get("publish_date")) or (item.occur_date or "")
    level = (event or {}).get("level") or policy.factor_level(factor_code)
    return {
        "source": item.source,
        "source_item_id": item.source_id,
        "summary": (item.title or "")[:300],
        "source_url": item.url,
        "publish_date": publish[:10],
        "occur_date": (item.occur_date or publish)[:10],
        "case_no": item.case_no or "",
        "court": item.court or "",
        "plaintiff": plaintiff,
        "defendant": defendant,
        "execution_target": execution_target,
        "asset_desc": asset_desc,
        "amount": item.amount if item.amount is not None else (
            _amount_of(execution_target) or _amount_of(asset_desc)
        ),
        "level": level,
        "confidence": 95 if item.source in ("pccz", "shcpe") else 90,
        "raw": {"title": item.title, "raw_text": (item.raw_text or "")[:1500], "extra": ex},
    }


def _fetch_via_collect(conn, queue: dict, pace: PaceState, source: str, cfg: dict) -> list[dict]:
    """调对应适配器 collect()，只保留归入该因子编号的条目。"""
    name = queue["entity_name"]
    code = queue["factor_code"]
    ent = _entity_row(conn, name)

    if source == "pccz":
        from src.subagents.collector import pccz_adapter as adp
    elif source == "rmfygg":
        from src.subagents.collector import rmfygg_adapter as adp
    elif source == "tyc":
        from src.subagents.collector import tyc_adapter as adp
    elif source == "shcpe":
        from src.subagents.collector import shcpe_adapter as adp
    elif source == "tyc_invest":
        from src.subagents.collector import tyc_invest_adapter as adp
    else:
        return []

    res = adp.collect(cfg, [ent], pace, conn=conn, today=queue["detected_date"])
    out: list[dict] = []
    for item in res.items or []:
        event = build_event(item, ent, cfg)
        if not event:
            continue
        if str(event["detail"].get("factor_code") or "") != code:
            continue
        if not item.url:
            continue  # 无原官网链接不落表，交由上层记 no_detail
        out.append(_raw_to_detail(item, code, event))
    return out


# ---------------------------------------------------------------- 主流程


def fetch_day(cfg: dict, conn, day: str = "", limit: int = 200,
              dry_run: bool = False) -> dict:
    """处理当日全部待抓取索引，落表三并收口表二状态。"""
    day = day or now_cst().strftime("%Y-%m-%d")
    store.ensure_schema(conn)
    created = store.ensure_upstream_tables(conn)
    queue = store.pending_queue(conn, day=day, limit=limit)
    stats = {
        "day": day, "queued": len(queue), "fetched": 0, "no_detail": 0,
        "failed": 0, "self_detail": 0, "details": 0, "skipped_no_source": 0,
        "upstream_created": created,
    }
    if not queue:
        return stats

    pace = _pace_from_cfg(cfg, conn=conn, day=day)
    # 只有真要回源抓的因子才建浏览器会话；self / count-only / 无源 一律不用浏览器
    needs_aqc = any(
        q["factor_code"] in _AQC_PATHS and policy.needs_external_fetch(q["factor_code"])
        for q in queue
    )
    sess = None
    if needs_aqc and not dry_run:
        try:
            sess = aqc.make_session(
                cfg, cdp_url=(cfg.get("sources") or {}).get("cdp_url", "")
            )
        except Exception:  # noqa: BLE001
            sess = None

    pid_cache: dict[str, str] = {}
    for q in queue:
        chain = policy.source_chain(q["factor_code"])
        src = chain[0] if chain else ""
        if not chain or policy.is_count_only(q["factor_code"]):
            # 无自动明细源，或只有计数无可下钻条目 → 标 manual，交人工核验，
            # 绝不编造明细填充（count-only 的数值变动会随 T1 计数一并呈现）。
            if not dry_run:
                note = ("仅平台侧计数，无可下钻条目" if policy.is_count_only(q["factor_code"])
                        else "无自动明细源，转人工核验")
                store.mark_queue(conn, q["queue_id"], store.QUEUE_MANUAL,
                                 error=note, bump_attempt=False)
            stats["skipped_no_source"] += 1
            continue
        if not dry_run:
            store.mark_queue(conn, q["queue_id"], store.QUEUE_FETCHING, bump_attempt=False)

        # 按回退链逐源尝试：官网优先，官网无果再走商业源。
        # 记录每一源的失败原因，全部落空时写进 note 供人工核查。
        rows: list[dict] = []
        used = ""
        tried: list[str] = []
        for cand in chain:
            tried.append(cand)
            try:
                if cand == "self":
                    got = _self_detail(conn, q)
                elif cand == "aiqicha_detail":
                    got = _fetch_aiqicha(conn, q, sess, pid_cache)
                else:
                    got = _fetch_via_collect(conn, q, pace, cand, cfg)
            except Exception as e:  # noqa: BLE001
                tried[-1] = f"{cand}({str(e)[:60]})"
                continue
            if got:
                rows, used = got, cand
                break

        if not rows and not used:
            # 所有源都试过但没有条目：这是合法结果（该因子确实无明细），
            # 记 no_detail 并留痕试过哪些源，由登记侧决定是否人工补。
            if not dry_run:
                store.mark_queue(conn, q["queue_id"], store.QUEUE_NO_DETAIL,
                                 error="明细待补：已试 " + "、".join(tried),
                                 bump_attempt=False)
            stats["no_detail"] += 1
            continue

        if dry_run:
            stats["details"] += len(rows)
            continue
        n = store.put_details(conn, q, rows) if rows else 0
        st = store.finalize_queue(conn, q)
        stats["details"] += n
        stats["fetched" if st == store.QUEUE_FETCHED else "no_detail"] += 1
        time.sleep(0.2)

    return stats


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="第二层：按变动索引抓取明细 → 表三")
    ap.add_argument("--config", default=None)
    ap.add_argument("--day", default="")
    ap.add_argument("--limit", type=int, default=200)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    cfg = load_config(args.config)
    conn = dbm.connect(cfg["db_path"])
    try:
        st = fetch_day(cfg, conn, day=args.day, limit=args.limit, dry_run=args.dry_run)
        print(json.dumps(st, ensure_ascii=False, indent=2))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
