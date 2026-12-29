# -*- coding: utf-8 -*-
"""按方案 v2 改造现有 Base（不改链接）：
- T1/T2 补 最近重大事件/是否需行动/股东结构摘要 等
- T3 每日新增改为事件级字段
- T7 改名 T2a 异常明细，补 影响/建议/严重度/状态
- 新增 T8 我方关联信息
- 朗鸿 5 条欠税补影响/建议并挂到 T2
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import argparse

from common_cfg import require_base_token, require_table, settings

IDENTITY = "user"
BASE = ""

FACTORS = [
    ("L01", "企业名称变更"), ("L02", "注册地址变更"), ("L03", "经营范围变更"), ("L04", "注册资本变更"),
    ("L05", "实缴资本变更"), ("L06", "法定代表人变更"), ("L07", "主要人员变更"), ("L08", "股东变更"),
    ("L09", "实控人变更"), ("L10", "经营状态变更"), ("L11", "经营异常"), ("L12", "严重违法失信"),
    ("L13", "行政处罚"), ("L14", "欠税公告"), ("L15", "欠薪劳动争议"), ("L16", "抽查检查异常"),
    ("L17", "立案信息"), ("L18", "开庭公告"), ("L19", "裁判文书"), ("L20", "被执行人"),
    ("L21", "失信被执行人"), ("L22", "限制高消费"), ("L23", "终本案件"), ("L24", "股权冻结"),
    ("L25", "司法拍卖"), ("L26", "破产申请"), ("L27", "破产受理重整清算"), ("L28", "股权出质"),
    ("L29", "动产抵押"), ("L30", "不动产抵押"), ("L31", "对外担保"), ("L32", "对外投资"),
    ("L33", "债券违约"), ("L34", "商票逾期"), ("L35", "评级下调/实控人风险"),
]


def _cmd():
    node = shutil.which("node") or "node"
    runjs = Path.home() / "AppData/Roaming/npm/node_modules/@larksuite/cli/scripts/run.js"
    return [node, str(runjs)] if runjs.exists() else [shutil.which("lark-cli.cmd") or "lark-cli.cmd"]


def lark(*a):
    p = subprocess.run([*_cmd(), *a], capture_output=True, text=True, encoding="utf-8", errors="replace")
    d = json.loads(p.stdout)
    if not d.get("ok"):
        raise RuntimeError(json.dumps(d.get("error"), ensure_ascii=False)[:400])
    return d


def add_fields(tid, fields):
    return lark("base", "+field-create", "--base-token", BASE, "--table-id", tid, "--as", IDENTITY,
                "--json", json.dumps(fields, ensure_ascii=False))


def count_for(rec, lid):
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
    global IDENTITY, BASE
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--t7-id", default="")
    args = ap.parse_args()
    s = settings(args.config)
    IDENTITY = s["identity"]
    BASE = require_base_token(s)
    T1 = require_table(s, "t1")
    T2 = require_table(s, "t2")
    T3 = require_table(s, "t3")
    T7 = require_table(s, "t7", args.t7_id)
    raw = json.loads((ROOT / "data/coverage_raw.json").read_text(encoding="utf-8"))

    # 1. add fields
    add_fields(T1, [
        {"name": "股东结构摘要", "type": "text"},
        {"name": "最近重大事件", "type": "text"},
        {"name": "是否需行动", "type": "select", "multiple": False, "options": [{"name": "是"}, {"name": "否"}, {"name": "待核"}]},
        {"name": "责任跟进人", "type": "user", "multiple": True},
    ])
    add_fields(T2, [
        {"name": "最近重大事件", "type": "text"},
        {"name": "是否需行动", "type": "select", "multiple": False, "options": [{"name": "是"}, {"name": "否"}, {"name": "待核"}]},
        {"name": "当前最高风险", "type": "select", "multiple": False, "options": [{"name": "P0"}, {"name": "P1"}, {"name": "P2"}, {"name": "P3"}, {"name": "无"}]},
        {"name": "责任跟进人", "type": "user", "multiple": True},
        {"name": "异常明细", "type": "link", "link_table": T7},
    ])
    # T3 event-level fields
    add_fields(T3, [
        {"name": "事件一级", "type": "select", "multiple": False, "options": [{"name": "破产"}, {"name": "股权变更"}, {"name": "司法执行"}, {"name": "主体资格"}, {"name": "税务"}, {"name": "担保抵押"}, {"name": "其他"}]},
        {"name": "事件二级", "type": "text"},
        {"name": "事件摘要", "type": "text"},
        {"name": "变动前", "type": "text"},
        {"name": "变动后", "type": "text"},
        {"name": "严重度", "type": "select", "multiple": False, "options": [{"name": "P0"}, {"name": "P1"}, {"name": "P2"}, {"name": "P3"}]},
        {"name": "对我方影响", "type": "text"},
        {"name": "建议动作", "type": "text"},
        {"name": "原文链接", "type": "text", "style": {"type": "url"}},
        {"name": "处置状态", "type": "select", "multiple": False, "options": [{"name": "待确认"}, {"name": "已确认"}, {"name": "忽略"}, {"name": "转处置"}, {"name": "已处置"}, {"name": "已闭环"}]},
    ])
    # T7 additions
    add_fields(T7, [
        {"name": "事件一级", "type": "select", "multiple": False, "options": [{"name": "破产"}, {"name": "股权变更"}, {"name": "司法执行"}, {"name": "主体资格"}, {"name": "税务"}, {"name": "担保抵押"}, {"name": "其他"}]},
        {"name": "事件二级", "type": "text"},
        {"name": "严重度", "type": "select", "multiple": False, "options": [{"name": "P0"}, {"name": "P1"}, {"name": "P2"}, {"name": "P3"}]},
        {"name": "对我方影响", "type": "text"},
        {"name": "建议动作", "type": "text"},
        {"name": "处置状态", "type": "select", "multiple": False, "options": [{"name": "待确认"}, {"name": "已确认"}, {"name": "忽略"}, {"name": "转处置"}, {"name": "已处置"}, {"name": "已闭环"}]},
    ])

    # 2. rename T7
    try:
        lark("base", "+table-update", "--base-token", BASE, "--table-id", T7, "--as", IDENTITY, "--name", "T2a 异常明细")
        print("renamed T7 -> T2a 异常明细")
    except Exception as e:
        print("rename skip", e)

    # 3. delete old T3 fields (empty table)
    for f in ("异常因子", "新增条数", "变动说明"):
        try:
            lark("base", "+field-delete", "--base-token", BASE, "--table-id", T3, "--as", IDENTITY, "--field-id", f, "--yes")
            print("deleted T3 field", f)
        except Exception as e:
            print("delete skip", f, str(e)[:120])

    # 4. T8 我方关联信息
    r = lark("base", "+table-create", "--base-token", BASE, "--name", "T8 我方关联信息", "--as", IDENTITY, "--fields",
             json.dumps([
                 {"name": "企业名称", "type": "text"},
                 {"name": "统一社会信用代码", "type": "text"},
                 {"name": "主体类别", "type": "select", "multiple": False, "options": [{"name": "朗基系"}, {"name": "合作方"}, {"name": "子公司"}, {"name": "关联项目主体"}, {"name": "其他"}]},
                 {"name": "与我方关系", "type": "select", "multiple": False, "options": [{"name": "自有托管"}, {"name": "合作"}, {"name": "债权"}, {"name": "担保"}, {"name": "其他"}]},
                 {"name": "我方角色", "type": "select", "multiple": False, "options": [{"name": "债权人"}, {"name": "抵押权人"}, {"name": "担保人"}, {"name": "抵押人"}, {"name": "合作方"}, {"name": "项目公司"}, {"name": "待补"}, {"name": "其他"}]},
                 {"name": "关联项目/资产包", "type": "text"},
                 {"name": "敞口金额（万元）", "type": "number"},
                 {"name": "抵押物/担保物", "type": "text"},
                 {"name": "合同/项目负责人", "type": "text"},
                 {"name": "责任跟进人", "type": "user", "multiple": True},
                 {"name": "备注", "type": "text"},
             ], ensure_ascii=False))
    t8 = r["data"]["table"]["id"]
    print("T8", t8)
    t8_recs = [{"企业名称": e["name"], "统一社会信用代码": e.get("credit_code") or "",
                "主体类别": ["朗基系"], "与我方关系": ["自有托管"], "我方角色": ["待补"],
                "备注": "我方角色/敞口/担保物待业务补充"} for e in json.loads(s["watchlist_path"].read_text(encoding="utf-8"))]
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump({"create_records": t8_recs}, f, ensure_ascii=False); tmp = f.name
    lark("base", "+record-batch-create", "--base-token", BASE, "--table-id", t8, "--as", IDENTITY, "--json", f"@{tmp}")
    Path(tmp).unlink(missing_ok=True)

    # 5. update T1/T2
    def summary_text(name, counts):
        if name == "四川朗鸿房地产开发有限公司":
            return "欠税公告5项，合计约5.92亿元（2026-01-12）"
        pos = [(fn, counts[lid]) for lid, fn in FACTORS if counts[lid] > 0]
        pos.sort(key=lambda x: -x[1])
        return "；".join(f"{fn}{v}" for fn, v in pos[:3]) if pos else "暂无异常"

    for table in (T1, T2):
        r = lark("base", "+record-list", "--base-token", BASE, "--table-id", table, "--as", IDENTITY, "--limit", "200", "--format", "json")
        d = r["data"]; f = d["fields"]; rows = d["data"]; rids = d["record_id_list"]; idx = {k: i for i, k in enumerate(f)}
        upd = {}
        for rid, row in zip(rids, rows):
            name = row[idx["企业名称"]]
            rec = raw.get(name, {})
            counts = {lid: count_for(rec, lid) for lid, _ in FACTORS}
            lvl = level_for(counts)
            b = rec.get("tyc_basic") or {}
            sh = b.get("shareholders") or []
            main = ""
            if sh:
                main = f"{sh[0].get('name','')}({sh[0].get('ratio','')})"
            full = "；".join(f"{x.get('name','')}({x.get('ratio','')})" for x in sh[:10])[:500]
            need = "是" if lvl in ("P0", "P1") else ("待核" if lvl == "P2" else "否")
            u = {"最近重大事件": summary_text(name, counts), "是否需行动": [need]}
            if table == T1:
                u.update({"主要股东": main, "股东结构摘要": full, "统一社会信用代码": b.get("credit_code") or ""})
            else:
                u["当前最高风险"] = [lvl]
            upd[rid] = u
        for i in range(0, len(upd), 50):
            chunk = dict(list(upd.items())[i:i + 50])
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fp:
                json.dump({"update_records": chunk}, fp, ensure_ascii=False); tmp = fp.name
            lark("base", "+record-batch-update", "--base-token", BASE, "--table-id", table, "--as", IDENTITY, "--json", f"@{tmp}")
            Path(tmp).unlink(missing_ok=True)
        print(table, "updated", len(upd))

    # 6. T7 朗鸿 5 条补影响/建议 + 挂到 T2
    r = lark("base", "+record-list", "--base-token", BASE, "--table-id", T7, "--as", IDENTITY, "--limit", "100", "--format", "json")
    d = r["data"]; f = d["fields"]; rows = d["data"]; rids = d["record_id_list"]; idx = {k: i for i, k in enumerate(f)}
    upd = {}
    for rid, row in zip(rids, rows):
        if row[idx["企业名称"]] == "四川朗鸿房地产开发有限公司":
            upd[rid] = {
                "事件一级": ["税务"], "事件二级": "欠税公告", "严重度": ["P0"],
                "对我方影响": "税收优先于无担保债权，普通债权受偿顺序可能后移；需核查我方抵押物是否覆盖、欠税发生时间与抵押登记先后。我方角色待补。",
                "建议动作": "3日内核对抵押物清单/调取欠税公告原件/重算回收测算；如为担保人核查代偿触发条件。",
                "处置状态": ["待确认"],
            }
    if upd:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fp:
            json.dump({"update_records": upd}, fp, ensure_ascii=False); tmp = fp.name
        lark("base", "+record-batch-update", "--base-token", BASE, "--table-id", T7, "--as", IDENTITY, "--json", f"@{tmp}")
        Path(tmp).unlink(missing_ok=True)
    print("T7 updated", len(upd))
    link_ids = list(upd.keys())
    flt = json.dumps({"logic": "and", "conditions": [["企业名称", "==", "四川朗鸿房地产开发有限公司"]]}, ensure_ascii=False)
    r2 = lark("base", "+record-list", "--base-token", BASE, "--table-id", T2, "--as", IDENTITY, "--filter-json", flt, "--limit", "2", "--format", "json")
    t2rid = r2["data"]["record_id_list"][0]
    upd2 = {t2rid: {"异常明细": [{"id": x} for x in link_ids]}}
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fp:
        json.dump({"update_records": upd2}, fp, ensure_ascii=False); tmp = fp.name
    lark("base", "+record-batch-update", "--base-token", BASE, "--table-id", T2, "--as", IDENTITY, "--json", f"@{tmp}")
    Path(tmp).unlink(missing_ok=True)
    print("T2 linked", t2rid)


if __name__ == "__main__":
    main()
