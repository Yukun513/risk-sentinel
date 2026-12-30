# -*- coding: utf-8 -*-
"""因子采集策略：按「值形态」决定是否需要第二层下钻，按「获取成本」决定怎么抓。

与既有模块的关系：
- 因子定义（名称/分类/默认等级/影响/动作）唯一来源仍是 `normalizer/factors.py`；
- 主源/交叉源/触发源矩阵唯一来源仍是 `verifier/routing.py`，本模块只读不写；
- 本模块只补采集侧需要、而上面两处没有的两件事：值形态、获取成本。

## 为什么按「值形态」而不是按「采集能力」分类

「要不要抓明细」是因子的**固有属性**，与今天有没有适配器无关。
一个因子今天采不到，不代表它本质上不需要明细；反过来，能采到计数也不代表
计数背后有可下钻的条目。混用两种口径会让分类随适配器增删而漂移。

## 四种值形态（KIND_*）——决定「是否需要第二层」

| 形态 | 含义 | 第二层是否必需 | 为什么 |
|---|---|---|---|
| scalar | 标量字段（名称/地址/资本/法代/状态） | **不需要** | 变动前后值即完整信息，「张三 → 李四」已说明一切，再回源只会拿回同一个值 |
| roster | 名单（股东/董监高/对外投资） | **不需要** | 前后两份名单 diff 即可得出「谁进谁出」，信息量比平台明细页更完整 |
| records | 条目流（处罚/欠税/诉讼/执行/抵押…） | **需要** | 计数只告诉你「多了 2 条」，金额/法院/原告/被告/标的必须逐条回源取 |
| signal | 单条外部信号（破产案件/债券违约/评级下调） | **需要** | 信号本身就是一条记录，需取案号、管理人、违约规模、评级理由等原文 |

## 四种获取成本（COST_*）——决定「怎么抓」

| 成本 | 含义 |
|---|---|
| inline | 第一层响应里已顺带返回，零额外请求 |
| reuse  | 复用已有 HTTP 接口（爱企查 /details/*、法院公告网、破产网） |
| browser | 需复用浏览器登录态（天眼查 playwright + CDP） |
| none   | 当前无自动源，只能人工 |

`needs_external_fetch()` = 形态需要下钻 且 成本不是 inline —— 两个条件独立成立才发起外查。
"""
from __future__ import annotations

from ..normalizer.factors import FACTORS
from ..verifier import routing as rt

# ---------------------------------------------------------------- 值形态

KIND_SCALAR = "scalar"
KIND_ROSTER = "roster"
KIND_RECORDS = "records"
KIND_SIGNAL = "signal"
KIND_COUNT = "count"

# 形态 → 第二层是否必需。这张表是「判断标准」本身，新增因子必须在此归类。
KIND_NEEDS_DETAIL: dict[str, bool] = {
    KIND_SCALAR: False,
    KIND_ROSTER: False,
    KIND_RECORDS: True,
    KIND_SIGNAL: True,
    KIND_COUNT: False,   # 只有平台计数，无条目可下钻，也不值得下钻
}

# ---------------------------------------------------------------- 获取成本

COST_INLINE = "inline"
COST_REUSE = "reuse"
COST_BROWSER = "browser"
COST_NONE = "none"

