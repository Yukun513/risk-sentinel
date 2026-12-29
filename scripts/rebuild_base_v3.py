# -*- coding: utf-8 -*-
"""按 2026-12-28 14:22 会议纪要重建台账 v3。

4 张核心表：企业总表 / 异常总表 / 每日新增异常表 / 数据源表
2 张保留表：基础信息（含股东及出资）/ 查询与核验记录（溯源）

规则：异常因子全部数字；无填 0；取消来源字段；官方优先（当前以天眼查为主，备注说明）。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import os

from common_cfg import base_url_for, settings

IDENTITY = "user"

FACTORS = [
    ("L01", "01 企业名称变更"), ("L02", "02 注册地址变更"), ("L03", "03 经营范围变更"),
    ("L04", "04 注册资本变更"), ("L05", "05 实缴资本变更"), ("L06", "06 法定代表人变更"),
    ("L07", "07 主要人员变更"), ("L08", "08 股东变更"), ("L09", "09 实控人变更"),
    ("L10", "10 经营状态变更"), ("L11", "11 经营异常"), ("L12", "12 严重违法失信"),
    ("L13", "13 行政处罚"), ("L14", "14 欠税公告"), ("L15", "15 欠薪劳动争议"),
    ("L16", "16 抽查检查异常"), ("L17", "17 立案信息"), ("L18", "18 开庭公告"),
    ("L19", "19 裁判文书"), ("L20", "20 被执行人"), ("L21", "21 失信被执行人"),
    ("L22", "22 限制高消费"), ("L23", "23 终本案件"), ("L24", "24 股权冻结"),
    ("L25", "25 司法拍卖"), ("L26", "26 破产申请"), ("L27", "27 破产受理重整清算"),
    ("L28", "28 股权出质"), ("L29", "29 动产抵押"), ("L30", "30 不动产抵押"),
    ("L31", "31 对外担保"), ("L32", "32 对外投资"), ("L33", "33 债券违约"),
    ("L34", "34 商票逾期"), ("L35", "35 评级下调/实控人风险"),
]
FACTOR_NAME = dict(FACTORS)

SOURCE_MAP = {
    "L01": ("gsxt", "天眼查/启信宝", "gsxt", False, "仅总数，明细需 gsxt/会员"),
    "L02": ("gsxt", "天眼查/启信宝", "gsxt", False, "仅总数，明细需 gsxt/会员"),
    "L03": ("gsxt", "天眼查/启信宝", "gsxt", False, "仅总数，明细需 gsxt/会员"),
    "L04": ("gsxt", "天眼查/启信宝", "gsxt", False, "仅总数，明细需 gsxt/会员"),
    "L05": ("gsxt", "天眼查/启信宝", "gsxt", False, "仅总数，明细需 gsxt/会员"),
    "L06": ("gsxt", "天眼查/启信宝", "gsxt", False, "仅总数，明细需 gsxt/会员"),
    "L07": ("gsxt", "天眼查/启信宝", "gsxt", False, "仅总数，明细需 gsxt/会员"),
    "L08": ("gsxt", "天眼查/启信宝", "gsxt", False, "仅总数，明细需 gsxt/会员"),
    "L09": ("gsxt", "天眼查/启信宝", "gsxt", False, "仅总数，明细需 gsxt/会员"),
    "L10": ("gsxt/爱企查", "天眼查", "gsxt", True, "爱企查 openStatus 免费"),
    "L11": ("gsxt/信用中国", "爱企查 abnormalAjax", "gsxt/信用中国", True, "爱企查有明细"),
    "L12": ("信用中国/gsxt", "天眼查", "信用中国", True, "官方优先"),
    "L13": ("信用中国", "天眼查", "信用中国", True, "加速乐+验证码"),
    "L14": ("税务局", "信用中国", "税务局", True, "各省欠税公告"),
    "L15": ("天眼查", "启信宝", "无", False, "商业计数"),
    "L16": ("gsxt", "天眼查", "gsxt", True, "滑块"),
    "L17": ("天眼查", "启信宝/企查查", "无", False, "商业计数"),
    "L18": ("法院公告网", "天眼查", "法院公告网", True, "rmfygg 直连"),
    "L19": ("裁判文书网", "天眼查", "裁判文书网", True, "手动登录+滞后1-4周"),
    "L20": ("执行网", "天眼查", "执行网", True, "412+瑞数+验证码；爱企查配额墙"),
    "L21": ("执行网", "天眼查", "执行网", True, "同上"),
    "L22": ("执行网", "天眼查", "执行网", True, "同上"),
    "L23": ("执行网", "天眼查", "执行网", True, "同上"),
    "L24": ("gsxt/执行网", "爱企查 stockFreezeAjax", "gsxt", True, "爱企查有明细"),
    "L25": ("阿里/京东拍卖", "天眼查", "拍卖平台", True, "平台直查"),
    "L26": ("破产网", "法院公告网", "破产网", True, "pccz 直连"),
    "L27": ("破产网", "法院公告网", "破产网", True, "pccz 直连"),
    "L28": ("gsxt", "爱企查 equityPledgeAjax", "gsxt", True, "爱企查有明细"),
    "L29": ("中登网", "天眼查", "中登网", True, "人工登录"),
    "L30": ("不动产登记", "天眼查", "不动产登记", True, "需地籍"),
    "L31": ("天眼查", "启信宝", "无", False, "商业计数"),
    "L32": ("gsxt", "天眼查", "gsxt", True, "官方优先"),
    "L33": ("交易所", "新闻", "交易所", True, "公告"),
    "L34": ("票交所", "天眼查", "票交所", True, "月频"),
    "L35": ("官方通报", "新闻", "官方通报", True, "需人工确认"),
}


def _cmd():
    node = shutil.which("node") or "node"
    runjs = Path.home() / "AppData/Roaming/npm/node_modules/@larksuite/cli/scripts/run.js"
    return [node, str(runjs)] if runjs.exists() else [shutil.which("lark-cli.cmd") or "lark-cli.cmd"]


def lark(*args):
    p = subprocess.run([*_cmd(), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    d = json.loads(p.stdout)
    if not d.get("ok"):
        raise RuntimeError(json.dumps(d.get("error"), ensure_ascii=False)[:400])
    return d


def t(n): return {"name": n, "type": "text"}
def num(n): return {"name": n, "type": "number"}
def dt(n): return {"name": n, "type": "datetime"}
def chk(n): return {"name": n, "type": "checkbox"}
def sel(n, opts, multiple=False): return {"name": n, "type": "select", "multiple": multiple, "options": [{"name": o} for o in opts]}
def auto(n): return {"name": n, "type": "auto_number"}


def batch(tid, base, recs):
    total = 0
    for i in range(0, len(recs), 200):
        chunk = recs[i:i + 200]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"create_records": chunk}, f, ensure_ascii=False)
            tmp = f.name
        try:
            r = lark("base", "+record-batch-create", "--base-token", base, "--table-id", tid,
                     "--as", IDENTITY, "--json", f"@{tmp}")
            total += len(r["data"].get("record_id_list") or [])
        finally:
            Path(tmp).unlink(missing_ok=True)
    return total


def count_for(rec, lid):
    # 会议：官方优先；当前官方未跑，天眼查为主，其他商业兜底
    for src in ("tyc", "qixin", "qcc"):
        v = ((rec.get(src) or {}).get("counts") or {}).get(lid)
        if v is not None:
            return int(v)
    det = rec.get("aiqicha_details") or {}
    ep = {"L11": "abnormalAjax", "L24": "stockFreezeAjax", "L28": "equityPledgeAjax"}.get(lid)
    if ep:
        return int((det.get(ep) or {}).get("total") or 0)
    return 0


def level_for(counts):
    if counts.get("L26", 0) or counts.get("L27", 0) or counts.get("L21", 0) or counts.get("L24", 0):
        return "P0"
    if counts.get("L20", 0) or counts.get("L22", 0) or counts.get("L23", 0) or counts.get("L14", 0):
        return "P1"
    if any(v > 0 for v in counts.values()):
        return "P2"
    return "无"


def main():
    global IDENTITY
    s = settings()
    IDENTITY = s["identity"]
    raw = json.loads(s["raw_path"].read_text(encoding="utf-8"))
    ents = json.loads(s["watchlist_path"].read_text(encoding="utf-8"))

    old_base = os.environ.get("RISK_OLD_BASE_TOKEN") or ""
    if old_base:
        print(f"deleting explicitly specified old base: {old_base} ...")
        try:
            lark("drive", "+delete", "--file-token", old_base, "--type", "bitable", "--as", IDENTITY, "--yes")
            print("old base deleted")
        except Exception as e:
            print("skip delete:", e)
    else:
        print("skip delete old base (未设置 RISK_OLD_BASE_TOKEN，默认不删除任何现有 Base)")

    t1_fields = [
        t("企业名称"), t("统一社会信用代码"), t("当前存续状态"),
        sel("主体类别", ["朗基系", "合作方", "子公司", "关联项目主体", "其他"]),
        sel("与我方关系", ["自有托管", "合作", "债权", "担保", "其他"]),
        t("关联项目/资产包"), t("关联主体"),
        num("股东数量"), t("主要股东"), num("认缴出资（万元）"), num("实缴出资（万元）"),
        *[num(name) for _, name in FACTORS],
        num("异常因子数"), num("异常总条数"),
        sel("当前最高风险", ["P0", "P1", "P2", "P3", "无"]),
        t("备注"),
    ]
    d = lark("base", "+base-create", "--name", "合作主体风险监测台账", "--table-name", "T1 企业总表",
             "--time-zone", "Asia/Shanghai", "--as", IDENTITY, "--fields", json.dumps(t1_fields, ensure_ascii=False))
    base = d["data"]["base"]["base_token"]
    t1 = d["data"]["table"]["id"]
    print("base", base, "T1", t1)
    tables = {"T1": t1}

    def add(key, name, fields):
        r = lark("base", "+table-create", "--base-token", base, "--name", name, "--as", IDENTITY,
                 "--fields", json.dumps(fields, ensure_ascii=False))
        tid = r["data"]["table"]["id"]
        tables[key] = tid
        print(key, name, "->", tid)
        return tid

    t2 = add("T2", "T2 异常总表", [
        t("企业名称"), t("统一社会信用代码"), t("当前存续状态"),
        sel("主体类别", ["朗基系", "合作方", "子公司", "关联项目主体", "其他"]), t("关联项目/资产包"),
        num("异常因子数"), num("异常总条数"),
        num("被执行人"), num("失信被执行人"), num("限制高消费"), num("终本案件"),
        num("裁判文书"), num("开庭公告"), num("立案信息"), num("欠税公告"),
        num("经营异常"), num("股权冻结"), num("股权出质"), num("行政处罚"), num("破产"),
        t("主要异常摘要"), t("备注"),
    ])

    add("T3", "T3 每日新增异常表", [
        dt("日期"), t("企业名称"), t("统一社会信用代码"), t("异常因子"),
        num("新增条数"), t("变动说明"), t("备注"),
    ])

    add("T4", "T4 数据源表", [
        t("因子ID"), t("因子名称"), t("主数据源"), t("备选源"), t("官方源"),
        chk("官方优先"), sel("字段粒度", ["仅计数", "有明细", "有原文", "不可得"]), t("备注"),
    ])

    add("T5", "T5 基础信息", [
        t("企业名称"), t("统一社会信用代码"), t("法定代表人"), num("注册资本（万元）"),
        num("实缴资本（万元）"), dt("成立日期"), t("注册地址"), t("经营范围"), t("经营状态"), t("企业类型"),
        num("股东数量"), t("主要股东"), num("认缴出资（万元）"), num("实缴出资（万元）"), t("备注"),
    ])

    add("T6", "T6 查询与核验记录", [
        auto("记录ID"), t("企业名称"), t("标签"), t("数据源"), t("来源层级"), dt("查询时间"),
        sel("查询结果", ["有", "无", "未查成", "未覆盖"]), t("值/摘要"), t("原文链接"),
        sel("风控状态", ["正常", "验证码", "限频", "封禁"]),
        sel("是否与官方一致", ["一致", "不一致", "无法比对", "不适用"]),
        sel("冲突类型", ["无", "官方未同步", "口径不同", "数据错误", "时点差异"]),
        sel("最终采信", ["是", "否", "暂定"]), sel("结论来源", ["官方", "商业共识", "人工", "暂定"]),
        t("备注"),
    ])

    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    t1_recs, t2_recs, t6_recs = [], [], []
    for e in ents:
        name = e["name"]
        rec = raw.get(name, {})
        counts = {lid: count_for(rec, lid) for lid, _ in FACTORS}
        abnormal_factors = sum(1 for v in counts.values() if v > 0)
        abnormal_total = sum(counts.values())
        status = (rec.get("aiqicha") or {}).get("status") or ""
        lvl = level_for(counts)
        row = {
            "企业名称": name, "统一社会信用代码": e.get("credit_code") or "",
            "当前存续状态": status, "主体类别": ["朗基系"], "与我方关系": ["自有托管"],
            "异常因子数": abnormal_factors, "异常总条数": abnormal_total,
            "当前最高风险": [lvl],
            "备注": "因子为当前状态快照；官方未核验时以天眼查为主",
        }
        for lid, fname in FACTORS:
            row[fname] = counts[lid]
        t1_recs.append(row)

        if abnormal_total > 0:
            positives = [(fname, counts[lid]) for lid, fname in FACTORS if counts[lid] > 0]
            positives.sort(key=lambda x: -x[1])
            t2_recs.append({
                "企业名称": name, "统一社会信用代码": e.get("credit_code") or "",
                "当前存续状态": status, "主体类别": ["朗基系"],
                "异常因子数": abnormal_factors, "异常总条数": abnormal_total,
                "被执行人": counts["L20"], "失信被执行人": counts["L21"],
                "限制高消费": counts["L22"], "终本案件": counts["L23"],
                "裁判文书": counts["L19"], "开庭公告": counts["L18"], "立案信息": counts["L17"],
                "欠税公告": counts["L14"], "经营异常": counts["L11"],
                "股权冻结": counts["L24"], "股权出质": counts["L28"],
                "行政处罚": counts["L13"], "破产": counts["L27"],
                "主要异常摘要": "、".join(f"{n}{v}" for n, v in positives[:8]),
            })

        # T5 basic (only name/status known; rest待补)
        t5_recs = None
        # T6 trace
        for src in ("qcc", "tyc", "qixin"):
            s = rec.get(src) or {}
            for lid, v in (s.get("counts") or {}).items():
                t6_recs.append({
                    "企业名称": name, "标签": FACTOR_NAME.get(lid, lid),
                    "数据源": {"qcc": "企查查", "tyc": "天眼查", "qixin": "启信宝"}[src],
                    "来源层级": "L2 商业", "查询时间": now,
                    "查询结果": "有" if v > 0 else "无",
                    "值/摘要": f"计数={v}", "原文链接": s.get("url") or "",
                    "风控状态": "正常", "是否与官方一致": "无法比对",
                    "冲突类型": "无", "最终采信": "暂定", "结论来源": "暂定",
                    "备注": "全量采集",
                })
        det = rec.get("aiqicha_details") or {}
        for ep, lid in (("abnormalAjax", "L11"), ("stockFreezeAjax", "L24"), ("equityPledgeAjax", "L28")):
            x = det.get(ep) or {}
            if x.get("total") is not None:
                t6_recs.append({
                    "企业名称": name, "标签": FACTOR_NAME.get(lid, lid), "数据源": "爱企查",
                    "来源层级": "L2 商业", "查询时间": now,
                    "查询结果": "有" if x["total"] > 0 else "无",
                    "值/摘要": f"当前{x['total']}条（免费明细接口）", "原文链接": "https://aiqicha.baidu.com/",
                    "风控状态": "正常", "是否与官方一致": "无法比对",
                    "冲突类型": "无", "最终采信": "暂定", "结论来源": "暂定", "备注": ep,
                })

    # T5 rows
    t5_recs = [{
        "企业名称": e["name"], "经营状态": (raw.get(e["name"], {}).get("aiqicha") or {}).get("status") or "",
        "备注": "基础信息/股东及出资待补",
    } for e in ents]

    print("T1", batch(t1, base, t1_recs))
    print("T2", batch(t2, base, t2_recs))
    print("T5", batch(tables["T5"], base, t5_recs))
    # T4
    t4_recs = []
    for lid, fname in FACTORS:
        main, backup, official, prio, note = SOURCE_MAP.get(lid, ("待定", "", "", False, ""))
        t4_recs.append({
            "因子ID": lid, "因子名称": fname, "主数据源": main, "备选源": backup,
            "官方源": official, "官方优先": prio,
            "字段粒度": ["仅计数"] if lid not in ("L11", "L24", "L28") else ["有明细"],
            "备注": note,
        })
    print("T4", batch(tables["T4"], base, t4_recs))
    print("T6", batch(tables["T6"], base, t6_recs))

    out = {"base_token": base, "base_url": base_url_for(s, base), "tables": {k.lower(): v for k, v in tables.items()}}
    (ROOT / "config/feishu_base.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("提示：已写 config/feishu_base.json，请核对后把 base_token 与小写键 tables 同步进 config/runtime.json")
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
