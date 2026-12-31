# -*- coding: utf-8 -*-
"""飞书台账写入（对齐 2026-12-28 现网结构）。

三张表的分工：
- T2 异常总表（23 列）：实质事件明细行。只追加，不覆盖外部「汇总行」。
- T3 每日新增异常表（14 列）：每日新增留痕，按天聚合。
- T6 数据源表（15 列）：单次查询留痕（哪个源、哪家企业、查到没、结论来源）。

写入口径铁律：
1. 只写台账现网存在的列。飞书对多余字段报错、对缺失列静默不写——必须先确认列存在。
2. select 字段只喂选项内的值，否则整条记录被拒。
3. T3 无「信用」一级选项，写 T3 时降级为「其他」。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import date, timedelta
from pathlib import Path

from src.common.timeutil import now_iso
from src.subagents.normalizer.events import (
    SOURCE_LABEL,
    SOURCE_TIER,
    T3_LEVEL_FALLBACK,
)
from src.subagents.normalizer.factors import parse_factor


def _canonical_factor_labels(ev: dict) -> tuple[str, str]:
    """兼容存量旧二级短名：能映射到 35 因子的一律输出标准列名与一级分类。"""
    f = parse_factor(ev.get("subcategory") or "")
    if f is not None:
        return f.category, f.name
    return ev.get("category") or "", ev.get("subcategory") or ""

# ---- 现网字段白名单（2026-12-28 +field-list 实测）----
T2_FIELDS = {
    "事件ID", "企业名称", "统一社会信用代码", "主体类别", "与我方关系", "当前存续状态",
    "事件日期", "事件一级", "事件二级", "事件摘要", "变动前", "变动后", "严重度",
    "案号/文号", "法院/机关", "涉及金额", "涉及资产", "涉及人员", "是否最新公开",
    "原告/申请人", "被告/被申请人", "执行标的",
    "置信度", "对我方影响", "建议动作", "处置状态",
    "原文链接", "关联项目/资产包", "责任跟进人", "备注",
}
T3_FIELDS = {
    "日期", "新增日期", "今日状态", "企业名称", "统一社会信用代码", "事件一级", "事件二级", "事件摘要",
    "记录类型", "数据状态",
    "因子编号", "今日新增数", "事件日期", "变动前", "变动后", "严重度", "法院/机关",
    "涉及金额", "涉及资产", "涉及人员", "是否最新公开",
    "原告/申请人", "被告/被申请人", "执行标的", "置信度",
    "对我方影响", "建议动作", "处置状态", "备注", "原文链接",
}
T6_FIELDS = {
    "记录ID", "查询时间", "数据源", "企业名称", "值/摘要", "原文链接", "来源层级",
    "查询结果", "风控状态", "标签", "冲突类型", "是否与官方一致", "最终采信",
    "结论来源", "备注",
}

# T2/T3 共有的事件一级选项；T3 少一个「信用」
EVENT_CATEGORIES = ("破产", "股权变更", "司法执行", "主体资格", "税务", "信用", "担保抵押", "其他")
T3_CATEGORIES = tuple(c for c in EVENT_CATEGORIES if c not in T3_LEVEL_FALLBACK)

SEVERITIES = ("P0", "P1", "P2", "P3")
DISPOSAL = ("待确认", "已确认", "忽略", "转处置", "已处置", "已闭环")
QUERY_RESULT = ("有", "无", "未查成", "未覆盖")
RISK_STATE = ("正常", "验证码", "限频", "封禁")
CONSISTENCY = ("一致", "不一致", "无法比对", "不适用")
CONFLICT = ("无", "官方未同步", "口径不同", "数据错误", "时点差异")
ADOPT = ("是", "否", "暂定")
CONCLUSION_SOURCE = ("官方", "商业共识", "人工", "暂定")

# 事件二级 → 对我方影响 / 建议动作（按影响机理归类，非按来源）
ADVICE_BY_SUBCATEGORY = {
    "破产受理": ("可能触发债权申报，受偿顺序生变", "核实案号、法院与债权申报截止日"),
    "破产申请审查": ("破产程序可能启动，受偿预期下降", "核实申请人与受理进展"),
    "破产宣告": ("进入破产清算，债权按顺序受偿", "核实管理人并申报债权"),
    "重整": ("进入重整程序，债务重组方案待定", "核实重整计划与表决安排"),
    "清算": ("进入清算，资产将被处置分配", "核实清算组与财产清单"),
    "债权申报公告": ("债权申报期限开始计算", "在截止日前完成债权申报"),
    "管理人指定": ("管理人接管，需对接债权确认", "联系管理人确认债权金额"),
    "破产终结": ("破产程序终结，未受偿部分可能灭失", "核实终结裁定与分配结果"),
    "破产财产处置": ("破产财产变现影响受偿金额", "跟踪拍卖/变卖成交与分配方案"),
    "存续状态变更": ("主体资格变化，影响追索与送达对象", "核实登记状态并调整追索方案"),
    "开庭公告": ("诉讼进程推进，可能存在败诉赔付风险", "跟踪开庭时间与判决结果"),
    "立案信息": ("新增诉讼，或有负债上升", "核实案由、标的与保全情况"),
    "裁判文书": ("裁判结果确定，或有负债转为实定债务", "核实判项、履行期限与上诉状态"),
    "送达公告": ("被告可能失联，影响送达与执行", "核查实际经营地并评估财产线索"),
    "公示催告": ("票据/权利状态存在争议", "核实票据权利与申报期限"),
    "被执行人": ("进入强制执行，可执行财产可能被查控", "核实执行标的、财产查控与和解可能"),
    "司法拍卖": ("资产进入司法处置，偿债基础被压缩", "核实拍卖标的、评估价与顺位"),
    "诉讼公告": ("涉诉事项新增，需跟踪进展", "核实案由与标的金额"),
    "股权司法拍卖": ("股权可能易主，控制权稳定性下降", "核实拍卖标的与竞买人"),
    "司法拍卖上拍": ("核心资产可能被处置，影响偿债基础", "核实拍卖标的、评估价与顺位"),
    "司法拍卖二拍": ("资产降价再拍，回收率下降", "核实降价幅度与成交风险"),
    "司法拍卖流拍": ("资产变现受阻，回收周期拉长", "评估以物抵债可行性"),
    "司法变卖": ("资产进入变卖，处置速度快", "核实变卖价与竞买情况"),
    "风险总量变动": ("商业平台风险计数变动，明细需人工核", "登录平台核查新增风险明细"),
}
DEFAULT_ADVICE = ("待补我方关系后判断", "核实明细并评估对我方债权/担保/项目的影响")

SENTINEL_NOTE = "哨兵自动写入"


class LarkError(RuntimeError):
    pass


def _exe_cmd() -> list[str]:
    """node 直调 run.js，避免 .cmd shim 拆坏多行参数。可用 LARK_CLI_RUN_JS 环境变量覆盖路径。"""
    node = shutil.which("node") or "node"
    env_js = os.environ.get("LARK_CLI_RUN_JS")
    if env_js and Path(env_js).exists():
        return [node, env_js]
    run_js = (
        Path.home() / "AppData" / "Roaming" / "npm" / "node_modules"
        / "@larksuite" / "cli" / "scripts" / "run.js"
    )
    if run_js.exists():
        return [node, str(run_js)]
    return [shutil.which("lark-cli.cmd") or "lark-cli.cmd"]


def _run(args: list[str], cwd: str | None = None) -> dict:
    p = subprocess.run(
        [*_exe_cmd(), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        cwd=cwd,
    )
    out = (p.stdout or "").strip()
    try:
        d = json.loads(out)
    except Exception as e:
        raise LarkError(f"lark-cli 返回非 JSON: {out[:300]} stderr={p.stderr[:300]}") from e
    if not d.get("ok"):
        raise LarkError(f"lark-cli 失败: {d.get('error')}")
    return d


def _batch_create(cfg: dict, table_key: str, records: list[dict]) -> list[str]:
    """批量建记录。--json 只收 cwd 相对路径，故写临时文件后切 cwd 调用。"""
    fs = cfg["feishu"]
    table = (fs.get("tables") or {}).get(table_key)
    if not table:
        raise LarkError(f"未配置 tables.{table_key}")
    work = Path(cfg["raw_dir"]).parent / "_lark_tmp"
    work.mkdir(parents=True, exist_ok=True)
    tmp = work / f"{table_key}_{now_iso().replace(':', '').replace(' ', '_')}.json"
    tmp.write_text(json.dumps({"create_records": records}, ensure_ascii=False), encoding="utf-8")
    try:
        d = _run(
            [
                "base", "+record-batch-create",
                "--base-token", fs["base_token"],
                "--table-id", table,
                "--as", fs.get("identity", "user"),
                "--json", f"@{tmp.name}",
            ],
            cwd=str(work),
        )
    finally:
        tmp.unlink(missing_ok=True)
    ids = (d.get("data") or {}).get("record_id_list") or []
    if len(ids) != len(records):
        raise LarkError(f"创建条数不一致: sent={len(records)} got={len(ids)}")
    return ids


def _clean(rec: dict, allowed: set[str]) -> dict:
    """只保留白名单列，并丢弃 None / 空串（空串会覆盖已有值或触发类型错）。"""
    out = {}
    for k, v in rec.items():
        if k not in allowed:
            continue
        if v is None or v == "":
            continue
        out[k] = v
    return out


def _dt(s: str) -> str:
    """datetime 列要求 'YYYY-MM-DD HH:MM'。仅有日期时补 00:00。"""
    if not s:
        return ""
    s = str(s)
    if len(s) >= 16 and "T" in s:
        return s[:16].replace("T", " ")
    if len(s) >= 16:
        return s[:16]
    if len(s) == 10:
        return f"{s} 00:00"
    return ""


def _analysis(ev: dict) -> dict:
    return ((ev.get("detail") or {}).get("analysis") or {}) if isinstance(ev.get("detail"), dict) else {}


def _summary_quality_note(ev: dict) -> str:
    q = ((ev.get("detail") or {}).get("summary_quality") or {})
    if isinstance(q, dict) and q.get("ok") is False:
        return "｜摘要待补：" + "；".join(str(x) for x in (q.get("issues") or []))
    return ""


def _summary(ev: dict) -> str:
    a = _analysis(ev)
    return str(a.get("summary") or ev.get("title") or ev.get("subcategory") or "")


def _join(v) -> str:
    if isinstance(v, list):
        return "、".join(str(x) for x in v if x not in (None, ""))
    return "" if v is None else str(v)


def _analysis_fields(ev: dict) -> dict:
    a = _analysis(ev)
    return {
        "是否最新公开": a.get("is_latest") or "",
        "涉及人员": a.get("related_persons") or "",
        "涉及资产": a.get("asset") or "",
    }


def _party_fields(ev: dict) -> dict:
    extra = ((ev.get("detail") or {}).get("extra") or {}) if isinstance(ev.get("detail"), dict) else {}
    plaintiff = extra.get("plaintiff") or extra.get("applicant") or _join(extra.get("applicants"))
    defendant = extra.get("defendant") or extra.get("respondent") or _join(extra.get("respondents"))
    target = extra.get("execution_target") or extra.get("target_amount") or ""
    asset = extra.get("asset") or extra.get("asset_desc") or extra.get("标的物") or ""
    return {"原告/申请人": plaintiff, "被告/被申请人": defendant, "执行标的": target, "涉及资产": asset}


def _advice(ev: dict) -> tuple[str, str]:
    from src.subagents.normalizer.factors import default_impact_action, parse_factor

    a = _analysis(ev)
    if a.get("impact") or a.get("action"):
        return (str(a.get("impact") or ""), str(a.get("action") or ""))
    f = parse_factor(ev.get("subcategory") or "")
    if f is not None:
        return default_impact_action(f.code)
    return ADVICE_BY_SUBCATEGORY.get(ev["subcategory"], DEFAULT_ADVICE)


def _t3_category(cat: str) -> str:
    return T3_LEVEL_FALLBACK.get(cat, cat)


# ---------------- T2 异常总表 ----------------

def event_to_t2(ev: dict, ent: dict | None = None) -> dict:
    """事件 → T2 记录（明细行）。外部「汇总行」不重算、不覆盖。"""
    ent = ent or {}
    impact, action = _advice(ev)
    extra = (ev.get("detail") or {}).get("extra") or {}
    cat, sub = _canonical_factor_labels(ev)
    pf = parse_factor(ev.get("subcategory") or "")
    t2_sub = pf.short if pf is not None else sub  # T2 沿用现网短名（如「开庭公告」），T1 列名才带编号前缀
    note_base = f"{SENTINEL_NOTE}｜来源：{SOURCE_LABEL.get(ev['source'], ev['source'])}"
    caliber_note = str(extra.get("caliber_note") or "").strip()
    remark = f"{note_base}｜{caliber_note}" if caliber_note else note_base
    remark += _summary_quality_note(ev)
    rec = {
        "企业名称": ev["entity_name"],
        "统一社会信用代码": ev.get("credit_code") or ent.get("credit_code") or "",
        "主体类别": ent.get("category") or "",
        "与我方关系": ent.get("relation") or "",
        "当前存续状态": ent.get("open_status") or "",
        "事件日期": _dt(ev.get("occur_date") or ""),
        "事件一级": cat,
        "事件二级": t2_sub,
        "事件摘要": _summary(ev),
        "变动前": str(extra.get("before") or ""),
        "变动后": str(extra.get("after") or ""),
        "严重度": ev["level"],
        "案号/文号": ev.get("case_no") or "",
        "法院/机关": ev.get("court") or "",
        **_party_fields(ev), **_analysis_fields(ev),
        "置信度": int(ev.get("confidence") or 0) if ev.get("confidence") is not None else "",
        "对我方影响": impact,
        "建议动作": action,
        "处置状态": "待确认",
        "原文链接": ev.get("source_url") or "",
        "备注": remark,
    }
    amt = ev.get("amount")
    if amt is None:
        amt = _analysis(ev).get("amount")
    if amt not in (None, ""):
        try:
            rec["涉及金额"] = float(str(amt).replace(",", "").replace("元", ""))
        except (TypeError, ValueError):
            pass
    return _clean(rec, T2_FIELDS)


# ---------------- T3 每日新增异常表 ----------------

def event_to_t3(ev: dict, ent: dict | None = None) -> dict:
    ent = ent or {}
    impact, action = _advice(ev)
    extra = (ev.get("detail") or {}).get("extra") or {}
    cat, sub = _canonical_factor_labels(ev)
    rec = {
        "日期": _dt(now_iso()),
        "事件日期": _dt(ev.get("occur_date") or ""),
        "企业名称": ev["entity_name"],
        "统一社会信用代码": ev.get("credit_code") or ent.get("credit_code") or "",
        "事件一级": _t3_category(cat),
        "事件二级": sub,
        "事件摘要": _summary(ev),
        "变动前": str(extra.get("before") or ""),
        "变动后": str(extra.get("after") or ""),
        "严重度": ev["level"] if ev["level"] in SEVERITIES else "P2",
        "法院/机关": ev.get("court") or "",
        **_party_fields(ev), **_analysis_fields(ev),
        "置信度": int(ev.get("confidence") or 0) if ev.get("confidence") is not None else "",
        "对我方影响": impact,
        "建议动作": action,
        "处置状态": "待确认",
        "原文链接": ev.get("source_url") or "",
        "备注": f"{SENTINEL_NOTE}｜来源：{SOURCE_LABEL.get(ev['source'], ev['source'])}" + _summary_quality_note(ev),
    }
    amt = ev.get("amount")
    if amt is None:
        amt = _analysis(ev).get("amount")
    if amt not in (None, ""):
        try:
            rec["涉及金额"] = float(str(amt).replace(",", "").replace("元", ""))
        except (TypeError, ValueError):
            pass
    return _clean(rec, T3_FIELDS)


def build_daily_t3_rows(events: list[dict], entity_map: dict[str, dict] | None = None,
                        day: str = "") -> list[dict]:
    """把某日新增事件聚合为 T3 每日新增异常表的行（每公司一行；无新增一行汇总）。"""
    entity_map = entity_map or {}
    day = day or now_iso()[:10]
    order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
    by_comp: dict[str, list[dict]] = {}
    for ev in events:
        if isinstance(ev.get("detail_json"), str) and "detail" not in ev:
            ev = _row_to_event(ev)
        name = ev.get("entity_name") or ""
        if name:
            by_comp.setdefault(name, []).append(ev)
    rows: list[dict] = []
    for name, evs in by_comp.items():
        ent = entity_map.get(name) or {}
        if len(evs) == 1:
            rec = event_to_t3(evs[0], ent)
            rec.update({
                "日期": f"{day} 00:00", "新增日期": f"{day} 00:00", "今日状态": ["有新增"],
            })
            rows.append(rec)
            continue
        cats = [ev.get("category") or "其他" for ev in evs]
        sevs = sorted((ev.get("level") or "P2" for ev in evs), key=lambda x: order.get(x, 9))
        impacts = "；".join(dict.fromkeys(_advice(e)[0] for e in evs if _advice(e)[0]))[:400]
        actions = "；".join(dict.fromkeys(_advice(e)[1] for e in evs if _advice(e)[1]))[:400]
        summary = "；".join(f"{i + 1}) {_summary(e)}" for i, e in enumerate(evs))[:900]
        parties = _party_fields(evs[0])
        rec = {
            "日期": f"{day} 00:00", "新增日期": f"{day} 00:00",
            "企业名称": name, "统一社会信用代码": evs[0].get("credit_code") or ent.get("credit_code") or "",
            "今日状态": ["有新增"], "事件一级": [cats[0] if len(set(cats)) == 1 else "其他"],
            "事件二级": f"当日多项新增（{len(evs)}项）", "事件摘要": summary,
            "严重度": sevs[0] if sevs else "P2", "法院/机关": evs[0].get("court") or "",
            **parties, "置信度": int(evs[0].get("confidence") or 0) if evs[0].get("confidence") is not None else "",
            "对我方影响": impacts, "建议动作": actions,
            "处置状态": "待确认", "备注": f"当日新增 {len(evs)} 项（公司级汇总）",
        }
        rows.append(_clean(rec, T3_FIELDS))
    if not rows:
        rows.append({
            "日期": f"{day} 00:00", "新增日期": f"{day} 00:00",
            "企业名称": "今日无任何公司新增", "统一社会信用代码": "",
            "今日状态": ["今日无新增"], "事件摘要": "今日无任何公司新增",
            "备注": "每日记录：今日无任何公司新增",
        })
    return rows


def _extra_item_to_t3_rec(it: dict, day: str) -> dict | None:
    """把 daily_diff 产出的计数/快照 diff 条目转为标准 T3 记录形态（供统一按公司聚合）。"""
    name = str(it.get("企业名称") or it.get("entity_name") or "").strip()
    if not name:
        return None
    cat = it.get("事件一级") or it.get("category") or "其他"
    cat_v = cat[0] if isinstance(cat, list) and cat else str(cat)
    sev = it.get("严重度") or it.get("level") or "P2"
    sev_v = sev[0] if isinstance(sev, list) and sev else str(sev)
    rec = {
        "日期": f"{day} 00:00", "新增日期": f"{day} 00:00",
        "企业名称": name,
        "统一社会信用代码": str(it.get("统一社会信用代码") or ""),
        "事件一级": _t3_category(cat_v),
        "事件二级": str(it.get("事件二级") or "计数变动"),
        "因子编号": str(it.get("因子编号") or ""),
        "今日新增数": int(it.get("新增数量") or 0),
        "事件摘要": str(it.get("事件摘要") or "")[:900],
        "变动前": str(it.get("变动前") or ""), "变动后": str(it.get("变动后") or ""),
        "严重度": sev_v if sev_v in SEVERITIES else "P2",
        "对我方影响": str(it.get("对我方影响") or "")[:400],
        "建议动作": str(it.get("建议动作") or "")[:400],
        "处置状态": "待确认",
        "备注": str(it.get("备注") or "主源计数diff"),
        "原文链接": str(it.get("原文链接") or ""),
        "事件日期": f"{day} 00:00", "是否最新公开": "是",
        "今日状态": ["有新增"],
    }
    return _clean(rec, T3_FIELDS | {"今日状态"})


def build_merged_t3_rows(events: list[dict], entity_map: dict[str, dict] | None = None,
                         day: str = "", extra_items: list[dict] | None = None) -> list[dict]:
    """T3 每日新增：以 T1/主源计数增量为驱动，按「企业 × 因子」一行。

    - 计数增量行（daily_diff 产出）决定今天哪些因子增加；
    - 同企业同因子下，把本轮新采集到的明细事件合并进摘要、当事人、执行标的、原文链接；
    - 没有明细时保留「新增 N 条，明细待补」，并带主源链接，供触发式补采；
    - 无任何增量时写一行「今日无任何公司新增」。
    """
    entity_map = entity_map or {}
    day = day or now_iso()[:10]
    order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
    groups: dict[tuple[str, str], dict] = {}

    def _ensure(name: str, code: str) -> dict:
        return groups.setdefault((name, code), {"events": [], "items": []})

    for ev in events or []:
        if isinstance(ev.get("detail_json"), str) and "detail" not in ev:
            ev = _row_to_event(ev)
        name = ev.get("entity_name") or ""
        f = parse_factor(ev.get("subcategory") or "")
        if not name or f is None:
            continue
        rec = event_to_t3(ev, entity_map.get(name) or {})
        rec.update({"日期": f"{day} 00:00", "新增日期": f"{day} 00:00"})
        _ensure(name, f.code)["events"].append(rec)

    for it in extra_items or []:
        rec = _extra_item_to_t3_rec(it, day)
        if not rec:
            continue
        f = parse_factor(it.get("事件二级") or "")
        code = f.code if f is not None else str(it.get("因子编号") or "")
        if not code:
            continue
        _ensure(rec["企业名称"], code)["items"].append(it)

    rows: list[dict] = []
    for (name, code), g in sorted(groups.items()):
        recs = g["events"]
        items = g["items"]
        f = parse_factor(code)
        factor_name = f.name if f is not None else (str(items[0].get("事件二级") or "") if items else code)
        delta = 0
        for it in items:
            try:
                delta += int(it.get("新增数量") or it.get("今日新增数") or 0)
            except (TypeError, ValueError):
                pass
        if not delta and recs:
            delta = len(recs)
        sevs = sorted((str(r.get("严重度") or "P2") for r in recs), key=lambda x: order.get(x, 9))
        summaries = [str(r.get("事件摘要") or "") for r in recs if r.get("事件摘要")]

        def _t(r: dict, k: str) -> str:
            v = r.get(k)
            return v[0] if isinstance(v, list) and v else str(v or "")

        def _merged(k: str, sep: str = "、") -> str:
            vals = list(dict.fromkeys(_t(r, k) for r in recs if _t(r, k)))
            return sep.join(vals)[:400]

        item_summaries = [str(it.get("事件摘要") or "") for it in items if it.get("事件摘要")]
        if summaries:
            prefix = f"{factor_name} 新增 {delta} 条：" if delta else f"{factor_name}："
            summary = prefix + "；".join(f"{i + 1}) {x}" for i, x in enumerate(summaries))
        elif item_summaries:
            summary = "；".join(item_summaries) + "（明细待补，已进入触发式补采）"
        elif items:
            summary = f"{factor_name} 新增 {delta} 条（明细待补，已进入触发式补采）"
        else:
            summary = f"{factor_name} 新增 {delta} 条"
        summary = summary[:900]
        confs = []
        for r in recs:
            try:
                if r.get("置信度") not in (None, ""):
                    confs.append(int(float(r.get("置信度"))))
            except (TypeError, ValueError):
                pass
        rec = {
            "日期": f"{day} 00:00", "新增日期": f"{day} 00:00",
            "今日状态": ["有新增"], "企业名称": name,
            "统一社会信用代码": next((str(r.get("统一社会信用代码") or "") for r in recs if r.get("统一社会信用代码")), ""),
            "因子编号": code, "今日新增数": delta,
            "事件一级": [_t3_category(str(recs[0].get("事件一级") or "其他"))] if recs else ["其他"],
            "事件二级": factor_name,
            "事件摘要": summary,
            "事件日期": next((_t(r, "事件日期") for r in recs if _t(r, "事件日期")), f"{day} 00:00"),
            "严重度": sevs[0] if sevs else ("P2" if not items else "P2"),
            "法院/机关": _merged("法院/机关"),
            "涉及资产": _merged("涉及资产"),
            "涉及人员": _merged("涉及人员"),
            "是否最新公开": ("是" if any(_t(r, "是否最新公开") == "是" for r in recs) else
                         ("否" if any(_t(r, "是否最新公开") == "否" for r in recs) else "待核")),
            "原告/申请人": _merged("原告/申请人"),
            "被告/被申请人": _merged("被告/被申请人"),
            "执行标的": _merged("执行标的"),
            "涉及金额": max((float(r.get("涉及金额")) for r in recs if r.get("涉及金额") not in (None, "")), default=""),
            "置信度": max(confs) if confs else "",
            "原文链接": "；".join(dict.fromkeys(
                [*(_t(r, "原文链接") for r in recs if _t(r, "原文链接")),
                 *(str(it.get("原文链接") or "") for it in items if it.get("原文链接"))]
            ))[:1000],
            "对我方影响": "；".join(dict.fromkeys(_t(r, "对我方影响") for r in recs if _t(r, "对我方影响")))[:400],
            "建议动作": "；".join(dict.fromkeys(_t(r, "建议动作") for r in recs if _t(r, "建议动作")))[:400],
            "处置状态": "待确认",
            "备注": f"T1/主源计数增量驱动；{'有明细' if recs else '明细待补'}；来源 diff {day}",
        }
        rows.append(_clean(rec, T3_FIELDS))

    if not rows:
        rows.append({
            "日期": f"{day} 00:00", "新增日期": f"{day} 00:00",
            "企业名称": "今日无任何公司新增", "统一社会信用代码": "",
            "今日状态": ["今日无新增"], "事件摘要": "今日无任何公司新增",
            "备注": "每日记录：今日无任何公司新增",
        })
    return rows


def replace_daily_t3_rows(cfg: dict, day: str, rows: list[dict]) -> dict:
    """按给定 T3 行重写某日 T3（登记侧分层视图路径用）。"""
    fs = cfg["feishu"]
    tid = (fs.get("tables") or {}).get("t3") or (fs.get("tables") or {}).get("T3")
    if not tid:
        raise LarkError("未配置 tables.t3")
    ids: list[str] = []
    offset = 0
    while True:
        d = _run([
            "base", "+record-list", "--base-token", fs["base_token"], "--table-id", tid,
            "--as", fs.get("identity", "user"), "--limit", "200", "--offset", str(offset),
            "--format", "json",
        ]).get("data") or {}
        cols = d.get("fields") or []
        batch = d.get("data") or []
        rids = d.get("record_id_list") or []
        pos = {c: k for k, c in enumerate(cols)}
        for rid, row in zip(rids, batch):
            dates = [str(row[pos.get(k, -1)] if k in pos else "")[:10] for k in ("日期", "新增日期")]
            if day in dates:
                ids.append(rid)
        if not batch or len(batch) < 200:
            break
        offset += len(batch)
    deleted = 0
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        _run([
            "base", "+record-delete", "--base-token", fs["base_token"], "--table-id", tid,
            "--as", fs.get("identity", "user"), "--json", json.dumps({"record_id_list": chunk}),
            "--yes",
        ])
        deleted += len(chunk)
    out_rows = rows or [{
        "日期": f"{day} 00:00", "新增日期": f"{day} 00:00",
        "企业名称": "今日无任何公司新增", "统一社会信用代码": "",
        "今日状态": ["今日无新增"], "事件摘要": "今日无任何公司新增",
        "备注": "每日记录：今日无任何公司新增",
    }]
    _batch_create(cfg, "t3", out_rows)
    return {"ok": True, "deleted": deleted, "created": len(out_rows),
            "companies": len({r.get("企业名称") for r in out_rows if "有新增" in (r.get("今日状态") or [])})}


def replace_daily_t3(cfg: dict, day: str, events: list[dict],
                     entity_map: dict[str, dict] | None = None,
                     extra_items: list[dict] | None = None) -> dict:
    """重写某日 T3 每日新增表：先删当日旧行，再按公司聚合写入。"""
    fs = cfg["feishu"]
    tid = (fs.get("tables") or {}).get("t3")
    if not tid:
        raise LarkError("未配置 tables.t3")
    ids: list[str] = []
    offset = 0
    while True:
        d = _run([
            "base", "+record-list", "--base-token", fs["base_token"], "--table-id", tid,
            "--as", fs.get("identity", "user"), "--limit", "200", "--offset", str(offset),
            "--format", "json",
        ]).get("data") or {}
        cols = d.get("fields") or []
        rows = d.get("data") or []
        rids = d.get("record_id_list") or []
        pos = {c: k for k, c in enumerate(cols)}
        for rid, row in zip(rids, rows):
            dates = [str(row[pos.get(k, -1)] if k in pos else "")[:10] for k in ("日期", "新增日期")]
            if day in dates:
                ids.append(rid)
        if not rows or len(rows) < 200:
            break
        offset += len(rows)
    deleted = 0
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        _run([
            "base", "+record-delete", "--base-token", fs["base_token"], "--table-id", tid,
            "--as", fs.get("identity", "user"), "--json", json.dumps({"record_id_list": chunk}),
            "--yes",
        ])
        deleted += len(chunk)
    out_rows = build_merged_t3_rows(events, entity_map, day, extra_items)
    _batch_create(cfg, "t3", out_rows)
    return {"ok": True, "deleted": deleted, "created": len(out_rows),
            "companies": len({r.get("企业名称") for r in out_rows if "有新增" in (r.get("今日状态") or [])})}


# ---------------- T6 数据源表 ----------------

def stat_to_t6(source: str, stat: dict, at: str, entities: int) -> dict:
    """单源单次采集 → T6 一行查询留痕。"""
    status = stat.get("status") or "ok"
    items = int(stat.get("items") or 0)
    err = str(stat.get("error") or "")
    rec = {
        "查询时间": _dt(at),
        "数据源": SOURCE_LABEL.get(source, source),
        "企业名称": f"{entities} 家（{source} 逐企业查询）",
        "来源层级": SOURCE_TIER.get(source, "人工核验"),
        "标签": "例行采集",
        "结论来源": "官方" if SOURCE_TIER.get(source, "").startswith("L1") else "商业共识",
        "备注": f"{SENTINEL_NOTE}｜status={status}",
    }
    if status == "failed":
        rec.update({
            "值/摘要": f"本轮未查成（0 条采集，不代表无风险）" + (f"；错误：{err}" if err else ""),
            "查询结果": "未查成",
            "最终采信": "否",
            "是否与官方一致": "无法比对",
        })
        # 风控状态指渠道反爬状态：能从错误文本判断才写，避免谎报「正常」
        for kw, label in (("验证码", "验证码"), ("滑块", "验证码"), ("429", "限频"),
                          ("限频", "限频"), ("封禁", "封禁"), ("拦截", "封禁")):
            if kw in err:
                rec["风控状态"] = label
                break
    elif items > 0:
        rec.update({
            "值/摘要": (
                f"采集 {items} 条，命中主体 {int(stat.get('matched') or 0)} 条，"
                f"新增事件 {int(stat.get('new_events') or 0)} 条"
            ),
            "查询结果": "有",
            "风控状态": "正常",
            "最终采信": "是",
            "是否与官方一致": "一致",
            "冲突类型": "无",
        })
    else:
        rec.update({
            "值/摘要": (
                f"采集 0 条（仅本次返回数量，不代表主体无风险），"
                f"命中主体 0 条，新增事件 0 条"
                + (f"；部分异常：{err}" if err else "")
            ),
            "查询结果": "无",
            "风控状态": "正常",
            "最终采信": "暂定",
            "是否与官方一致": "不适用",
            "冲突类型": "无",
        })
    return _clean(rec, T6_FIELDS)


# ---------------- 对外入口 ----------------

def unsynced_events(conn, limit: int = 200, table_id: str | None = None) -> list[dict]:
    """未同步到指定目标表的事件。同一事件可分别同步到 T2 和 T3。"""
    if table_id:
        rows = conn.execute(
            """SELECT e.* FROM events e
               LEFT JOIN feishu_sync f ON f.norm_key = e.norm_key AND f.table_name = ?
               WHERE f.norm_key IS NULL
               ORDER BY e.created_at ASC LIMIT ?""",
            (table_id, limit),
        ).fetchall()
    else:
        rows = conn.execute(
            """SELECT e.* FROM events e
               LEFT JOIN feishu_sync f ON f.norm_key = e.norm_key
               WHERE f.norm_key IS NULL
               ORDER BY e.created_at ASC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def _row_to_event(r: dict) -> dict:
    """events 表行 → 事件 dict（含 detail 反序列化）。"""
    ev = dict(r)
    try:
        ev["detail"] = json.loads(ev.get("detail_json") or "{}")
    except Exception:  # noqa: BLE001
        ev["detail"] = {}
    return ev