# 当前主流水线**已实际接入**的因子集合。
#
# 与 fetch_cost 的区别（关键，别混用）：
#   fetch_cost    = 该因子「理论上」有没有可用的抓取通道（能力）；
#   WIRED_CODES   = 该通道「现在」是否已接进采集器（现状）。
# 只有已接入的因子才会在第一层产生数值；未接入的按「无源」处理，
# 否则会被记成 failed（取数失败），污染失败率并误导排查方向。
#
# 后续把 tyc_adapter 等落地后，只需往这里加编号，无需改动分类逻辑。
_WIRED = frozenset({
    # aiqicha 工商快照 / 明细接口（当前生产在用）
    "01", "02", "03", "04", "05", "06", "07", "08", "09", "10",
    "11", "17", "18", "24", "28", "32",
    # 爱企查免费接口补的 4 个空因子（2026-12-30 接入）：
    #   12 严重违法失信 /detail/illegalAjax、14 欠税公告 /c/overduetaxsAjax、
    #   16 抽查检查 /c/randominspectionAjax + /c/doublecheckupAjax（计数与明细均有）、
    #   13 行政处罚 /details/penaltiesAjax 仅给 tabs 计数（明细被登录配额墙拦截，KIND_COUNT）。
    "12", "13", "14", "16",
    # rmfygg 法院公告网 / pccz 破产网（当前生产在用）
    "19", "20", "25", "26", "27",
    # tyc_adapter：天眼查明细页，parse_tables 已有对应表头分支的 5 个因子。
    # 注意只加「解析器真的能出条」的，15/29/30/31 虽有页面但无解析分支；
    # 16 曾错配「询价评估」表（2026-12-30 撤映射），现已改由爱企查接口供给，
    # 不再走天眼查。其余无解析分支的加了会让队列堆满取不到明细的空任务（见 TYC_NO_PARSER）。
    "21", "22", "23",
    # 12/14 仍以天眼查为回退源（见 DETAIL_SOURCE_CHAIN），主源已是爱企查。
    # shcpe 上海票据交易所《信用信息未披露名单》（月频官方名单，2026-12-30 接入）。
    "34",
})

# 有天眼查页面、但 parse_tables 尚无对应表头分支的因子。
# 按决策不接采集：队列照常产生（说明确实有增量），明细标「待补」。
# 这批是后续补解析的待办清单，不应被误认为「无风险」。
# 13 保留在此：天眼查无解析分支、爱企查明细也被配额墙拦住，两层都取不到明细；
# 计数已由爱企查 tabs 计数补进第一层，值形态改 KIND_COUNT，不发起外查。
TYC_NO_PARSER = frozenset({"13", "15", "29", "30", "31"})

# ---------------------------------------------------------------- 因子归类

