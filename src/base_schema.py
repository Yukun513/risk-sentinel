# -*- coding: utf-8 -*-
"""风控哨兵·新台账「合作主体风险监测台账」表结构与因子映射（唯一原件）。

Base token: config.json → base_token
表分工（2026-12-28 现网实测，T2a 已被外部删除）：
  T1  base_table_id         企业总表（31 家，企业清单唯一数据源，只读身份列）
  T2  summary_table_id      异常总表 = **事件流**（23 列，事件一级/二级/摘要/严重度/金额/案号/日期…）。
                            外部采集侧写「汇总行」（备注=汇总行，摘要形如「欠税公告：2条（汇总，明细待补）」），
                            哨兵写「明细行」（备注=哨兵自动写入），二者按 (企业,一级,二级,摘要) 区分。
  T3  daily_table_id        每日新增异常（当日增量，一天一行/信号，含「日期」列）
  T4  source_table_id       数据源表（35 因子 → 官方源/备选源，运维参考，程序不写）
  T5  profile_table_id      基础信息（工商画像，程序不写）
  T6  verify_table_id       查询与核验记录（核验留痕，程序不写）
  T8  relation_table_id     我方关联信息（敞口/角色，程序不写）

铁律沿用：空数据 ≠ 无风险。哨兵只写真实命中的信号，宁缺不造；不覆盖外部写入的行。
"""
import json

# ---- 因子定义：ID → T1/T2a 列名 + T2 计数列名 + T3 事件一级 ----
# T1/T2a 用带编号的完整列名；T2 用不带编号的短列名（现场实际字段，勿臆造）
FACTORS = {
    "L01": {"name": "01 企业名称变更", "t2": None, "level": "股权变更"},
    "L02": {"name": "02 注册地址变更", "t2": None, "level": "主体资格"},
    "L03": {"name": "03 经营范围变更", "t2": None, "level": "股权变更"},
    "L04": {"name": "04 注册资本变更", "t2": None, "level": "股权变更"},
    "L05": {"name": "05 实缴资本变更", "t2": None, "level": "股权变更"},
    "L06": {"name": "06 法定代表人变更", "t2": None, "level": "股权变更"},
    "L07": {"name": "07 主要人员变更", "t2": None, "level": "股权变更"},
    "L08": {"name": "08 股东变更", "t2": None, "level": "股权变更"},
    "L09": {"name": "09 实控人变更", "t2": None, "level": "股权变更"},
    "L10": {"name": "10 经营状态变更", "t2": None, "level": "主体资格"},
    "L11": {"name": "11 经营异常", "t2": "经营异常", "level": "主体资格"},
    "L12": {"name": "12 严重违法失信", "t2": None, "level": "主体资格"},
    "L13": {"name": "13 行政处罚", "t2": "行政处罚", "level": "其他"},
    "L14": {"name": "14 欠税公告", "t2": "欠税公告", "level": "税务"},
    "L15": {"name": "15 欠薪劳动争议", "t2": None, "level": "司法执行"},
    "L16": {"name": "16 抽查检查异常", "t2": None, "level": "主体资格"},
    "L17": {"name": "17 立案信息", "t2": "立案信息", "level": "司法执行"},
    "L18": {"name": "18 开庭公告", "t2": "开庭公告", "level": "司法执行"},
    "L19": {"name": "19 裁判文书", "t2": "裁判文书", "level": "司法执行"},
    "L20": {"name": "20 被执行人", "t2": "被执行人", "level": "司法执行"},
    "L21": {"name": "21 失信被执行人", "t2": "失信被执行人", "level": "司法执行"},
    "L22": {"name": "22 限制高消费", "t2": "限制高消费", "level": "司法执行"},
    "L23": {"name": "23 终本案件", "t2": "终本案件", "level": "司法执行"},
    "L24": {"name": "24 股权冻结", "t2": "股权冻结", "level": "股权变更"},
    "L25": {"name": "25 司法拍卖", "t2": None, "level": "司法执行"},
    "L26": {"name": "26 破产申请", "t2": "破产", "level": "破产"},
    "L27": {"name": "27 破产受理重整清算", "t2": "破产", "level": "破产"},
    "L28": {"name": "28 股权出质", "t2": "股权出质", "level": "股权变更"},
    "L29": {"name": "29 动产抵押", "t2": None, "level": "担保抵押"},
    "L30": {"name": "30 不动产抵押", "t2": None, "level": "担保抵押"},
    "L31": {"name": "31 对外担保", "t2": None, "level": "担保抵押"},
    "L32": {"name": "32 对外投资", "t2": None, "level": "其他"},
    "L33": {"name": "33 债券违约", "t2": None, "level": "其他"},
    "L34": {"name": "34 商票逾期", "t2": None, "level": "其他"},
    "L35": {"name": "35 评级下调/实控人风险", "t2": None, "level": "其他"},
}