def _entity_map(conn) -> dict[str, dict]:
    out = {}
    for row in conn.execute("SELECT * FROM entities"):
        d = dict(row)
        out[d["name"]] = d
    return out


def fetch_t2_case_index(cfg: dict) -> dict[tuple[str, str, str], str]:
    """读取现网 T2 建立跨源去重索引：(企业名称, 事件二级短名, 案号/文号) -> record_id（仅案号非空项）。"""
    fs = cfg["feishu"]
    tid = (fs.get("tables") or {}).get("t2")
    if not tid:
        return {}
    idx: dict[tuple[str, str, str], str] = {}
    offset = 0
    while True:
        d = _run([
            "base", "+record-list",
            "--base-token", fs["base_token"],
            "--table-id", tid,
            "--as", fs.get("identity", "user"),
            "--limit", "200",
            "--offset", str(offset),
            "--json",
        ]).get("data") or {}
        cols = d.get("fields") or []
        rows = d.get("data") or []
        rids = d.get("record_id_list") or []
        pos = {c: k for k, c in enumerate(cols)}
        for k, row in enumerate(rows):
            rid = rids[k] if k < len(rids) else ""
            name = str(row[pos["企业名称"]] if "企业名称" in pos else "").strip()
            sub = str(row[pos["事件二级"]] if "事件二级" in pos else "").strip()
            pf = parse_factor(sub)
            sub_short = pf.short if pf else sub
            case_no = str(row[pos["案号/文号"]] if "案号/文号" in pos else "").strip()
            if rid and name and sub_short and case_no:
                idx.setdefault((name, sub_short, case_no), rid)
        if not d.get("has_more") or not rows:
            break
        offset += len(rows)
    return idx


