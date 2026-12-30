# -*- coding: utf-8 -*-
"""登记子 Agent 的研判层：事件摘要 / 对我方影响 / 建议动作。

默认走确定性规则（35 因子标准话术），不编造金额/案号/责任人；
若 runtime 配置了 OpenAI 兼容的 llm 服务且 enabled=true，则在规则结果基础上做润色/摘要，
失败或未配置时自动回退规则结果，不影响登记。
"""
from __future__ import annotations

import json
import os
import urllib.request

from ..normalizer.factors import default_impact_action, parse_factor

VALID_LEVELS = ("P0", "P1", "P2", "P3")


def _join(v) -> str:
    if isinstance(v, list):
        return "、".join(str(x) for x in v if x not in (None, ""))
    return "" if v is None else str(v)


def _latest(ev: dict, window_days: int = 7) -> str:
    """最新公开判定：来源显式字段优先；否则按事件日期相对最近窗口判断。"""
    extra = ((ev.get("detail") or {}).get("extra") or {}) if isinstance(ev.get("detail"), dict) else {}
    v = str(extra.get("is_latest") or "").strip()
    if v in ("是", "否", "待核"):
        return v
    d = str(ev.get("occur_date") or "")[:10]
    if not d:
        return "待核"
    try:
        from datetime import date, timedelta
        cutoff = (date.today() - timedelta(days=max(0, int(window_days)))).isoformat()
        return "是" if d >= cutoff else "否"
    except Exception:  # noqa: BLE001
        return "待核"


def rule_based(ev: dict, cfg: dict | None = None) -> dict:
    sub = ev.get("subcategory") or ""
    f = parse_factor(sub)
    title = (ev.get("title") or "").strip()
    if f is not None:
        impact, action = default_impact_action(f.code)
        extra = ((ev.get("detail") or {}).get("extra") or {}) if isinstance(ev.get("detail"), dict) else {}
        plaintiff = extra.get("plaintiff") or extra.get("applicant") or _join(extra.get("applicants"))
        defendant = extra.get("defendant") or extra.get("respondent") or _join(extra.get("respondents"))
        target = extra.get("execution_target") or extra.get("target_amount") or ""
        asset = extra.get("asset") or extra.get("asset_desc") or extra.get("标的物") or ""
        persons = extra.get("related_persons") or extra.get("persons") or extra.get("legal_person") or ""
        amount = ev.get("amount") if ev.get("amount") is not None else extra.get("amount")
        latest = _latest(ev, int((cfg or {}).get("latest_public_days", 7)))
        parts = [f.short]
        if plaintiff:
            parts.append(f"原告/申请人：{plaintiff}")
        if defendant:
            parts.append(f"被告/被申请人：{defendant}")
        if target:
            parts.append(f"执行标的：{target}")
        if amount not in (None, ""):
            parts.append(f"涉及金额：{amount}")
        if asset:
            parts.append(f"涉及资产：{asset}")
        if persons:
            parts.append(f"涉及人员：{persons}")
        if ev.get("case_no"):
            parts.append(f"案号：{ev['case_no']}")
        if ev.get("court"):
            parts.append(f"法院：{ev['court']}")
        # 有结构化当事人/标的时优先输出结构化摘要；否则保留原始标题
        summary = "；".join(parts) if (plaintiff or defendant or target or amount not in (None, "") or persons) else (title or f.short)
        if len(summary) > 180:
            summary = summary[:180] + "…"
        return {"summary": summary, "impact": impact, "action": action, "factor_code": f.code,
                "factor_name": f.name, "engine": "rule", "amount": amount,
                "is_latest": latest, "related_persons": persons, "asset": asset,
                "plaintiff": plaintiff, "defendant": defendant, "execution_target": target}
    summary = title or sub or "未分类事件"
    extra = ((ev.get("detail") or {}).get("extra") or {}) if isinstance(ev.get("detail"), dict) else {}
    return {
        "summary": summary[:180],
        "impact": "新增事项，需核实具体金额、相对方及对我方债权/担保/项目的影响",
        "action": "核实事件明细并评估对我方债权/担保/项目的影响",
        "factor_code": "", "factor_name": sub, "engine": "rule",
        "amount": ev.get("amount") if ev.get("amount") is not None else extra.get("amount"),
        "is_latest": _latest(ev), "related_persons": extra.get("related_persons") or "",
        "asset": extra.get("asset") or "", "plaintiff": extra.get("plaintiff") or "",
        "defendant": extra.get("defendant") or "", "execution_target": extra.get("execution_target") or "",
    }


def llm_enrich(ev: dict, base: dict, cfg: dict | None) -> dict:
    """可选的 OpenAI 兼容 chat/completions 调用；未配置/失败返回 base。"""
    llm = (cfg or {}).get("llm") or {}
    if not llm.get("enabled"):
        return base
    key = os.environ.get(str(llm.get("api_key_env") or "LLM_API_KEY")) or llm.get("api_key") or ""
    base_url = str(llm.get("base_url") or "").rstrip("/")
    model = str(llm.get("model") or "")
    if not key or not base_url or not model:
        return base
    prompt = (
        "你是不良资产风险监测研判助手。根据以下事件输出严格 JSON："
        '{"summary":"不超过80字的事件摘要","impact":"对我方债权/担保/项目的影响，条件式表述",'
        '"action":"建议核实动作"}。不要编造金额、案号或责任人；不确定就写待核。\n'
        f"企业：{ev.get('entity_name', '')}\n"
        f"因子：{base.get('factor_name', '')}\n"
        f"严重度：{ev.get('level', '')}\n"
        f"事件日期：{ev.get('occur_date', '')}\n"
        f"原文标题/摘要：{ev.get('title', '')}\n"
        f"案号：{ev.get('case_no', '')}\n法院：{ev.get('court', '')}\n"
    )
    body = json.dumps({
        "model": model,
        "temperature": 0.1,
        "messages": [{"role": "user", "content": prompt}],
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url}/chat/completions", data=body,
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=float(llm.get("timeout_sec") or 30)) as r:
            data = json.loads(r.read().decode("utf-8"))
        content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        i, j = content.find("{"), content.rfind("}")
        if i < 0 or j <= i:
            return base
        got = json.loads(content[i:j + 1])
        out = dict(base)
        for k in ("summary", "impact", "action"):
            if isinstance(got.get(k), str) and got[k].strip():
                out[k] = got[k].strip()[:400]
        out["engine"] = f"llm:{model}"
        return out
    except Exception:  # noqa: BLE001  研判失败不阻断登记
        return base


def analyze_event(ev: dict, ent: dict | None = None, cfg: dict | None = None) -> dict:
    """返回 {summary, impact, action, factor_code, factor_name, engine}。"""
    base = rule_based(ev, cfg)
    if not ev.get("level") or ev.get("level") not in VALID_LEVELS:
        f = parse_factor(ev.get("subcategory") or "")
        ev["level"] = f.level if f else (base.get("level") or "P2")
    return llm_enrich(ev, base, cfg)