# ---- 信号类型 → 因子 ----
# 破产程序各节点分列 L26/L27：申请阶段归 L26，受理及之后（含债权人会议/招募投资人）归 L27
SIGNAL_TO_FACTOR = {
    "bankruptcy": "L27",
    "court_meeting": "L27",
    "investor_recruit": "L27",
    "litigation": "L18",          # 开庭/送达/起诉状副本公告
    "judgment": "L19",            # 裁判文书
    "executed": "L20",
    "shixin": "L21",
    "limit_high": "L22",
    "zhongben": "L23",
    "equity_freeze": "L24",
    "penalty": "L13",
    "penalty_large": "L13",
    "tax_violation": "L14",
    "owe_tax": "L14",
    "business_abnormal": "L11",
    "status_change": "L10",
    "change_record": "L01",       # 工商变更（无细分字段时的兜底因子）
    # change_record / risk_change 无对应因子列：只进 T3 事件流，不写 T2 计数
    "risk_change": None,
}

# ---- 爱企查 riskBannerTotalajax.selfIntelData.changeContent → 因子 ----
# 2026-12-28 用 31 家全量实测得到的**全部**取值（8 种），不做臆测；
# 出现未知取值时回退到 AIQ_FALLBACK_FACTOR 并记 warning，不静默丢弃。
# 注意：「限制消费令」是爱企查对限高的表述，「终本案件」直接对应终本。
AIQ_CHANGE_TO_FACTOR = {
    "新增 限制消费令 变更": "L22",      # 限制高消费
    "新增 被执行人": "L20",              # 被执行人
    "新增 法院公告": "L18",              # 法院公告（开庭/送达类）
    "新增 开庭公告": "L18",              # 开庭公告
    "新增 终本案件 变更": "L23",         # 终本案件
    "新增 破产重整 变更": "L27",         # 破产受理重整清算
    "新增 法定代表人 变更": "L06",       # 法定代表人变更
    "新增 其他工商信息 变更": "L01",     # 工商变更（未细分，归 L01 企业信息变更）
}
# 未知 changeContent 的兜底因子（工商变更类，最保守不误判为司法风险）
AIQ_FALLBACK_FACTOR = "L01"

# changeContent → signal_type（决定 severity 与卡片模板）
# 被执行/限高按 P1，破产按 P0，其余司法披露按 P2，工商变更按 P2
AIQ_CHANGE_TO_SIGNAL = {
    "L22": "limit_high",
    "L20": "executed",
    "L18": "litigation",
    "L23": "zhongben",
    "L27": "bankruptcy",
    "L06": "change_record",
    "L01": "change_record",
}


def factor_for_aiq_change(change_content: str) -> tuple[str, str]:
    """爱企查变更明细 → (因子ID, signal_type)。未知取值兜底为工商变更。"""
    cc = (change_content or "").strip()
    fid = AIQ_CHANGE_TO_FACTOR.get(cc, AIQ_FALLBACK_FACTOR)
    return fid, AIQ_CHANGE_TO_SIGNAL.get(fid, "change_record")

# 破产申请阶段（公告类型含"申请"）单独归 L26
BANKRUPTCY_APPLY_MARK = "申请"

SEVERITY_RANK = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}


def load_config() -> dict:
    from pathlib import Path
    return json.loads(Path(r"D:\risk-sentinel\config.json").read_text(encoding="utf-8"))


def factor_for_signal(signal_type: str, detail: dict | None = None) -> str | None:
    """信号类型 → 因子 ID。破产类再按公告阶段细分申请 / 受理。"""
    if signal_type == "bankruptcy" and detail:
        stage = str(detail.get("ajlx") or "") + str(detail.get("title") or "")
        if BANKRUPTCY_APPLY_MARK in stage and "受理" not in stage:
            return "L26"
    return SIGNAL_TO_FACTOR.get(signal_type)


