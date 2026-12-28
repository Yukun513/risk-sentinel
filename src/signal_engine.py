# -*- coding: utf-8 -*-
"""风控哨兵·信号引擎：归一化去重、分级、落库、推送分发。

归一化键：{企业名}|{signal_type}|{案号或来源ID}
- 键已存在 → 不新增，仅在 sources 追加来源（多源印证）
- 同类型不同案号 → 新信号
分级口径（2026-12-24 用户拍板）：
- P0 即时推：破产申请/受理、失信、终本、重大税收违法、股权冻结
- P1 当日 18:00 汇总：被执行新立案、限高、大额处罚
- P2 周报：开庭/送达公告、一般处罚、工商变更
铁律：查不到/被拦截 ≠ 无风险；未查成单独记录，绝不生成「无风险」信号。
"""
import json
import re
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import notifier  # noqa: E402

SEVERITY = {
    "bankruptcy": "P0",        # 破产申请/受理/文书/清算公告
    "shixin": "P0",            # 失信被执行人
    "zhongben": "P0",          # 终本案件
    "tax_violation": "P0",     # 重大税收违法
    "equity_freeze": "P0",     # 股权冻结
    "status_change": "P0",     # 存续状态变更（注销/吊销/迁出）
    "executed": "P1",          # 被执行新立案
    "limit_high": "P1",        # 限制高消费
    "penalty_large": "P1",     # 大额行政处罚
    "risk_change": "P1",       # 爱企查风险总量变动
    "litigation": "P2",        # 开庭/送达公告
    "penalty": "P2",           # 一般行政处罚
    "change_record": "P2",     # 工商变更（突击变更→升P1由采集器标注）
    "judgment": "P2",          # 裁判文书（rmfygg 公告类裁判文书）
}
PUSH_MODE = {"P0": "instant", "P1": "evening", "P2": "weekly"}

TYPE_LABEL = {
    "bankruptcy": "破产程序", "shixin": "失信", "zhongben": "终本",
    "tax_violation": "重大税收违法", "equity_freeze": "股权冻结",
    "executed": "被执行", "limit_high": "限高", "penalty_large": "大额行政处罚",
    "litigation": "涉诉公告", "penalty": "行政处罚", "change_record": "工商变更",
    "court_meeting": "债权人会议", "investor_recruit": "招募投资人",
    "business_abnormal": "经营异常", "status_change": "存续状态变更",
    "risk_change": "风险总量变动", "judgment": "裁判文书",
}