# 每个因子：(值形态, 第一层 value_mode, 获取成本, 明细来源, 归类依据)
# value_mode: num=平台计数 / text=文本快照 / set=名单快照 / none=无值
#
# 「依据」一列是给人看的判断理由，改动归类时必须同步改这里，防止后人无据可查。
_FACTOR_SPEC: dict[str, tuple[str, str, str, str, str]] = {
    # ---- 标量字段：前后值即全部信息，第二层纯属浪费 ----
    "01": (KIND_SCALAR, "text", COST_INLINE, "self", "企业名称，新旧名称对比即完整明细"),
    "02": (KIND_SCALAR, "text", COST_INLINE, "self", "注册地址，新旧地址对比即完整明细"),
    "03": (KIND_SCALAR, "text", COST_INLINE, "self", "经营范围，新旧范围对比即完整明细"),
    "04": (KIND_SCALAR, "text", COST_INLINE, "self", "注册资本，新旧金额对比即完整明细"),
    "05": (KIND_SCALAR, "text", COST_INLINE, "self", "实缴资本，新旧金额对比即完整明细"),
    "06": (KIND_SCALAR, "text", COST_INLINE, "self", "法定代表人，新旧姓名对比即完整明细"),
    "09": (KIND_SCALAR, "text", COST_INLINE, "self", "实控人，新旧姓名对比即完整明细"),
    "10": (KIND_SCALAR, "text", COST_INLINE, "self", "经营状态，如「开业→注销」，本身即结论"),
    # ---- 名单型：前后名单 diff 即得增删，比平台明细页更全 ----
    "07": (KIND_ROSTER, "roster", COST_INLINE, "self", "董监高名单，diff 得新增/退出人员及职务"),
    "08": (KIND_ROSTER, "roster", COST_INLINE, "self", "股东名单，diff 得新进/退出股东及持股"),
    # ---- 仅计数型：有值但不下钻（性价比判定，见下方说明） ----
    "32": (KIND_RECORDS, "num", COST_REUSE, "tyc_invest",
           "对外投资：计数由爱企查/商业页提供；增量时通过天眼查 /sinvest 页面补被投资企业、"
           "持股比例、认缴出资额、成立日期、状态等明细"),
    # ---- 条目流：必须逐条回源取金额/法院/原告/被告/标的 ----
    "11": (KIND_RECORDS, "num", COST_REUSE, "aiqicha_detail",
           "经营异常：需列入原因、决定机关、列入/移出日期"),
    "12": (KIND_RECORDS, "num", COST_REUSE, "aiqicha_detail",
           "严重违法失信：需列入原因、列入机关、移出日期；"
           "爱企查 /detail/illegalAjax 免费接口给计数+明细（天眼查回退）"),
    "13": (KIND_COUNT, "num", COST_REUSE, "",
           "行政处罚：爱企查 /details/penaltiesAjax 仅给 tabs 条数（含历史行政处罚），"
           "明细被登录配额墙(limitForward)拦截，无可下钻条目"),
    "14": (KIND_RECORDS, "num", COST_REUSE, "aiqicha_detail",
           "欠税公告：需税种、欠税余额、发布机关；"
           "爱企查 /c/overduetaxsAjax 免费接口给计数+明细（天眼查回退）"),
    "15": (KIND_RECORDS, "num", COST_BROWSER, "tyc_detail",
           "欠薪劳动争议：需案由、仲裁机构、涉案金额"),
    "16": (KIND_RECORDS, "num", COST_REUSE, "aiqicha_detail",
           "抽查检查：爱企查 /c/randominspectionAjax（抽查检查）+ "
           "/c/doublecheckupAjax（双随机抽检，检查结果在详情页）；"
           "天眼查无抽查检查表头分支，2026-12-30 撤询价评估错配映射"),
    "17": (KIND_RECORDS, "num", COST_REUSE, "aiqicha_detail",
           "立案信息：需案号、法院、原告、被告"),
    "18": (KIND_RECORDS, "num", COST_REUSE, "aiqicha_detail",
           "开庭公告：需案号、法院、开庭时间、案由"),
    "19": (KIND_RECORDS, "num", COST_REUSE, "rmfygg",
           "裁判文书：需案号、法院、当事人、判项金额"),
    "20": (KIND_RECORDS, "num", COST_REUSE, "rmfygg",
           "被执行人：需执行标的、立案法院、执行案号"),
    "21": (KIND_RECORDS, "num", COST_BROWSER, "tyc",
           "失信被执行人：需失信情形、执行依据、履行情况"),
    "22": (KIND_RECORDS, "num", COST_BROWSER, "tyc",
           "限制高消费：需限高令文号、关联案件、申请执行人"),
    "23": (KIND_RECORDS, "num", COST_BROWSER, "tyc",
           "终本案件：需未执行到位金额、终本裁定日期"),
    "24": (KIND_RECORDS, "num", COST_REUSE, "aiqicha_detail",
           "股权冻结：需被冻结股权数额、冻结期限、执行法院"),
    "25": (KIND_RECORDS, "num", COST_REUSE, "rmfygg",
           "司法拍卖：需拍卖标的、评估价、拍卖阶段"),
    "28": (KIND_RECORDS, "num", COST_REUSE, "aiqicha_detail",
           "股权出质：需出质人、质权人、出质数额、状态"),
    "29": (KIND_RECORDS, "num", COST_BROWSER, "tyc_detail",
           "动产抵押：需抵押物清单、被担保债权额、抵押权人"),
    "30": (KIND_RECORDS, "num", COST_BROWSER, "tyc_detail",
           "不动产抵押：需不动产坐落、抵押顺位、被担保债权额"),
    "31": (KIND_RECORDS, "num", COST_BROWSER, "tyc_detail",
           "对外担保：需被担保方、担保方式、担保金额"),
    # ---- 单条信号：本身就是一条记录，必取原文 ----
    "26": (KIND_SIGNAL, "num", COST_REUSE, "pccz",
           "破产申请：案件本身即明细，需申请人、案号、审查法院"),
    "27": (KIND_SIGNAL, "num", COST_REUSE, "pccz",
           "破产受理：需管理人、债权申报截止日、程序阶段"),
    "33": (KIND_SIGNAL, "num", COST_NONE, "",
           "债券违约：需违约债券代码、规模、兑付进展；当前无自动源"),
    "34": (KIND_SIGNAL, "num", COST_REUSE, "shcpe",
           "商票逾期：票交所《信用信息未披露名单》（月频官方名单，2026-02 起替代原逾期/"
           "持续逾期名单）全量下载后按统一社会信用代码匹配；口径为未披露名单，非逐张逾期明细"),
    "35": (KIND_SIGNAL, "num", COST_NONE, "",
           "评级下调：需评级机构、下调前后等级、报告理由；当前无自动源"),
}

