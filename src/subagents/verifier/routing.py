# -*- coding: utf-8 -*-
"""35 因子 × 数据源角色路由矩阵（主源 / 交叉源 / 触发式补采源）。

角色含义：
- primary：每日固定采集，负责发现“有没有变化”，产出计数/快照/官方公告；
- cross  ：低频轮转或按需核验，负责确认主源变化、发现主源漏报或滞后；
- trigger：只有在主源变化、交叉源冲突或出现新事件时才去拉明细的源。

矩阵是默认值，可由 runtime 配置 `routing` 字段按因子覆盖：
    "routing": {"24": {"cross": ["aiqicha", "manual_gsxt"]}}
"""
from __future__ import annotations

from copy import deepcopy

from ..normalizer.factors import FACTORS

ROLE_PRIMARY = "primary"
ROLE_CROSS = "cross"
ROLE_TRIGGER = "trigger"
ROLES = (ROLE_PRIMARY, ROLE_CROSS, ROLE_TRIGGER)

# 数据源显示名（与日志/任务 detail 中的 source key 对应）
SOURCE_LABELS = {
    "tyc": "天眼查",
    "tyc_basic": "天眼查基础信息",
    "tyc_detail": "天眼查司法明细",
    "aiqicha": "爱企查",
    "aiqicha_detail": "爱企查明细接口",
    "pccz": "破产网",
    "rmfygg": "人民法院公告网",
    "qixin": "启信宝",
    "qcc": "企查查",
    "manual_zxgk": "执行信息公开网（人工）",
    "manual_credit": "信用中国（人工）",
    "manual_gsxt": "国家企业信用信息公示系统（人工）",
    "manual_wenshu": "裁判文书网（人工）",
    "manual_zhongdeng": "中登网（人工）",
    "shcpe": "上海票据交易所",
    "manual_other": "人工核验",
}

# code -> {primary, cross, trigger}
# 说明：
# - 01–10 工商变更以爱企查快照为主，天眼查基础信息做 3 天轮转交叉；
# - 17–25 诉讼/执行为天眼查计数为主，法院公告网/爱企查/启信宝/人工执行网交叉；
# - 26/27 破产以破产网公开案件库为主，法院公告网 + 天眼查计数交叉；
# - 33–35 暂无自动源，只能人工核验；
# - 29–32 仅计数层，明细触发源有限。
_ROUTES: dict[str, dict[str, list[str]]] = {
    "01": {"primary": ["aiqicha"], "cross": ["tyc_basic"], "trigger": ["aiqicha_detail", "tyc_basic"]},
    "02": {"primary": ["aiqicha"], "cross": ["tyc_basic"], "trigger": ["aiqicha_detail", "tyc_basic"]},
    "03": {"primary": ["aiqicha"], "cross": ["tyc_basic"], "trigger": ["aiqicha_detail", "tyc_basic"]},
    "04": {"primary": ["aiqicha"], "cross": ["tyc_basic"], "trigger": ["aiqicha_detail", "tyc_basic"]},
    "05": {"primary": ["aiqicha"], "cross": ["tyc_basic"], "trigger": ["aiqicha_detail", "tyc_basic"]},
    "06": {"primary": ["aiqicha"], "cross": ["tyc_basic"], "trigger": ["aiqicha_detail", "tyc_basic"]},
    "07": {"primary": ["aiqicha"], "cross": ["tyc_basic"], "trigger": ["aiqicha_detail", "tyc_basic"]},
    "08": {"primary": ["aiqicha"], "cross": ["tyc_basic"], "trigger": ["aiqicha_detail", "tyc_basic"]},
    "09": {"primary": ["aiqicha"], "cross": ["tyc_basic"], "trigger": ["aiqicha_detail", "tyc_basic"]},
    "10": {"primary": ["aiqicha", "tyc_basic"], "cross": ["tyc"], "trigger": ["aiqicha_detail", "tyc_basic"]},
    "11": {"primary": ["tyc"], "cross": ["aiqicha", "qixin"], "trigger": ["tyc_detail", "aiqicha_detail"]},
    "12": {"primary": ["tyc"], "cross": ["qixin", "qcc"], "trigger": ["tyc_detail"]},
    "13": {"primary": ["tyc"], "cross": ["qixin", "qcc"], "trigger": ["tyc_detail"]},
    "14": {"primary": ["tyc"], "cross": ["qixin", "qcc"], "trigger": ["tyc_detail"]},
    "15": {"primary": ["tyc"], "cross": ["qixin"], "trigger": ["tyc_detail"]},
    "16": {"primary": ["tyc"], "cross": ["aiqicha"], "trigger": ["tyc_detail"]},
    "17": {"primary": ["tyc"], "cross": ["rmfygg", "aiqicha", "qixin"], "trigger": ["tyc_detail", "rmfygg", "aiqicha_detail"]},
    "18": {"primary": ["tyc"], "cross": ["rmfygg", "aiqicha", "qixin"], "trigger": ["tyc_detail", "rmfygg", "aiqicha_detail"]},
    "19": {"primary": ["tyc"], "cross": ["rmfygg", "qixin"], "trigger": ["tyc_detail", "rmfygg"]},
    "20": {"primary": ["tyc"], "cross": ["aiqicha", "rmfygg", "manual_zxgk", "manual_credit"], "trigger": ["tyc_detail", "rmfygg", "manual_zxgk"]},
    "21": {"primary": ["tyc"], "cross": ["aiqicha", "manual_zxgk", "manual_credit", "qixin"], "trigger": ["tyc_detail", "manual_zxgk"]},
    "22": {"primary": ["tyc"], "cross": ["aiqicha", "manual_zxgk", "qixin"], "trigger": ["tyc_detail", "manual_zxgk"]},
    "23": {"primary": ["tyc"], "cross": ["aiqicha", "manual_zxgk", "qixin"], "trigger": ["tyc_detail", "manual_zxgk"]},
    "24": {"primary": ["tyc"], "cross": ["aiqicha", "manual_gsxt", "qixin"], "trigger": ["tyc_detail", "aiqicha_detail", "manual_gsxt"]},
    "25": {"primary": ["tyc"], "cross": ["rmfygg", "qixin"], "trigger": ["tyc_detail", "rmfygg"]},
    "26": {"primary": ["pccz"], "cross": ["aiqicha", "rmfygg", "tyc"], "trigger": ["pccz", "rmfygg", "tyc_detail"]},
    "27": {"primary": ["pccz"], "cross": ["aiqicha", "rmfygg", "tyc"], "trigger": ["pccz", "rmfygg", "tyc_detail"]},
    "28": {"primary": ["tyc"], "cross": ["aiqicha", "manual_gsxt", "qixin"], "trigger": ["tyc_detail", "aiqicha_detail"]},
    "29": {"primary": ["tyc"], "cross": ["qixin"], "trigger": ["tyc_detail"]},
    "30": {"primary": ["tyc"], "cross": ["qixin"], "trigger": ["tyc_detail"]},
    "31": {"primary": ["tyc"], "cross": ["qixin"], "trigger": ["tyc_detail"]},
    "32": {"primary": ["tyc"], "cross": ["aiqicha"], "trigger": ["tyc_detail"]},
    "33": {"primary": ["manual_other"], "cross": [], "trigger": ["manual_other"]},
    "34": {"primary": ["shcpe"], "cross": ["manual_other"], "trigger": ["shcpe"]},
    "35": {"primary": ["manual_other"], "cross": [], "trigger": ["manual_other"]},
}