def _unsynced_by_keys(conn, keys: list[str], table_id: str | None = None) -> list[dict]:
    """按指定 norm_key 集合查询未同步到目标表的事件（不受全局历史积压影响）。"""
    clean = [k for k in dict.fromkeys(keys) if k]
    out: list[dict] = []
    for i in range(0, len(clean), 400):
        chunk = clean[i:i + 400]
        marks = ",".join("?" for _ in chunk)
        if table_id:
            sql = f"""SELECT e.* FROM events e
                      LEFT JOIN feishu_sync f ON f.norm_key = e.norm_key AND f.table_name = ?
                      WHERE f.norm_key IS NULL AND e.norm_key IN ({marks})
                      ORDER BY e.created_at ASC"""
            params = [table_id, *chunk]
        else:
            sql = f"""SELECT e.* FROM events e
                      LEFT JOIN feishu_sync f ON f.norm_key = e.norm_key
                      WHERE f.norm_key IS NULL AND e.norm_key IN ({marks})
                      ORDER BY e.created_at ASC"""
            params = list(chunk)
        out.extend(dict(r) for r in conn.execute(sql, params).fetchall())
    return out


def sync_events(conn, cfg: dict, limit: int = 200, to: str = "t2", only_norm_keys=None) -> dict:
    """把未同步事件写入台账。

    to='t2'（默认）：写 T2 异常总表明细行（二级用短名；写前按案号与现网已有明细跨源去重）。
    to='t3'：写 T3 每日新增异常表（仅显式 --table t3 时使用；日常 T3 由 daily_diff.py 每日汇总维护）。
    only_norm_keys：可选，限定只同步本轮事件的 norm_key 集合（防止把历史积压未同步事件一次性刷进 T2）；
                    传空列表直接返回 0；None（默认）保持原有全局未同步扫描行为。
    """
    table = (cfg["feishu"].get("tables") or {}).get(to)
    if not table:
        raise LarkError(f"未配置 tables.{to}")

    if only_norm_keys is not None:
        key_list = list(only_norm_keys)
        if not key_list:
            return {"ok": True, "created": 0, "deduped": 0, "table": to}
        rows = _unsynced_by_keys(conn, key_list, table_id=table)[:limit] if limit else _unsynced_by_keys(conn, key_list, table_id=table)
    else:
        rows = unsynced_events(conn, limit, table_id=table)
    if not rows:
        return {"ok": True, "created": 0, "deduped": 0, "table": to}

    # T2 是「近一个月异常事件月集合」：超过保留期的事件不再写入 T2（历史仍在 SQLite）。
    if to == "t2":
        try:
            days = max(1, int(cfg.get("t2_retention_days", 30)))
            cutoff = (date.today() - timedelta(days=days)).isoformat()
            rows = [r for r in rows if not r.get("occur_date") or str(r.get("occur_date"))[:10] >= cutoff]
        except Exception:  # noqa: BLE001
            pass
    if not rows:
        return {"ok": True, "created": 0, "deduped": 0, "table": to}

    emap = _entity_map(conn)
    remote_idx: dict[tuple[str, str, str], str] = {}
    if to == "t2":
        try:
            remote_idx = fetch_t2_case_index(cfg)
        except LarkError:
            remote_idx = {}

    created = 0
    deduped = 0
    for i in range(0, len(rows), 100):
        chunk = [_row_to_event(r) for r in rows[i : i + 100]]
        to_create: list[tuple[dict, dict]] = []
        for ev in chunk:
            rec = event_to_t2(ev, emap.get(ev["entity_name"])) if to == "t2" else event_to_t3(ev, emap.get(ev["entity_name"]))
            if not rec:
                continue
            if to == "t2":
                key = (
                    str(rec.get("企业名称") or "").strip(),
                    str(rec.get("事件二级") or "").strip(),
                    str(rec.get("案号/文号") or "").strip(),
                )
                if key[2] and key in remote_idx:
                    conn.execute(
                        """INSERT OR REPLACE INTO feishu_sync(norm_key, record_id, table_name, synced_at)
                           VALUES(?,?,?,?)""",
                        (ev["norm_key"], remote_idx[key], table, now_iso()),
                    )
                    deduped += 1
                    continue
            to_create.append((ev, rec))
        conn.commit()
        if not to_create:
            continue
        recs = [r for _, r in to_create]
        ids = _batch_create(cfg, to, recs)
        for (ev, rec), rid in zip(to_create, ids):
            conn.execute(
                """INSERT OR REPLACE INTO feishu_sync(norm_key, record_id, table_name, synced_at)
                   VALUES(?,?,?,?)""",
                (ev["norm_key"], rid, table, now_iso()),
            )
            if to == "t2":
                key = (str(rec.get("企业名称") or "").strip(), str(rec.get("事件二级") or "").strip(),
                       str(rec.get("案号/文号") or "").strip())
                if key[2]:
                    remote_idx.setdefault(key, rid)
            created += 1
        conn.commit()
    return {"ok": True, "created": created, "deduped": deduped, "table": to}