# 完整性自检：35 个因子一个都不能漏归类
_missing = sorted(set(FACTORS) - set(_FACTOR_SPEC))
assert not _missing, f"以下因子缺少值形态归类，必须在 _FACTOR_SPEC 中补齐：{_missing}"

# 派生索引（供运行时快速查表）
_DETAIL_KIND: dict[str, str] = {c: v[0] for c, v in _FACTOR_SPEC.items()}
_COST: dict[str, str] = {c: v[2] for c, v in _FACTOR_SPEC.items()}
_DETAIL_SOURCE: dict[str, str] = {c: v[3] for c, v in _FACTOR_SPEC.items() if v[3]}
_RATIONALE: dict[str, str] = {c: v[4] for c, v in _FACTOR_SPEC.items()}

# value_mode 表示「第一层能否真正取到值」，不能与获取成本脱节：
# 成本为 none（无任何自动源）的因子，第一层必然取不到数，必须标 none，
# 否则会被误判成「有源但取数失败」，在 T1 侧留下错误的失败计数。
# 因此由成本 + 形态推导，而不是在 _FACTOR_SPEC 里手工重复一遍（易漏改）。
_VALUE_MODE: dict[str, str] = {
    c: ("none" if _COST[c] == COST_NONE else spec[1])
    for c, spec in _FACTOR_SPEC.items()
}

# ------------------------------------------------- 「第一层能否取到值」的正确定义
#
# 一个因子「已接入」不等于「第一层能取到值」，这是两个维度：
#   * 11/17/24/28 这类：爱企查快照/接口直接给计数 → 第一层有值；
#   * 12/21/22 这类：天眼查只给「明细列表」，计数也得数完列表才知道，
#     第一层没有现成数字可用 → 第一层无值，价值全在第二层。
# 若把它们混进 COLLECTIBLE_CODES，第一层会去取数、取不到、记 failed，
# 失败率凭空翻倍（实测 +186 = 6×31），排查方向也会被带偏。
#
# 所以判据取「是否登记了第一层采集器」（下方 _COLLECTOR），
# 而不是「是否已接入某个通道」。

# 成本为 browser（有通道、未接入）的因子：这是「待办」，不是「失败」。
COST_BROWSER_CODES: frozenset[str] = frozenset(
    c for c, v in _COST.items() if v == COST_BROWSER
)

# 有通道但尚未接进管线：待接入。
PENDING_WIRING_CODES: frozenset[str] = frozenset(
    c for c in COST_BROWSER_CODES if c not in _WIRED
)

# 确实没有任何自动源，只能人工：不进队列、不记失败。
NO_SOURCE_CODES: frozenset[str] = frozenset(
    c for c in FACTORS if _COST[c] == COST_NONE
)

# 因子 → 采集器 key（第一层）。
# 注意：只有「第一层能直接取到数值」的因子才登记在这里。
# 官网源 rmfygg / pccz（19/20/25/26/27）没有第一层计数接口——它们只产出
# 事件明细（写 events / 第二层），快照层从 aiqicha 上游读不到这些值。
# 早先曾把 19/20/25/26/27 登记在此，导致快照层每轮把它们记成 failed
# （31 家 × 5 因子 = 155 条/轮），失败率被永久刷高、真实故障被淹没。
# 现统一按「第二层专属」处理：第一层记 no_source + 说明，计数由第二层回填。
_COLLECTOR: dict[str, str] = {
    **{c: "aiqicha" for c in ("01", "02", "03", "04", "05", "06", "07", "08", "09", "10",
                              "11", "12", "13", "14", "16", "17", "18", "24", "28", "32")},
    # 票交所月频名单：第一层读本地已匹配结果（shcpe_entity_hit）给 0/1，
    # 网络刷新由月频任务（shcpe_adapter.refresh_monthly）负责，不在每日快照里抓。
    "34": "shcpe",
}

