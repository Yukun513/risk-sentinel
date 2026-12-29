# -*- coding: utf-8 -*-
"""按《多源数据核验与多维表设计 v2.0》重建飞书 Base。

用法：python scripts/rebuild_base.py
- 删除旧测试 Base（<TOKEN>）
- 新建「合作主体风险监测」并建 16 张表
- 种子 31 家主体
- 结果写到 config/feishu_base.json
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import os

from common_cfg import base_url_for, settings

IDENTITY = "user"

SRC_OPTIONS = [
    "企查查", "天眼查", "启信宝", "爱企查", "gsxt", "信用中国", "执行网", "破产网",
    "法院公告网", "裁判文书网", "税务", "中登网", "司法拍卖平台", "新闻", "人工",
]
LEVEL_OPTIONS = ["L1 官方", "L2 商业推导", "L3 内部资料", "L4 系统推导", "人工核验"]


def _cmd() -> list[str]:
    node = shutil.which("node") or "node"
    run_js = Path.home() / "AppData/Roaming/npm/node_modules/@larksuite/cli/scripts/run.js"
    if run_js.exists():
        return [node, str(run_js)]
    return [shutil.which("lark-cli.cmd") or "lark-cli.cmd"]


def lark(*args: str) -> dict:
    p = subprocess.run([*_cmd(), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "").strip()
    try:
        d = json.loads(out)
    except Exception:
        raise RuntimeError(f"non-json: {out[:300]} / {p.stderr[:300]}")
    if not d.get("ok"):
        raise RuntimeError(f"lark failed: {json.dumps(d.get('error'), ensure_ascii=False)[:400]}")
    return d


def t(name): return {"name": name, "type": "text"}
def n(name): return {"name": name, "type": "number"}
def dt(name): return {"name": name, "type": "datetime"}
def chk(name): return {"name": name, "type": "checkbox"}
def sel(name, opts, multiple=False):
    return {"name": name, "type": "select", "multiple": multiple, "options": [{"name": o} for o in opts]}
def link(name, table_id): return {"name": name, "type": "link", "link_table": table_id}
def user(name, multiple=True): return {"name": name, "type": "user", "multiple": multiple}
def url(name): return {"name": name, "type": "text", "style": {"type": "url"}}
def att(name): return {"name": name, "type": "attachment"}
def auto(name): return {"name": name, "type": "auto_number"}
def created(name): return {"name": name, "type": "created_at"}
def updated(name): return {"name": name, "type": "updated_at"}


T1_FIELDS = [
    t("主体名称"), t("统一社会信用代码"), t("曾用名"), t("简称/别名"),
    sel("主体类别", ["朗基系", "合作方", "项目公司", "开发商", "施工方", "担保方", "抵押人", "债务人", "关联方", "其他"]),
    sel("与我方关系", ["自有托管", "投资", "债权", "担保", "合作", "拟投", "其他"]),
    t("关联项目/资产包"), t("股东/实控人"),
    sel("监控等级", ["红", "黄", "蓝"]),
    sel("监控状态", ["启用", "暂停", "移除"]),
    sel("当前风险等级", ["P0", "P1", "P2", "P3", "无"]),
    n("待处理事件数"), t("最近风险事件"), dt("最近采集时间"),
    user("责任跟进人"), sel("信用代码状态", ["已核", "待补", "冲突"]),
    n("数据完整度"), t("来源覆盖"), n("冲突数"), n("待核冲突数"), dt("最近核验时间"), t("缺口清单"),
    sel("担保角色", ["保证人", "抵押人", "出质人", "被担保人", "互保方", "无"]),
    n("担保金额（万元）"), t("被担保方"), sel("担保类型", ["保证", "抵押", "质押", "其他"]),
    t("互保方"), sel("抵押物类型", ["不动产", "动产", "股权", "应收账款", "其他"]),
    t("抵押物地址"), t("抵押登记编号"), n("抵押金额（万元）"),
    sel("查封状态", ["无", "已查封", "轮候查封", "待核"]), t("代偿记录"),
    sel("标签", ["自有托管", "合作方", "债务人", "关联方", "担保方", "抵押方", "测试"], multiple=True),
    t("备注"), created("创建时间"), updated("更新时间"),
]

def build():
    global IDENTITY
    s = settings()
    IDENTITY = s["identity"]
    # 1) 仅当显式设置 RISK_OLD_BASE_TOKEN 时才删除旧 Base，绝不默认删当前生产库
    old_base = os.environ.get("RISK_OLD_BASE_TOKEN") or ""
    if old_base:
        print(f"deleting explicitly specified old base: {old_base} ...")
        try:
            lark("drive", "+delete", "--file-token", old_base, "--type", "bitable", "--as", IDENTITY, "--yes")
            print("old base deleted")
        except Exception as e:
            print("delete old base skipped:", e)
    else:
        print("skip delete old base (未设置 RISK_OLD_BASE_TOKEN，默认不删除任何现有 Base)")

    # 2) create base with T1
    print("creating base...")
    d = lark(
        "base", "+base-create", "--name", "合作主体风险监测", "--table-name", "T1 监控主体",
        "--time-zone", "Asia/Shanghai", "--as", IDENTITY,
        "--fields", json.dumps(T1_FIELDS, ensure_ascii=False),
    )
    base = d["data"]["base"]["base_token"]
    t1 = d["data"]["table"]["id"]
    print("base:", base, "T1:", t1)
    tables = {"T1": t1}

    def add_table(key, name, fields):
        print("creating", key, name)
        r = lark("base", "+table-create", "--base-token", base, "--name", name, "--as", IDENTITY,
                 "--fields", json.dumps(fields, ensure_ascii=False))
        tid = r["data"]["table"]["id"]
        tables[key] = tid
        print("  ->", tid)
        return tid

    # self link on T1
    lark("base", "+field-create", "--base-token", base, "--table-id", t1, "--as", IDENTITY,
         "--json", json.dumps(link("关联主体", t1), ensure_ascii=False))

    # T2
    t2 = add_table("T2", "T2 基础信息", [
        auto("快照ID"), link("主体", t1), dt("快照日期"), t("企业名称"), t("统一社会信用代码"),
        n("注册资本（万元）"), n("实缴资本（万元）"), t("法定代表人"),
        sel("经营状态", ["存续", "在业", "注销", "吊销", "迁出", "清算", "其他"]),
        dt("成立日期"), t("注册地址"), t("经营范围"), t("股东结构摘要"),
        sel("数据来源", ["官方", "商业API", "人工"]), url("来源链接"), att("证据附件"),
        n("数据完整度"), t("字段来源"), n("冲突数"),
        sel("核验状态", ["已核", "部分待核", "待核"]), t("采集批次"), t("备注"),
    ])

    # sub tables
    def sub(key, name, first, rest):
        return add_table(key, name, [first, link("主体", t1), link("快照", t2), *rest])

    sub("T2a", "T2a 股东及出资", t("股东名称"), [
        sel("股东类型", ["自然人", "企业", "其他"]), n("认缴额（万元）"), n("实缴额（万元）"),
        n("持股比例（%）"), dt("出资日期"), chk("是否实控人"),
        sel("变更标记", ["新增", "退出", "比例变化", "无"]), dt("认缴到期日"),
        t("来源"), t("观测ID"), sel("核验状态", ["已核", "待核", "官方未同步"]),
    ])
    sub("T2b", "T2b 主要人员", t("姓名"), [
        sel("职务", ["法定代表人", "董事长", "董事", "监事", "经理", "财务负责人", "其他"]),
        dt("任职日期"), chk("是否法定代表人"), t("来源"), sel("核验状态", ["已核", "待核", "官方未同步"]),
    ])
    sub("T2c", "T2c 对外投资", t("被投企业"), [
        t("被投企业信用代码"), n("持股比例（%）"), n("投资金额（万元）"),
        sel("状态", ["存续", "注销", "退出", "其他"]), t("来源"), sel("核验状态", ["已核", "待核", "官方未同步"]),
    ])
    sub("T2d", "T2d 分支机构", t("名称"), [
        t("信用代码"), sel("状态", ["存续", "注销", "吊销", "其他"]), t("地址"),
        t("来源"), sel("核验状态", ["已核", "待核", "官方未同步"]),
    ])
    sub("T2e", "T2e 股权出质冻结", auto("记录ID"), [
        sel("类型", ["股权出质", "股权冻结", "轮候冻结", "解冻"]), t("对方主体"),
        n("金额（万元）"), t("期限"), t("案号"), sel("状态", ["有效", "解除", "到期", "未知"]),
        t("来源"), sel("核验状态", ["已核", "待核", "官方未同步"]),
    ])
    sub("T2f", "T2f 抵押登记", auto("记录ID"), [
        sel("类型", ["动产抵押", "不动产抵押", "应收账款质押", "其他"]), t("抵押权人"),
        n("金额（万元）"), t("期限"), t("登记编号"), sel("状态", ["有效", "注销", "到期", "未知"]),
        t("来源"), sel("核验状态", ["已核", "待核", "官方未同步"]),
    ])

    # T3
    t3 = add_table("T3", "T3 每日变动事件", [
        auto("事件ID"), t("幂等键"), link("主体", t1), t("主体名称"), dt("事件日期"), dt("采集日期"),
        sel("一级分类", ["工商登记", "司法诉讼执行", "破产", "经营债务舆情", "关联传导"]),
        t("二级分类"), t("变动事项"), t("变动前"), t("变动后"), t("案号/公告编号"), t("法院/机关"),
        sel("当事人角色", ["被执行人", "申请执行人", "原告", "被告", "第三人", "担保人", "抵押人", "其他"]),
        n("涉及金额"), sel("币种", ["CNY", "USD", "HKD", "其他"]),
        sel("风险等级", ["P0", "P1", "P2", "P3"]),
        sel("是否涉及我方债权", ["是", "否", "待核"]),
        t("影响摘要"), t("建议动作"), sel("数据来源", SRC_OPTIONS), sel("来源层级", LEVEL_OPTIONS),
        t("主来源"), t("佐证来源"),
        sel("多源一致性", ["一致", "单源", "冲突", "待核", "官方未同步"]),
        sel("核验状态", ["已核", "待核", "官方未同步"]),
        url("原文链接"), att("证据附件"), n("研判置信度"),
        sel("研判方式", ["规则", "LLM", "规则+LLM", "人工"]),
        sel("处置状态", ["待确认", "已确认", "误报", "忽略", "转处置", "处置中", "已闭环"]),
        user("确认人", False), dt("确认时间"), t("处置记录"), t("关联项目"), t("备注"),
    ])

    # T8 disposal (before T5 so T5 can link)
    t8 = add_table("T8", "T8 处置工单", [
        auto("工单号"), link("关联事件", t3), link("主体", t1),
        sel("处置类型", ["债权申报", "保全", "执行异议", "诉讼", "谈判", "定价调整", "内部通报", "其他"]),
        user("负责人", False), user("协办"), dt("截止日"),
        sel("状态", ["待分派", "处理中", "待复核", "已闭环", "已取消"]),
        t("处置记录"), t("结果"), att("附件"), dt("创建时间"), dt("闭环时间"),
    ])

    # T5 conflict
    t5 = add_table("T5", "T5 冲突与核验", [
        auto("冲突ID"), link("主体", t1), t("字段/事项"),
        sel("冲突类型", ["官方未同步", "商业滞后", "口径不同", "数据错误", "时点差异", "同名主体", "其他"]),
        t("来源A名称"), t("来源A值"), dt("来源A日期"),
        t("来源B名称"), t("来源B值"), dt("来源B日期"), t("来源C"),
        t("适用权威规则"), t("当前结论"), sel("结论来源", ["官方", "商业共识", "人工", "暂定"]),
        n("置信度"), sel("状态", ["待核", "待官方同步", "已裁决", "已同步", "已忽略"]),
        sel("裁决角色", ["风控", "法务", "业务", "管理层"]), user("裁决人", False),
        dt("裁决时间"), t("裁决依据"), dt("复核日期"), chk("自动复核"),
        link("关联事件", t3), link("关联工单", t8), t("备注"),
    ])
    # add 关联冲突 to T3
    lark("base", "+field-create", "--base-token", base, "--table-id", t3, "--as", IDENTITY,
         "--json", json.dumps(link("关联冲突", t5), ensure_ascii=False))

    # T4 observations
    add_table("T4", "T4 数据观测明细", [
        auto("观测ID"), link("主体", t1), t("统一社会信用代码"), t("字段/事项"), t("观测值"), t("结构化值"),
        sel("数据来源", SRC_OPTIONS), sel("来源层级", LEVEL_OPTIONS),
        dt("源更新日期"), dt("采集时间"),
        sel("抓取状态", ["ok", "empty", "failed", "blocked", "unsupported"]),
        url("原文链接"), att("证据附件"), t("原文片段"), t("采集批次"), chk("是否当前有效"),
        link("关联冲突", t5), t("备注"),
    ])

    # T6 source registry
    add_table("T6", "T6 数据源登记", [
        t("源ID"), t("源名称"), sel("类型", ["官方", "商业API", "舆情", "人工"]),
        sel("层级", ["L1", "L2", "L3", "L4"]), t("覆盖字段"),
        sel("更新频率", ["实时", "日", "周", "月", "人工"]), n("预计滞后天数"),
        t("账号/配额"), sel("采集方式", ["API", "网页", "浏览器", "人工"]), chk("启用"), t("备注"),
    ])

    # T6a authority matrix
    add_table("T6a", "T6a 字段权威矩阵", [
        t("规则ID"), t("字段/事项"), t("主权威源"), t("备选源"),
        sel("共识规则", ["官方优先", "多源一致", "多数", "人工"]),
        n("自动复核窗口（天）"), t("冲突判定说明"), n("版本"), chk("启用"),
    ])

    # T7 rules
    add_table("T7", "T7 风险规则与阈值", [
        t("规则ID"), t("规则名称"), t("适用事件"), t("条件表达式"),
        sel("风险等级", ["P0", "P1", "P2", "P3"]), n("金额阈值"), n("比例阈值"),
        t("适用主体范围"), chk("启用"), n("版本"), user("更新人", False), dt("更新时间"), t("说明"),
    ])

    # T9 collect log
    add_table("T9", "T9 采集任务与质量日志", [
        t("批次ID"), sel("渠道", SRC_OPTIONS), sel("任务类型", ["轮询", "查询", "回填", "人工"]),
        dt("开始时间"), dt("结束时间"),
        sel("状态", ["ok", "partial", "failed", "skipped", "blocked"]),
        n("主体数"), n("成功数"), n("空结果数"), n("失败数"), n("新增事件"), n("耗时（秒）"),
        t("错误摘要"), t("证据目录"), chk("是否告警"),
    ])

    # T10 push summary
    add_table("T10", "T10 每日推送汇总", [
        auto("推送ID"), dt("日期"), sel("推送类型", ["P0即时", "每日汇总", "周报"]),
        t("群/接收人"), n("P0"), n("P1"), n("P2"), n("P3"), n("涉及主体数"),
        sel("发送状态", ["成功", "失败", "部分"]), t("消息ID"), chk("回读校验"), t("备注"),
    ])

    # seed T1
    ents = json.loads(s["watchlist_path"].read_text(encoding="utf-8"))
    recs = [{
        "主体名称": e["name"], "统一社会信用代码": e.get("credit_code") or "",
        "主体类别": ["朗基系"], "与我方关系": ["自有托管"], "标签": ["自有托管"],
        "监控等级": ["红" if e.get("is_core") else "黄"], "监控状态": ["启用"],
        "信用代码状态": ["待补"], "备注": "种子：哨兵清单 31 家",
    } for e in ents]
    with open(ROOT / ".tmp_seed.json", "w", encoding="utf-8") as f:
        json.dump({"create_records": recs}, f, ensure_ascii=False)
    lark("base", "+record-batch-create", "--base-token", base, "--table-id", t1,
         "--as", IDENTITY, "--json", f"@{ROOT / '.tmp_seed.json'}")
    print("seeded", len(recs))

    out = {"base_token": base, "base_url": base_url_for(s, base), "tables": {k.lower(): v for k, v in tables.items()}}
    (ROOT / "config/feishu_base.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("提示：已写 config/feishu_base.json，请核对后把 base_token 与小写键 tables 同步进 config/runtime.json")
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    build()