def factor_name(fid: str | None) -> str | None:
    return FACTORS[fid]["name"] if fid else None


def factor_level(fid: str | None) -> str:
    return FACTORS[fid]["level"] if fid else "其他"


# ---- 台账现网「事件一级」口径（2026-12-28 按 T2 实测 159 条汇总行反推） ----
# FACTORS[*]["level"] 是哨兵内部口径；台账现网有 4 处口径不同（下表覆盖），
# 写 T2/T3 必须以台账口径为准，否则同一张表出现两套分类。
LEVEL_OVERRIDE = {
    "L13": "信用",        # 行政处罚：台账归「信用」，哨兵内部原为「其他」
    "L24": "司法执行",    # 股权冻结：台账归「司法执行」，原「股权变更」
    "L28": "担保抵押",    # 股权出质：台账归「担保抵押」，原「股权变更」
    "L15": "税务",        # 欠薪劳动争议：台账归「税务」，原「司法执行」
}

# T3「事件一级」选项缺「信用」（T2 有 8 个选项、T3 只有 7 个，无信用）。
# 写 T3 时降级到「其他」，不擅自给外部表新增选项。
T3_LEVEL_FALLBACK = {"信用": "其他"}


def factor_short_name(fid: str | None) -> str | None:
    """因子名去编号前缀：'20 被执行人' → '被执行人'（T2/T3「事件二级」现网口径）。"""
    name = factor_name(fid)
    if not name:
        return None
    i = name.find(" ")
    return name[i + 1:].strip() if i > 0 and name[:i].isdigit() else name


def factor_event_level(fid: str | None) -> str:
    """因子 → 台账「事件一级」（已按现网口径修正）。"""
    if not fid:
        return "其他"
    return LEVEL_OVERRIDE.get(fid, factor_level(fid))


def signal_labels(signal_type: str, detail: dict | None = None) -> tuple[str, str, str]:
    """信号 → (事件二级, 事件一级, 因子ID)。无因子时因子ID 为 ''。

    无因子的信号（risk_change / 未映射类型）用 signal_engine.TYPE_LABEL 兜底做二级，
    一级归「其他」——宁缺不造，绝不硬塞进司法执行/税务等其他类目。

    特例：change_record 落到 L01（「工商变更」的兜底因子）时，二级不能写
    「企业名称变更」——那是在断言企业改了名字，而实际只是未知类型的工商变更。
    统一降级为「工商变更」，具体内容由 事件摘要 承载（如「新增 其他工商信息 变更」）。
    """
    from signal_engine import TYPE_LABEL
    fid = factor_for_signal(signal_type, detail)
    if not fid:
        return TYPE_LABEL.get(signal_type, signal_type), "其他", ""
    if fid == "L01" and signal_type == "change_record":
        return "工商变更", factor_event_level(fid), fid
    return factor_short_name(fid) or fid, factor_event_level(fid), fid


# ---- T2 明细行的「建议动作 / 对我方影响」文案（按事件一级，抄现网汇总行口径） ----
# 2026-12-28 从 T2 159 条汇总行实测归纳：同一一级下的二级文案完全一致（如税务下
# 欠税公告/欠薪劳动争议同一句），故按一级取值，不臆造按二级细分的新文案。
ADVICE_BY_LEVEL = {
    "司法执行": ("核实案号、金额与查封顺位", "偿债能力/查封顺位可能受影响"),
    "税务": ("核实欠税金额、发生时间与抵押登记先后", "税收优先权可能影响受偿顺序"),
    "破产": ("核实案号、法院与债权申报截止日", "可能触发债权申报/受偿顺序变化"),
    "担保抵押": ("核实登记与顺位", "担保物/优先权可能变化"),
    "信用": ("核实异常原因与移出条件", "经营/信用异常，影响履约能力"),
}
DEFAULT_ADVICE = ("核实事件真实性与影响范围", "待评估")


def advice_for_level(level: str) -> tuple[str, str]:
    """事件一级 → (建议动作, 对我方影响)。"""
    return ADVICE_BY_LEVEL.get(level or "", DEFAULT_ADVICE)


# 哨兵写入行的备注标记：与外部采集侧的「汇总行」「欠税公告明细（天眼查…）」区分，
# 便于人工一眼识别来源，也供幂等判重时区分「哨兵自己写的明细行」。
SENTINEL_NOTE = "哨兵自动写入"