# 第一层能真正取到值的因子 = 登记了第一层采集器 且 该来源确实给数。
# 21/22/23 虽已接入 tyc_adapter，但天眼查只给明细列表、不给计数，
# 故不在 _COLLECTOR 里，也就不进此集合——第一层对它们如实记 no_source，
# 由第二层在计数变化时取明细补上。
COLLECTIBLE_CODES: frozenset[str] = frozenset(
    c for c, m in _VALUE_MODE.items() if m != "none" and c in _COLLECTOR
)

# 一致性自检：三组必须互斥且并集为全集 35。
# 「有值」= 第一层有采集器；「待接入」= 有通道没接入；「无源」= 什么都没有。
# 注意第 4 类：已接入但第一层无值（tyc 的 21/22/23），它们既不在有值组，
# 也不在待接入组（因为已接入），必须单列，否则并集会缺这 3 个。
L2_ONLY_CODES: frozenset[str] = frozenset(
    c for c in _WIRED if c not in COLLECTIBLE_CODES and _COST[c] != COST_NONE
)
assert (COLLECTIBLE_CODES | PENDING_WIRING_CODES | NO_SOURCE_CODES
        | L2_ONLY_CODES) == set(FACTORS), (
    f"因子分组不闭合，缺：{sorted(set(FACTORS) - (COLLECTIBLE_CODES | PENDING_WIRING_CODES | NO_SOURCE_CODES | L2_ONLY_CODES))}"
)
assert not (COLLECTIBLE_CODES & PENDING_WIRING_CODES), "同一因子不能既已接入又待接入"
assert not (COLLECTIBLE_CODES & NO_SOURCE_CODES), "同一因子不能既有源又无源"


# ---------------------------------------------------------------- 明细来源优先级
#
# 口径（老大 2026-12-30 定）：**有官网的优先查官网，官网取不到才用商业源，
# 都取不到的写「待核」**，绝不编造。
#
# 现状盘点（实测，非推测）：
#   * 可无人值守自动访问的官方源：rmfygg（人民法院公告网）、
#     pccz（全国企业破产重整案件信息网）。
#   * 执行信息公开网 zxgk.court.gov.cn 能打开（200），但查询接口强制图形
#     验证码（`pCode == ""` 即拦截），**无法自动查询**，故 21/22/23 只能用
#     商业源兜底，官网路径保留为人工核验。
#
# 用有序元组表达回退链，第一顺位是首选源；空 = 无自动源 → 第二层标 manual，
# 「待核」由登记侧写。
DETAIL_SOURCE_CHAIN: dict[str, tuple[str, ...]] = {
    # 有官方源的排第一
    "19": ("rmfygg",),          # 裁判文书/公告 → 人民法院公告网
    "20": ("rmfygg",),          # 被执行人
    "25": ("rmfygg",),          # 司法拍卖
    "26": ("pccz",),            # 破产 → 全国企业破产重整案件信息网
    "27": ("pccz",),
    "32": ("tyc_invest",),
    "34": ("shcpe",),           # 商票逾期 → 上海票据交易所披露平台（月频未披露名单）
    "11": ("aiqicha_detail",),  # 工商公示口径
    "17": ("aiqicha_detail",),
    "18": ("aiqicha_detail",),
    "24": ("aiqicha_detail",),
    "28": ("aiqicha_detail",),
    "16": ("aiqicha_detail",),  # 抽查检查 + 双随机抽检（爱企查免费接口；天眼查无解析分支）
    # 爱企查免费接口优先，取不到再回退天眼查（商业源兜底，取不到即「待核」）
    "12": ("aiqicha_detail", "tyc"),  # 严重违法失信
    "14": ("aiqicha_detail", "tyc"),  # 欠税公告
    "21": ("tyc",),             # 失信被执行人（执行网需验证码）
    "22": ("tyc",),             # 限制高消费
    "23": ("tyc",),             # 终本案件
}

# 官方源集合：决定置信度口径与 T6「是否与官方一致」的留痕
# shcpe = 上海票据交易所披露平台（官方），34 的月频《信用信息未披露名单》来源。
OFFICIAL_SOURCES = frozenset({"rmfygg", "pccz", "shcpe"})


