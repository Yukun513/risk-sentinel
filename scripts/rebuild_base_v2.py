# -*- coding: utf-8 -*-
"""按《多维表精简版与数据源覆盖验证 v1.0》重建 Base（v2 精简版）。

表：T1 总表（含35标签列）、T2 标签数据源映射、T3 查询与核验记录、
T4 异常变动事件、T5 数据源登记、T6 基础信息、T6a-f 六张子表。
删除旧 Base <TOKEN>。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import os

from common_cfg import base_url_for, settings

IDENTITY = "user"

LABELS = [
    ("L01", "01 企业名称变更", "工商", "gsxt", "爱企查/天眼查/启信宝", "gsxt", "免费需登录", "0-1天", "有明细"),
    ("L02", "02 注册地址变更", "工商", "gsxt", "爱企查/天眼查/启信宝", "gsxt", "免费需登录", "0-1天", "有明细"),
    ("L03", "03 经营范围变更", "工商", "gsxt", "爱企查/天眼查/启信宝", "gsxt", "免费需登录", "0-1天", "有明细"),
    ("L04", "04 注册资本变更", "工商", "gsxt", "爱企查/天眼查/启信宝", "gsxt", "免费需登录", "0-1天", "有明细"),
    ("L05", "05 实缴资本变更", "工商", "gsxt", "爱企查/天眼查/启信宝", "gsxt", "免费需登录", "0-1天", "有明细"),
    ("L06", "06 法定代表人变更", "工商", "gsxt", "爱企查/天眼查/启信宝", "gsxt", "免费需登录", "0-1天", "有明细"),
    ("L07", "07 主要人员变更", "工商", "gsxt", "爱企查/天眼查/启信宝", "gsxt", "免费需登录", "0-1天", "有明细"),
    ("L08", "08 股东变更", "工商", "gsxt", "爱企查/天眼查/启信宝", "gsxt", "免费需登录", "0-1天", "有明细"),
    ("L09", "09 实控人变更", "工商", "商业API", "gsxt", "无", "需会员", "0-1天", "有明细"),
    ("L10", "10 经营状态变更", "工商", "gsxt", "爱企查/天眼查", "gsxt", "免费需登录", "0-1天", "有明细"),
    ("L11", "11 经营异常", "信用", "gsxt/信用中国", "爱企查/天眼查", "gsxt/信用中国", "免费需验证码", "0-1天", "有明细"),
    ("L12", "12 严重违法失信", "信用", "信用中国/gsxt", "爱企查/天眼查", "信用中国", "免费需验证码", "0-1天", "有明细"),
    ("L13", "13 行政处罚", "信用", "信用中国", "爱企查/天眼查", "信用中国", "免费需验证码", "0-1天", "有明细"),
    ("L14", "14 欠税公告", "信用", "税务局", "商业API", "税务局", "需人工", "月", "有明细"),
    ("L15", "15 欠薪劳动争议", "经营", "商业API", "爱企查", "无", "需会员", "0-1天", "仅计数"),
    ("L16", "16 抽查检查异常", "信用", "gsxt", "商业API", "gsxt", "免费需登录", "0-1天", "有明细"),
    ("L17", "17 立案信息", "司法", "商业API", "审判流程网", "无", "需会员", "0-1天", "有明细"),
    ("L18", "18 开庭公告", "司法", "法院公告网", "爱企查", "法院公告网", "免费直查", "0-1天", "有明细"),
    ("L19", "19 裁判文书", "司法", "裁判文书网", "商业API", "裁判文书网", "免费需登录", "T+1~T+7", "有原文"),
    ("L20", "20 被执行人", "司法", "执行网", "爱企查/天眼查", "执行网", "免费需验证码", "0-1天", "有明细"),
    ("L21", "21 失信被执行人", "司法", "执行网", "爱企查/天眼查", "执行网", "免费需验证码", "0-1天", "有明细"),
    ("L22", "22 限制高消费", "司法", "执行网", "爱企查/天眼查", "执行网", "免费需验证码", "0-1天", "有明细"),
    ("L23", "23 终本案件", "司法", "执行网", "商业API", "执行网", "免费需验证码", "0-1天", "有明细"),
    ("L24", "24 股权冻结", "司法", "gsxt/执行网", "商业API", "gsxt", "免费需登录", "0-1天", "有明细"),
    ("L25", "25 司法拍卖", "资产", "阿里/京东拍卖", "商业API", "拍卖平台", "免费直查", "0-1天", "有明细"),
    ("L26", "26 破产申请", "司法", "破产网", "商业API", "破产网", "免费直查", "0-1天", "有明细"),
    ("L27", "27 破产受理重整清算", "司法", "破产网", "法院公告网", "破产网", "免费直查", "0-1天", "有明细"),
    ("L28", "28 股权出质", "资产", "gsxt", "商业API", "gsxt", "免费需登录", "0-1天", "有明细"),
    ("L29", "29 动产抵押", "资产", "中登网", "商业API", "中登网", "需人工", "0-1天", "有明细"),
    ("L30", "30 不动产抵押", "资产", "不动产登记", "商业API", "不动产登记", "需人工", "0-1天", "有明细"),
    ("L31", "31 对外担保", "经营", "商业API", "公告", "无", "需会员", "0-1天", "有明细"),
    ("L32", "32 对外投资", "经营", "gsxt", "商业API", "gsxt", "免费需登录", "0-1天", "有明细"),
    ("L33", "33 债券违约", "经营", "交易所", "新闻", "交易所", "免费直查", "0-1天", "有明细"),
    ("L34", "34 商票逾期", "经营", "票交所", "商业API", "票交所", "免费直查", "月", "有明细"),
    ("L35", "35 评级下调/实控人风险", "舆情", "评级机构/官方通报", "新闻", "官方通报", "免费直查", "0-1天", "有明细"),
]

SOURCES = [
    ("SRC-QCC", "企查查", "商业API", "L2", "会员/积分", "MCP/网页", 20, "账号", "无"),
    ("SRC-TYC", "天眼查", "商业API", "L2", "会员", "网页", 20, "账号", "无"),
    ("SRC-QXB", "启信宝", "商业API", "L2", "会员", "网页", 20, "账号", "无"),
    ("SRC-AQC", "爱企查", "商业API", "L2", "会员", "网页", 20, "扫码", "无"),
    ("SRC-GSXT", "gsxt", "官方", "L1", "免费", "网页", 1, "滑块", "滑块"),
    ("SRC-CREDIT", "信用中国", "官方", "L1", "免费", "网页", 20, "账号", "图片"),
    ("SRC-ZXGK", "执行网", "官方", "L1", "免费", "网页", 20, "账号", "图片"),
    ("SRC-PCCZ", "破产网", "官方", "L1", "免费", "API", 100, "无", "无"),
    ("SRC-RMFYGG", "法院公告网", "官方", "L1", "免费", "API", 100, "无", "无"),
    ("SRC-WENSHU", "裁判文书网", "官方", "L1", "免费", "网页", 20, "账号", "滑块"),
    ("SRC-TAX", "税务局", "官方", "L1", "免费", "网页", 1, "人工", "无"),
    ("SRC-ZD", "中登网", "官方", "L1", "免费", "网页", 1, "账号", "图片"),
    ("SRC-AUC", "司法拍卖平台", "官方", "L1", "免费", "API", 100, "无", "无"),
    ("SRC-NEWS", "新闻/交易所", "舆情", "L3", "免费", "网页", 100, "无", "无"),
    ("SRC-MANUAL", "人工核验", "人工", "L3", "免费", "人工", 100, "无", "无"),
]


def _cmd():
    node = shutil.which("node") or "node"
    run_js = Path.home() / "AppData/Roaming/npm/node_modules/@larksuite/cli/scripts/run.js"
    if run_js.exists():
        return [node, str(run_js)]
    return [shutil.which("lark-cli.cmd") or "lark-cli.cmd"]


def lark(*args):
    p = subprocess.run([*_cmd(), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = (p.stdout or "").strip()
    try:
        d = json.loads(out)
    except Exception:
        raise RuntimeError(f"non-json: {out[:300]} / {p.stderr[:300]}")
    if not d.get("ok"):
        raise RuntimeError(f"lark failed: {json.dumps(d.get('error'), ensure_ascii=False)[:400]}")
    return d


def t(n): return {"name": n, "type": "text"}
def num(n): return {"name": n, "type": "number"}
def dt(n): return {"name": n, "type": "datetime"}
def chk(n): return {"name": n, "type": "checkbox"}
def sel(n, opts, multiple=False): return {"name": n, "type": "select", "multiple": multiple, "options": [{"name": o} for o in opts]}
def link(n, tid): return {"name": n, "type": "link", "link_table": tid}
def user(n, multiple=False): return {"name": n, "type": "user", "multiple": multiple}
def url(n): return {"name": n, "type": "text", "style": {"type": "url"}}
def att(n): return {"name": n, "type": "attachment"}
def auto(n): return {"name": n, "type": "auto_number"}


SRC_LIST = ["企查查", "天眼查", "启信宝", "爱企查", "gsxt", "信用中国", "执行网", "破产网", "法院公告网", "裁判文书网", "税务", "中登网", "司法拍卖平台", "新闻", "人工"]


def batch(tid, base, recs):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump({"create_records": recs}, f, ensure_ascii=False)
        tmp = f.name
    try:
        return lark("base", "+record-batch-create", "--base-token", base, "--table-id", tid, "--as", IDENTITY, "--json", f"@{tmp}")
    finally:
        Path(tmp).unlink(missing_ok=True)


def build():
    global IDENTITY
    s = settings()
    IDENTITY = s["identity"]
    old_base = os.environ.get("RISK_OLD_BASE_TOKEN") or ""
    if old_base:
        print(f"deleting explicitly specified old base: {old_base} ...")
        try:
            lark("drive", "+delete", "--file-token", old_base, "--type", "bitable", "--as", IDENTITY, "--yes")
        except Exception as e:
            print("skip delete:", e)
    else:
        print("skip delete old base (未设置 RISK_OLD_BASE_TOKEN，默认不删除任何现有 Base)")

    t1_fields = [
        t("企业名称"), t("统一社会信用代码"), sel("信用代码状态", ["已核", "待补", "多源冲突"]),
        t("曾用名/别名"), sel("主体类别", ["朗基系", "合作方", "项目公司", "开发商", "施工方", "担保方", "抵押人", "债务人", "关联方", "其他"]),
        sel("与我方关系", ["自有托管", "投资", "债权", "担保", "合作", "拟投", "其他"]), t("关联项目/资产包"),
        sel("监控等级", ["红", "黄", "蓝"]), sel("监控状态", ["启用", "暂停", "移除"]), user("责任跟进人"),
        sel("当前最高风险", ["P0", "P1", "P2", "P3", "无"]), num("风险标签数"), num("数据完整度"),
        t("来源覆盖"), dt("最近核验时间"), t("缺口清单"), t("备注"),
    ] + [t(lbl[1]) for lbl in LABELS]

    print("create base...")
    d = lark("base", "+base-create", "--name", "合作主体风险监测", "--table-name", "T1 企业风险监控总表",
             "--time-zone", "Asia/Shanghai", "--as", IDENTITY, "--fields", json.dumps(t1_fields, ensure_ascii=False))
    base = d["data"]["base"]["base_token"]
    t1 = d["data"]["table"]["id"]
    tables = {"T1": t1}
    print("base", base, "T1", t1)

    def add(key, name, fields):
        r = lark("base", "+table-create", "--base-token", base, "--name", name, "--as", IDENTITY,
                 "--fields", json.dumps(fields, ensure_ascii=False))
        tid = r["data"]["table"]["id"]
        tables[key] = tid
        print(key, name, "->", tid)
        return tid

    t2 = add("T2", "T2 标签数据源映射表", [
        t("标签ID"), t("标签名称"), sel("维度", ["工商", "信用", "司法", "资产", "经营", "舆情"]),
        t("主数据源"), t("备选源"), t("官方源"),
        sel("免费可得性", ["免费直查", "免费需登录", "免费需验证码", "需会员", "需人工", "不可得"]),
        t("预计延迟"), sel("字段粒度", ["仅计数", "有明细", "有原文"]),
        sel("验证状态", ["未测", "部分覆盖", "全覆盖", "不可得"]), t("备注"),
    ])

    t3 = add("T3", "T3 查询与核验记录表", [
        auto("记录ID"), link("企业", t1), t("标签"), sel("数据源", SRC_LIST),
        sel("来源层级", ["L1 官方", "L2 商业", "L3 内部", "L4 系统", "人工核验"]),
        dt("查询时间"), sel("查询结果", ["有", "无", "未查成", "未覆盖"]),
        t("值/摘要"), dt("来源更新日期"), url("原文链接"), att("证据"),
        sel("风控状态", ["正常", "验证码", "限频", "封禁"]),
        sel("是否与官方一致", ["一致", "不一致", "无法比对", "不适用"]),
        sel("冲突类型", ["无", "官方未同步", "口径不同", "数据错误", "时点差异"]),
        sel("最终采信", ["是", "否", "暂定"]), sel("结论来源", ["官方", "商业共识", "人工", "暂定"]),
        dt("复核日期"), t("备注"),
    ])

    t4 = add("T4", "T4 异常变动事件表", [
        auto("事件ID"), link("企业", t1), t("标签"), t("变动前"), t("变动后"), dt("发生日期"),
        sel("风险等级", ["P0", "P1", "P2", "P3"]), t("主来源"), t("佐证来源"),
        sel("多源一致性", ["一致", "单源", "冲突", "待核"]), t("影响摘要"), t("建议动作"),
        url("原文链接"), sel("处置状态", ["待确认", "已确认", "误报", "转处置", "处置中", "已闭环"]),
        user("确认人"), t("备注"),
    ])

    t5 = add("T5", "T5 数据源登记表", [
        t("源ID"), t("源名称"), sel("类型", ["官方", "商业API", "舆情", "人工"]),
        sel("层级", ["L1", "L2", "L3", "L4"]), sel("免费/付费", ["免费", "会员", "积分"]),
        t("覆盖标签"), num("日查询上限"), sel("登录要求", ["无", "账号", "扫码", "Cookie", "滑块", "人工"]),
        sel("验证码类型", ["无", "图片", "滑块", "无感"]), t("风控表现"), chk("启用"),
    ])

    t6 = add("T6", "T6 基础信息", [
        auto("快照ID"), link("主体", t1), dt("快照日期"), t("企业名称"), t("统一社会信用代码"),
        num("注册资本（万元）"), num("实缴资本（万元）"), t("法定代表人"),
        sel("经营状态", ["存续", "在业", "注销", "吊销", "迁出", "清算", "其他"]),
        dt("成立日期"), t("注册地址"), t("经营范围"), t("股东结构摘要"),
        sel("数据来源", ["官方", "商业API", "人工"]), url("来源链接"), att("证据附件"),
        num("数据完整度"), t("字段来源"), num("冲突数"),
        sel("核验状态", ["已核", "部分待核", "待核"]), t("采集批次"), t("备注"),
    ])

    def sub(key, name, first, rest):
        return add(key, name, [first, link("主体", t1), link("快照", t6), *rest])

    sub("T6a", "T6a 股东及出资", t("股东名称"), [
        sel("股东类型", ["自然人", "企业", "其他"]), num("认缴额（万元）"), num("实缴额（万元）"),
        num("持股比例（%）"), dt("出资日期"), chk("是否实控人"),
        sel("变更标记", ["新增", "退出", "比例变化", "无"]), dt("认缴到期日"), t("来源"),
        sel("核验状态", ["已核", "待核", "官方未同步"]),
    ])
    sub("T6b", "T6b 主要人员", t("姓名"), [
        sel("职务", ["法定代表人", "董事长", "董事", "监事", "经理", "财务负责人", "其他"]),
        dt("任职日期"), chk("是否法定代表人"), t("来源"), sel("核验状态", ["已核", "待核", "官方未同步"]),
    ])
    sub("T6c", "T6c 对外投资", t("被投企业"), [
        t("被投企业信用代码"), num("持股比例（%）"), num("投资金额（万元）"),
        sel("状态", ["存续", "注销", "退出", "其他"]), t("来源"), sel("核验状态", ["已核", "待核", "官方未同步"]),
    ])
    sub("T6d", "T6d 分支机构", t("名称"), [
        t("信用代码"), sel("状态", ["存续", "注销", "吊销", "其他"]), t("地址"), t("来源"),
        sel("核验状态", ["已核", "待核", "官方未同步"]),
    ])
    sub("T6e", "T6e 股权出质冻结", auto("记录ID"), [
        sel("类型", ["股权出质", "股权冻结", "轮候冻结", "解冻"]), t("对方主体"), num("金额（万元）"),
        t("期限"), t("案号"), sel("状态", ["有效", "解除", "到期", "未知"]), t("来源"),
        sel("核验状态", ["已核", "待核", "官方未同步"]),
    ])
    sub("T6f", "T6f 抵押登记", auto("记录ID"), [
        sel("类型", ["动产抵押", "不动产抵押", "应收账款质押", "其他"]), t("抵押权人"), num("金额（万元）"),
        t("期限"), t("登记编号"), sel("状态", ["有效", "注销", "到期", "未知"]), t("来源"),
        sel("核验状态", ["已核", "待核", "官方未同步"]),
    ])

    # seed T1 31
    ents = json.loads(s["watchlist_path"].read_text(encoding="utf-8"))
    recs = [{
        "企业名称": e["name"], "统一社会信用代码": e.get("credit_code") or "",
        "信用代码状态": ["待补"], "主体类别": ["朗基系"], "与我方关系": ["自有托管"],
        "监控等级": ["红" if e.get("is_core") else "黄"], "监控状态": ["启用"], "备注": "种子：哨兵清单 31 家",
    } for e in ents]
    batch(t1, base, recs)
    print("T1 seeded", len(recs))

    # seed T2 35
    recs = [{
        "标签ID": a, "标签名称": b, "维度": [c], "主数据源": d, "备选源": e, "官方源": f,
        "免费可得性": [g], "预计延迟": h, "字段粒度": [i], "验证状态": ["未测"],
    } for a, b, c, d, e, f, g, h, i in LABELS]
    batch(t2, base, recs)
    print("T2 seeded", len(recs))

    # seed T5 sources
    recs = [{
        "源ID": a, "源名称": b, "类型": [c], "层级": [d], "免费/付费": [e], "覆盖标签": "",
        "日查询上限": g, "登录要求": [h], "验证码类型": [i], "风控表现": "", "启用": True,
    } for a, b, c, d, e, f, g, h, i in SOURCES]
    batch(t5, base, recs)
    print("T5 seeded", len(recs))

    out = {"base_token": base, "base_url": base_url_for(s, base), "tables": {k.lower(): v for k, v in tables.items()}}
    (ROOT / "config/feishu_base.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("提示：已写 config/feishu_base.json，请核对后把 base_token 与小写键 tables 同步进 config/runtime.json")
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    build()