# 按事件类型的卡片模板（给领导看的三问：发生了什么→多严重→该干什么）。
# keys: (卡片标签, detail字段名)——有值才展示；action: 静态行动提示。
TEMPLATES = {
    "bankruptcy": {
        "keys": [("申请人/当事人", "applicant"), ("案件阶段", "ajlx"),
                 ("公告日期", "date"), ("当事人", "tosendPeople"),
                 ("公告类型", "noticeType"), ("发布日期", "publishDate")],
        "action": "审查阶段=利害关系人可提异议；受理后=债权申报窗口开启，盯管理人公告",
    },
    "court_meeting": {
        "keys": [("债权申报截止", "claim_deadline"), ("会议时间", "meeting_time"),
                 ("管理人", "administrator")],
        "action": "错过债权申报期=债权作废，立即核对台账债权并联系管理人",
    },
    "investor_recruit": {
        "keys": [("报名截止", "deadline"), ("资产范围", "asset_scope")],
        "action": "招募投资人=接盘窗口（商机信号），评估资产包与本方参与路径",
    },
    "executed": {
        "keys": [("执行标的金额", "amount"), ("申请执行人", "applicant"),
                 ("立案日期", "filing_date"), ("执行法院", "court")],
        "action": "金额定严重度；申请执行人=竞争债权人现身，核对是否台账已知债主",
    },
    "shixin": {
        "keys": [("失信情形", "situation"), ("涉及金额", "amount"),
                 ("发布日期", "publish_date")],
        "action": "「有履行能力拒不履行」=恶意；「无可供执行财产」=真枯竭，语义不同",
    },
    "zhongben": {
        "keys": [("未履行金额", "amount"), ("终本日期", "end_date"),
                 ("执行法院", "court")],
        "action": "追偿暂停期=接盘议价窗口，同步启动财产线索核查",
    },
    "limit_high": {
        "keys": [("限高对象", "target"), ("关联案号", "case_no"),
                 ("发布法院", "court")],
        "action": "限高管（法代/实控人）比限企业信号更强",
    },
    "equity_freeze": {
        "keys": [("冻结数额/比例", "amount"), ("申请人", "applicant"),
                 ("冻结期限", "duration")],
        "action": "冻结申请人=潜在新增债权线索；冻结100%股权=命脉被锁",
    },
    "tax_violation": {
        "keys": [("案件性质", "nature"), ("涉及金额", "amount"),
                 ("发布机关", "authority")],
        "action": "虚开发票=刑事级别，与普通欠税严格区分",
    },
    "penalty_large": {
        "keys": [("处罚事由", "reason"), ("处罚金额", "amount"),
                 ("处罚机关", "authority"), ("决定书文号", "doc_no")],
        "action": "质量安全类处罚=项目直接风险（保交楼场景重点）",
    },
    "penalty": {
        "keys": [("处罚事由", "reason"), ("处罚金额", "amount"),
                 ("处罚机关", "authority")],
        "action": "",
    },
    "litigation": {
        "keys": [("对方当事人", "tosendPeople"), ("公告类型", "noticeType"),
                 ("发布法院", "court"), ("发布日期", "publishDate")],
        "action": "看对手方：银行=断贷，施工方=项目停摆，供应商=供应链恶化",
    },
    "judgment": {
        "keys": [("当事人", "tosendPeople"), ("公告类型", "noticeType"),
                 ("审理法院", "court"), ("发布日期", "publishDate"),
                 ("公告案号", "noticeCode")],
        "action": "裁判文书已公开=判决生效可执行；核对判决金额与我方债权顺位",
    },
    "business_abnormal": {
        "keys": [("列入事由", "reason"), ("列入机关", "authority"),
                 ("列入日期", "date")],
        "action": "「住所无法联系」=人去楼空；「未报年报」=治理失灵",
    },
    "change_record": {
        "keys": [("变更项", "item"), ("变更前", "before"), ("变更后", "after"),
                 ("变更日期", "date")],
        "action": "近1-2年突击变更法代/大股东=资产转移典型前兆，必核",
    },
    "status_change": {
        "keys": [("变更前", "before"), ("变更后", "after")],
        "action": "存续状态变更（注销/吊销/迁出）=主体资格异动，立即核对台账与债权敞口",
    },
    "risk_change": {
        "keys": [("自身风险", "before"), ("变更后", "after"), ("变动幅度", "delta"),
                 ("关联风险", "union_after")],
        "action": "明细归因：打开爱企查链接看新增条目（免费额度受限时用爱企查APP核）",
    },
}


def render_card(row: dict) -> str:
    """按类型模板渲染卡片文本。row: signals 表行（dict，含 detail JSON）。"""
    stype = row["signal_type"]
    tpl = TEMPLATES.get(stype, {"keys": [], "action": ""})
    detail = json.loads(row.get("detail") or "{}")
    lines = [f"🚨 {row['severity']}·{TYPE_LABEL.get(stype, stype)}"]
    lines.append(f"企业：{row['company_name']}")
    lines.append("──────────────")
    shown = 0
    for label, key in tpl["keys"]:
        v = detail.get(key)
        if key == "tosendPeople" and v:
            # 对方当事人：剔除监控企业自己，只留对手方
            parts = [p.strip() for p in str(v).replace("，", ";").replace(",", ";").split(";")
                     if p.strip() and p.strip() != row["company_name"]]
            v = "；".join(parts)
        if v not in (None, "", []):
            if isinstance(v, list):
                v = "；".join(str(x) for x in v)
            lines.append(f"{label}：{str(v)[:80]}")
            shown += 1
    title = (detail.get("noticeContent") or detail.get("title") or "")
    if title:
        lines.append(f"官方原文：{str(title)[:100]}")
    if shown == 0 and not title:
        lines.append(f"案号/文号：{row.get('case_no') or '—'}")
    lines.append("──────────────")
    if tpl["action"]:
        lines.append(f"💡 {tpl['action']}")
    lines.append(f"原文链接：{detail.get('url') or '—'}")
    lines.append(f"证据快照：{row.get('evidence_path') or '—'}")
    return "\n".join(lines)