def is_official_source(source: str) -> bool:
    """该来源是否属官方网站。"""
    return str(source) in OFFICIAL_SOURCES


def source_chain(code: str) -> tuple[str, ...]:
    """该因子的明细来源回退链；空元组表示无自动源，应转人工核验。"""
    c = str(code).zfill(2)
    if c in TYC_NO_PARSER:
        return ()
    return DETAIL_SOURCE_CHAIN.get(c, ())


# ---------------------------------------------------------------- 查询接口


def detail_kind(code: str) -> str:
    """值形态：scalar / roster / records / signal；未归类返回空串。"""
    return _DETAIL_KIND.get(str(code).zfill(2), "")


def detail_rationale(code: str) -> str:
    """该因子为何这样归类的一句话依据。"""
    return _RATIONALE.get(str(code).zfill(2), "")


def value_mode(code: str) -> str:
    """第一层取值方式：num / text / set / roster / none。"""
    return _VALUE_MODE.get(str(code).zfill(2), "none")


def has_source(code: str) -> bool:
    """第一层能否取到值。"""
    return str(code).zfill(2) in COLLECTIBLE_CODES


def fetch_cost(code: str) -> str:
    """取明细的成本：inline / reuse / browser / none。"""
    return _COST.get(str(code).zfill(2), COST_NONE)


def collector_of(code: str) -> str:
    return _COLLECTOR.get(str(code).zfill(2), "")


def detail_source_of(code: str) -> str:
    """明细来源标识（回退链第一顺位）；'self' 表示本地变动即明细。

    对「有天眼查页面但解析器未覆盖」的因子（TYC_NO_PARSER）返回空串，
    语义是「当前没有可用的明细通道」。第二层据此标 manual 转人工，
    而不是每轮都去抓一遍再失败——那只会把失败率刷高、把真实故障淹掉。
    等解析器补上后，从 TYC_NO_PARSER 里删掉对应编号即可自动恢复。
    """
    c = str(code).zfill(2)
    if c in TYC_NO_PARSER:
        return ""
    chain = DETAIL_SOURCE_CHAIN.get(c)
    if chain:
        return chain[0]
    return _DETAIL_SOURCE.get(c, "")


def is_self_detail(code: str) -> bool:
    """变动记录本身即明细（标量或名单型），第二层不外查。"""
    return detail_source_of(code) == "self"


def is_count_only(code: str) -> bool:
    """是否只有平台计数、无可下钻条目。

    这类因子有值（能进 T1 数字），但变动时不产明细：
    既没有条目可定位，也不值得为此改造采集器。
    """
    return detail_kind(code) == KIND_COUNT


def needs_external_fetch(code: str) -> bool:
    """是否需要第二层发起外查。

    三个条件必须同时成立：
    1. 值形态本身需要下钻（records / signal）；
    2. 成本不是 inline（第一层响应里没有现成明细）；
    3. 当前确实登记了明细来源（TYC_NO_PARSER 那类返回空串，表示暂不可得）。

    第 3 条是「有没有通道」与「通道通不通」的区别：只剩能力判定而不看当前
    是否有解析器，会让 15/29/30/31 每轮都去抓一遍再失败，
    把失败率刷高、把真实故障淹没。
    """
    if not KIND_NEEDS_DETAIL.get(detail_kind(code), False):
        return False
    if not detail_source_of(code):
        return False
    return fetch_cost(code) in (COST_REUSE, COST_BROWSER)


def is_blocked(code: str) -> bool:
    """需要下钻但当前无自动源 → 只能人工核验。"""
    return KIND_NEEDS_DETAIL.get(detail_kind(code), False) and fetch_cost(code) == COST_NONE


def is_wired(code: str) -> bool:
    """该因子的抓取通道是否已接入当前采集流水线。"""
    return str(code).zfill(2) in _WIRED


def is_pending_wiring(code: str) -> bool:
    """有可用通道但尚未接入 → 属「待办」，不是「失败」。

    这类因子在第一层按无源处理（不写 0、不记 failed），
    单独统计出来是为了给出明确的接入清单，而不是混进失败率里。
    """
    c = str(code).zfill(2)
    return (not is_wired(c)) and fetch_cost(c) != COST_NONE