# 因子严重度/层级取 FACTORS 默认级别；用于按层级决定核验强度
TIER_SOURCES = {
    "P0": {"min_cross": 2, "require_human_if_conflict": True},
    "P1": {"min_cross": 1, "require_human_if_conflict": True},
    "P2": {"min_cross": 1, "require_human_if_conflict": False},
}


def _code(code: str) -> str:
    c = str(code or "").strip().upper().lstrip("L")
    if len(c) == 1:
        c = c.zfill(2)
    return c


def normalize_code(code: str) -> str:
    c = _code(code)
    if c not in FACTORS:
        raise ValueError(f"未知因子编号: {code}")
    return c


def default_routes() -> dict[str, dict]:
    """返回 35 因子的完整路由（含因子名/层级），每次深拷贝防外部修改。"""
    out: dict[str, dict] = {}
    for code in sorted(FACTORS):
        r = deepcopy(_ROUTES.get(code) or {"primary": [], "cross": [], "trigger": []})
        f = FACTORS[code]
        out[code] = {
            "code": code,
            "id": f.id,
            "name": f.name,
            "tier": f.level,
            **r,
        }
    return out


def merged_routes(cfg: dict | None = None) -> dict[str, dict]:
    """合并 runtime 配置里的 routing 覆盖（只允许覆盖 primary/cross/trigger）。"""
    routes = default_routes()
    overrides = (cfg or {}).get("routing") or {}
    for raw_code, ov in overrides.items():
        try:
            code = normalize_code(raw_code)
        except ValueError:
            continue
        if not isinstance(ov, dict):
            continue
        for role in ROLES:
            if role in ov and isinstance(ov[role], list):
                routes[code][role] = [str(x) for x in ov[role]]
    return routes


def route_for(code: str, cfg: dict | None = None) -> dict:
    return merged_routes(cfg)[normalize_code(code)]


def sources_for(code: str, role: str, cfg: dict | None = None) -> list[str]:
    if role not in ROLES:
        raise ValueError(f"未知角色: {role}")
    return list(route_for(code, cfg).get(role) or [])


def validate_routes(routes: dict[str, dict] | None = None) -> list[str]:
    """返回路由完整性问题列表；空列表表示通过。"""
    routes = routes or default_routes()
    problems: list[str] = []
    for code in sorted(FACTORS):
        r = routes.get(code)
        if not r:
            problems.append(f"{code}: 缺少路由")
            continue
        for role in ROLES:
            if not isinstance(r.get(role), list):
                problems.append(f"{code}: {role} 不是列表")
        if not r.get("primary") and not r.get("trigger"):
            problems.append(f"{code}: 无主源且无触发源")
    return problems


def matrix_rows(cfg: dict | None = None) -> list[dict]:
    """给文档/CLI 展示用的扁平行。"""
    rows = []
    for code, r in merged_routes(cfg).items():
        rows.append({
            "code": code,
            "name": r["name"],
            "tier": r["tier"],
            "primary": r["primary"],
            "cross": r["cross"],
            "trigger": r["trigger"],
        })
    return rows


# 导入时即校验默认矩阵，防止漏配因子
assert not validate_routes(), f"路由矩阵不完整: {validate_routes()}"