def normalize_key(company: str, signal_type: str, ref: str) -> str:
    return f"{company.strip()}|{signal_type}|{(ref or '').strip()}"


CASE_NO_RE = re.compile(r"[（(]\d{4}[)）][一-龥\d]{1,25}?号")


def extract_case_no(*texts: str) -> str:
    """从标题/正文提取案号（如（2026）川0107破申5号）。多源同案号=同一事件。"""
    for t in texts:
        if not t:
            continue
        m = CASE_NO_RE.search(str(t))
        if m:
            return m.group(0)
    return ""


def save_evidence(cfg: dict, company: str, ref: str, raw: str, ext: str = "json") -> str:
    """命中信号的原始响应快照，供核验。"""
    ev_dir = Path(cfg["evidence_dir"])
    day = datetime.now().strftime("%Y%m%d")
    safe = "".join(c for c in company if c.isalnum() or c in "（）()")[:24] or "noname"
    p = ev_dir / f"{day}_{safe}_{abs(hash(ref)) % 10**8}.{ext}"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(raw, encoding="utf-8")
    return str(p)


def ingest(conn, cfg: dict, *, company: str, signal_type: str, ref: str,
           source: str, title: str = "", court: str = "", amount: str = "",
           url: str = "", detail: dict | None = None,
           evidence_path: str = "", silent: bool = False) -> dict:
    """落一条信号。返回 {'action': 'new'|'merged', 'severity': str}。

    merged = 归一键已存在（本轮或历史已落过），只追加来源，不重复推送。
    silent=True = 基线模式：落库但标记已推送、不实际推送（首跑灌历史用）。
    """
    sev = SEVERITY[signal_type]
    key = normalize_key(company, signal_type, ref)
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    detail = dict(detail or {})
    if url:
        detail.setdefault("url", url)
    if title:
        detail.setdefault("title", title)
    case_no_x = extract_case_no(title, detail.get("noticeContent")) or ref
    exist = conn.execute("SELECT id, sources FROM signals WHERE norm_key=?",
                         (key,)).fetchone()
    if exist:
        srcs = json.loads(exist["sources"] or "[]")
        if source not in srcs:
            srcs.append(source)
            conn.execute("UPDATE signals SET sources=?, last_seen=?, case_no=? WHERE id=?",
                         (json.dumps(srcs, ensure_ascii=False), now, case_no_x, exist["id"]))
            conn.commit()
        return {"action": "merged", "severity": sev}

    # 第4层防重播：跨源同事件合并。同一企业+同类型+同案号但公告ID不同
    # （破产受理公告常同时挂破产网+法院公告网）→ 判同一事件，合并为双源印证
    if case_no_x and extract_case_no(title, detail.get("noticeContent")):
        twin = conn.execute(
            "SELECT id, sources FROM signals WHERE company_name=? AND signal_type=? "
            "AND case_no=? LIMIT 1",
            (company, signal_type, case_no_x)).fetchone()
        if twin:
            srcs = json.loads(twin["sources"] or "[]")
            if source not in srcs:
                srcs.append(source)
            conn.execute(
                "UPDATE signals SET sources=?, last_seen=? WHERE id=?",
                (json.dumps(srcs, ensure_ascii=False), now, twin["id"]))
            conn.commit()
            return {"action": "merged", "severity": sev, "cross_source": True}

    conn.execute(
        "INSERT INTO signals(norm_key, company_name, signal_type, severity, case_no, "
        "court, amount, detail, sources, evidence_path, first_seen, last_seen, "
        "confirmed, pushed, push_level) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,?,?)",
        (key, company, signal_type, sev, case_no_x, court, amount,
         json.dumps(detail or {}, ensure_ascii=False),
         json.dumps([source], ensure_ascii=False), evidence_path, now, now,
         1 if silent else 0, PUSH_MODE[sev]))
    conn.commit()
    sig = conn.execute("SELECT id FROM signals WHERE norm_key=?", (key,)).fetchone()

    if sev == "P0" and not silent:
        row = {"signal_type": signal_type, "severity": sev, "company_name": company,
               "case_no": ref, "detail": json.dumps(detail, ensure_ascii=False),
               "evidence_path": evidence_path}
        msg = render_card(row)
        if notifier.send_text(msg):
            conn.execute("UPDATE signals SET pushed=1 WHERE id=?", (sig["id"],))
            conn.commit()
    return {"action": "new", "severity": sev}