# ---------------------------------------------------------------- 既有接口


def factor_name(code: str) -> str:
    f = FACTORS.get(str(code).zfill(2))
    return f.name if f else str(code)


def factor_level(code: str) -> str:
    f = FACTORS.get(str(code).zfill(2))
    return f.level if f else "P2"


def factor_short(code: str) -> str:
    f = FACTORS.get(str(code).zfill(2))
    return f.short if f else str(code)


def trigger_sources(code: str, routes: dict | None = None) -> list[str]:
    """优先用 routing 的 trigger，其次按本模块的明细来源兜底。

    两处边界：
    1. routing 的判定是权威的——即使它给出的是 `manual_other`（33/34/35 的情形），
       也原样返回，不做「看起来没源就清空」的擅自改写；是否人工由 is_blocked 表达。
    2. 本模块的兜底不发明来源：'self'（本地变动记录）不是采集源；
       无源的因子不给任何触发源，避免下游误以为有路可走。
    """
    try:
        r = (routes or rt.merged_routes()).get(str(code).zfill(2)) or {}
        t = [x for x in (r.get("trigger") or []) if x]
        if t:
            return t
    except Exception:  # noqa: BLE001
        pass
    d = detail_source_of(code)
    if not d or d == "self" or fetch_cost(code) == COST_NONE:
        return []
    return [d]


def all_no_source_codes() -> list[str]:
    return [c for c in sorted(FACTORS) if c not in COLLECTIBLE_CODES]


def codes_by_kind(kind: str) -> list[str]:
    """按值形态取因子列表，供文档与测试使用。"""
    return [c for c in sorted(FACTORS) if detail_kind(c) == kind]


def coverage_report(routes: dict | None = None) -> list[dict]:
    """给文档 / CLI 用的 35 因子采集能力矩阵。"""
    rr = routes or rt.merged_routes()
    rows = []
    for code in sorted(FACTORS):
        r = rr.get(code) or {}
        rows.append({
            "code": code,
            "name": factor_name(code),
            "level": factor_level(code),
            "kind": detail_kind(code),
            "needs_detail": KIND_NEEDS_DETAIL.get(detail_kind(code), False),
            "cost": fetch_cost(code),
            "wired": is_wired(code),
            "pending_wiring": is_pending_wiring(code),
            "snapshot": has_source(code),
            "value_mode": value_mode(code),
            "collector": collector_of(code),
            "detail_source": detail_source_of(code),
            "external": needs_external_fetch(code),
            "blocked": is_blocked(code),
            "primary": r.get("primary") or [],
            "trigger": trigger_sources(code, rr),
            "rationale": detail_rationale(code),
        })
    return rows


def main() -> int:
    """打印 35 因子分类矩阵，便于人工复核归类是否合理。"""
    import json
    import sys
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    rows = coverage_report()
    print(f"{'编号':<4}{'形态':<9}{'成本':<9}{'接入':<6}{'需外查':<8}{'因子':<22}依据")
    print("-" * 120)
    for r in rows:
        state = "是" if r["external"] else ("待接入" if r["pending_wiring"]
                                           else ("人工" if r["blocked"] else "本地即得"))
        print(f"{r['code']:<5}{r['kind']:<10}{r['cost']:<10}"
              f"{'已接' if r['wired'] else '未接':<6}{state:<8}"
              f"{r['name'][:20]:<22}{r['rationale'][:50]}")
    print("-" * 120)
    for kind in (KIND_SCALAR, KIND_ROSTER, KIND_RECORDS, KIND_SIGNAL, KIND_COUNT):
        cs = codes_by_kind(kind)
        print(f"{kind:<9}({len(cs):>2}) {','.join(cs)}")
    wired = [r["code"] for r in rows if r["wired"]]
    pending = [r["code"] for r in rows if r["pending_wiring"]]
    blocked = [r["code"] for r in rows if r["blocked"]]
    print(f"\n第一层有值 {len(wired)} 个 / 有通道待接入 {len(pending)} 个 / 无源待人工 {len(blocked)} 个")
    if pending:
        print(f"待接入：{','.join(pending)}")
    if blocked:
        print(f"待人工：{','.join(blocked)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