def log_collect(conn, cfg: dict, run_id: str, stats: dict, started: str, ended: str,
                entities: int = 0) -> dict:
    """每次采集按源写 T6 查询留痕。"""
    recs = [stat_to_t6(name, s, ended, entities) for name, s in stats.items()]
    recs = [r for r in recs if r]
    if not recs:
        return {"ok": True, "created": 0}
    ids = _batch_create(cfg, "t6", recs)
    return {"ok": True, "created": len(ids)}


def send_report(cfg: dict, run_id: str, stats: dict, events: list[dict]) -> dict:
    """发一条运行摘要到指定用户；T7 未配置时跳过（不阻断主流程）。"""
    fs = cfg["feishu"]
    by_level: dict[str, int] = {}
    for e in events:
        by_level[e["level"]] = by_level.get(e["level"], 0) + 1
    lines = [
        f"合作主体风险监测 · 运行摘要（{run_id}）",
        f"主体 {cfg.get('_entities', '?')} 家｜本轮事件 {len(events)} 条"
        f"｜P0 {by_level.get('P0', 0)} / P1 {by_level.get('P1', 0)} / P2 {by_level.get('P2', 0)}",
    ]
    for name, s in stats.items():
        lines.append(
            f"- {SOURCE_LABEL.get(name, name)}：采集 {s.get('items', 0)}，"
            f"命中 {s.get('matched', 0)}，新增 {s.get('new_events', 0)}"
            + (f"，错误 {s.get('error')}" if s.get("error") else "")
        )
    for e in events[:5]:
        lines.append(f"· {e['level']} {e['entity_name']}｜{e['subcategory']}｜{e.get('occur_date')}")
    if fs.get("base_url"):
        lines.append(f"台账：{fs['base_url']}")
    text = "\n".join(lines)

    target_args = (["--chat-id", fs["report_chat_id"]] if fs.get("report_chat_id")
                   else ["--user-id", fs["report_user_id"]])
    d = _run(
        [
            "im", "+messages-send",
            *target_args,
            "--as", fs.get("identity", "user"),
            "--text", text,
        ]
    )
    msg_id = (d.get("data") or {}).get("message_id", "")

    t7 = (fs.get("tables") or {}).get("t7")
    if not t7:
        return {"message_id": msg_id, "text": text, "t7": "skipped: 未配置 tables.t7"}

    rec = {
        "日期": _dt(now_iso()),
        "推送类型": "每日汇总",
        "群/接收人": fs.get("report_chat_id") or fs.get("report_user_id", ""),
        "P0": by_level.get("P0", 0),
        "P1": by_level.get("P1", 0),
        "P2": by_level.get("P2", 0),
        "P3": by_level.get("P3", 0),
        "涉及主体数": len({e["entity_name"] for e in events}),
        "发送状态": "成功",
        "消息ID": msg_id,
        "备注": run_id,
    }
    try:
        _batch_create(cfg, "t7", [rec])
    except LarkError as e:
        return {"message_id": msg_id, "text": text, "t7": f"failed: {e}"}
    return {"message_id": msg_id, "text": text, "t7": "ok"}
