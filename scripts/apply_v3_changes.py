# -*- coding: utf-8 -*-
"""按用户最新要求在原表修改：
- T1 增加「近期重大事项变化」是/否
- T2 异常总表改为事件级行动树（撤销 T2a 独立表）
  - 迁入朗鸿 5 条欠税明细
  - 其他有异常公司生成 1 条汇总占位行
- 删除 T2 旧计数列与 T1 关联异常明细字段
"""
from __future__ import annotations

import json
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
MAJOR = {"L11", "L12", "L13", "L14", "L15", "L17", "L18", "L19", "L20", "L21", "L22", "L23",
         "L24", "L25", "L26", "L27", "L28", "L29", "L30", "L31"}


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


def category_for(lid):
    if lid in ("L27",):
        return "破产"
    if lid in ("L11", "L12", "L13", "L15"):
        return "税务" if lid == "L15" else "其他"
    if lid == "L14":
        return "税务"
    if lid in ("L28", "L29", "L30", "L31"):
        return "担保抵押"
    if lid in ("L20", "L21", "L22", "L23", "L24", "L25", "L17", "L18", "L19"):
        return "司法执行"
    return "其他"


def batch_create(tid, recs):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump({"create_records": recs}, f, ensure_ascii=False); tmp = f.name
    try:
        return lark("base", "+record-batch-create", "--base-token", BASE, "--table-id", tid, "--as", IDENTITY, "--json", f"@{tmp}")
    finally:
        Path(tmp).unlink(missing_ok=True)


def main():
    global IDENTITY, BASE
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--t2a-id", default="")
    args = ap.parse_args()
    s = settings(args.config)
    IDENTITY = s["identity"]
    BASE = require_base_token(s)
    T1 = require_table(s, "t1")
    T2 = require_table(s, "t2")
    T2A = require_table(s, "t7", args.t2a_id)
    raw = json.loads((ROOT / "data/coverage_raw.json").read_text(encoding="utf-8"))

    # 1. T1 add 近期重大事项变化
    try:
        lark("base", "+field-create", "--base-token", BASE, "--table-id", T1, "--as", IDENTITY,
             "--json", json.dumps([{"name": "近期重大事项变化", "type": "select", "multiple": False,
                                    "options": [{"name": "是"}, {"name": "否"}]}], ensure_ascii=False))
    except Exception as e:
        print("T1 field skip", str(e)[:100])
    r = lark("base", "+record-list", "--base-token", BASE, "--table-id", T1, "--as", IDENTITY, "--limit", "200", "--format", "json")
    d = r["data"]; f = d["fields"]; rows = d["data"]; rids = d["record_id_list"]; idx = {k: i for i, k in enumerate(f)}
    upd = {}
    for rid, row in zip(rids, rows):
        name = row[idx["企业名称"]]
        rec = raw.get(name, {})
        counts = {lid: count_for(rec, lid) for lid, _ in FACTORS}
        recent = "是" if any(counts.get(k, 0) > 0 for k in MAJOR) else "否"
        upd[rid] = {"近期重大事项变化": [recent]}
    for i in range(0, len(upd), 50):
        chunk = dict(list(upd.items())[i:i + 50])
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fp:
            json.dump({"update_records": chunk}, fp, ensure_ascii=False); tmp = fp.name
        lark("base", "+record-batch-update", "--base-token", BASE, "--table-id", T1, "--as", IDENTITY, "--json", f"@{tmp}")
        Path(tmp).unlink(missing_ok=True)
    print("T1 updated", len(upd))

    # 2. read T2a details
    t2a_rows = []
    try:
        ra = lark("base", "+record-list", "--base-token", BASE, "--table-id", T2A, "--as", IDENTITY, "--limit", "200", "--format", "json")
        da = ra["data"]; fa = da["fields"]; idxa = {k: i for i, k in enumerate(fa)}
        for row in da["data"]:
            t2a_rows.append({k: row[i] for k, i in idxa.items() if i < len(row)})
        print("T2a rows", len(t2a_rows))
    except Exception as e:
        print("read T2a fail", e)

    # 3. add event fields to T2
    add_fields = [
        {"name": "事件ID", "type": "auto_number"},
        {"name": "与我方关系", "type": "select", "multiple": False, "options": [{"name": "自有托管"}, {"name": "合作"}, {"name": "债权"}, {"name": "担保"}, {"name": "其他"}]},
        {"name": "事件日期", "type": "datetime"},
        {"name": "事件一级", "type": "select", "multiple": False, "options": [{"name": "破产"}, {"name": "股权变更"}, {"name": "司法执行"}, {"name": "主体资格"}, {"name": "税务"}, {"name": "担保抵押"}, {"name": "其他"}]},
        {"name": "事件二级", "type": "text"},
        {"name": "事件摘要", "type": "text"},
        {"name": "变动前", "type": "text"},
        {"name": "变动后", "type": "text"},
        {"name": "涉及金额", "type": "number"},
        {"name": "案号/文号", "type": "text"},
        {"name": "法院/机关", "type": "text"},
        {"name": "严重度", "type": "select", "multiple": False, "options": [{"name": "P0"}, {"name": "P1"}, {"name": "P2"}, {"name": "P3"}]},
        {"name": "对我方影响", "type": "text"},
        {"name": "建议动作", "type": "text"},
        {"name": "原文链接", "type": "text", "style": {"type": "url"}},
        {"name": "处置状态", "type": "select", "multiple": False, "options": [{"name": "待确认"}, {"name": "已确认"}, {"name": "忽略"}, {"name": "转处置"}, {"name": "已处置"}, {"name": "已闭环"}]},
    ]
    try:
        lark("base", "+field-create", "--base-token", BASE, "--table-id", T2, "--as", IDENTITY, "--json", json.dumps(add_fields, ensure_ascii=False))
        print("T2 fields added")
    except Exception as e:
        print("T2 add fields err", str(e)[:150])

    # 4. delete old T2 records
    r2 = lark("base", "+record-list", "--base-token", BASE, "--table-id", T2, "--as", IDENTITY, "--limit", "200", "--format", "json")
    d2 = r2["data"]; rids = d2["record_id_list"]
    for i in range(0, len(rids), 100):
        lark("base", "+record-delete", "--base-token", BASE, "--table-id", T2, "--as", IDENTITY,
             "--json", json.dumps({"record_id_list": rids[i:i + 100]}), "--yes")
    print("T2 old rows deleted", len(rids))

    # 5. build new event rows
    now = "2026-12-28 16:00"
    new_rows = []
    # 朗鸿 detail from T2a
    for x in t2a_rows:
        if x.get("企业名称") != "四川朗鸿房地产开发有限公司":
            continue
        new_rows.append({
            "企业名称": x.get("企业名称"), "统一社会信用代码": x.get("统一社会信用代码"),
            "当前存续状态": "开业", "主体类别": ["朗基系"], "与我方关系": ["自有托管"],
            "事件日期": x.get("发生日期"), "事件一级": x.get("事件一级") or ["税务"],
            "事件二级": x.get("事件二级") or "欠税公告", "事件摘要": x.get("标题/摘要") or "",
            "涉及金额": x.get("金额（元）"), "法院/机关": x.get("机关/法院") or "",
            "严重度": x.get("严重度") or ["P1"], "对我方影响": x.get("对我方影响") or "",
            "建议动作": x.get("建议动作") or "", "原文链接": x.get("原文链接") or "",
            "处置状态": x.get("处置状态") or ["待确认"], "备注": "来自欠税公告明细",
        })
    # other companies summary placeholder
    ents = json.loads(s["watchlist_path"].read_text(encoding="utf-8"))
    for e in ents:
        name = e["name"]
        if name == "四川朗鸿房地产开发有限公司":
            continue
        rec = raw.get(name, {})
        counts = {lid: count_for(rec, lid) for lid, _ in FACTORS}
        pos = [(lid, fn, counts[lid]) for lid, fn in FACTORS if counts[lid] > 0]
        if not pos:
            continue
        pos.sort(key=lambda x: -x[2])
        top = pos[0][0]
        summary = "；".join(f"{fn}{v}" for _, fn, v in pos[:6])
        lvl = level_for(counts)
        url = ((rec.get("tyc") or {}).get("url") or "")
        new_rows.append({
            "企业名称": name, "统一社会信用代码": e.get("credit_code") or "",
            "当前存续状态": (rec.get("aiqicha") or {}).get("status") or "",
            "主体类别": ["朗基系"], "与我方关系": ["自有托管"],
            "事件一级": [category_for(top)], "事件二级": "多项异常（汇总）",
            "事件摘要": f"主要异常：{summary}（明细待补）", "严重度": [lvl if lvl != "无" else "P3"],
            "对我方影响": "待补我方关系后判断", "建议动作": "核实明细并评估影响",
            "原文链接": url, "处置状态": ["待确认"], "备注": "汇总占位：明细待补",
        })
    print("new T2 rows", len(new_rows))
    batch_create(T2, new_rows)

    # 6. delete T1 link field + T2 obsolete fields
    for tid, field in [(T1, "关联异常明细")]:
        try:
            lark("base", "+field-delete", "--base-token", BASE, "--table-id", tid, "--as", IDENTITY, "--field-id", field, "--yes")
        except Exception as e:
            print("del field skip", field, str(e)[:100])
    for field in ["异常因子数", "异常总条数", "被执行人", "失信被执行人", "限制高消费", "终本案件", "裁判文书",
                  "开庭公告", "立案信息", "欠税公告", "经营异常", "股权冻结", "股权出质", "行政处罚", "破产",
                  "主要异常摘要", "异常明细"]:
        try:
            lark("base", "+field-delete", "--base-token", BASE, "--table-id", T2, "--as", IDENTITY, "--field-id", field, "--yes")
            print("deleted T2 field", field)
        except Exception as e:
            print("del skip", field, str(e)[:80])

    # 7. delete T2a table
    try:
        lark("base", "+table-delete", "--base-token", BASE, "--table-id", T2A, "--as", IDENTITY, "--yes")
        print("T2a table deleted")
    except Exception as e:
        print("delete T2a skip", str(e)[:120])

    # 8. create grouped view on T2
    try:
        rv = lark("base", "+view-create", "--base-token", BASE, "--table-id", T2, "--as", IDENTITY,
                  "--json", json.dumps({"name": "按企业分组（行动树）", "type": "grid"}, ensure_ascii=False))
        vid = rv["data"].get("view", {}).get("id") or rv["data"].get("id")
        print("view", vid)
        if vid:
            lark("base", "+view-set-group", "--base-token", BASE, "--table-id", T2, "--view-id", vid, "--as", IDENTITY,
                 "--json", json.dumps({"group_config": [{"field": "企业名称", "desc": False}, {"field": "事件二级", "desc": False}]}, ensure_ascii=False))
    except Exception as e:
        print("view skip", str(e)[:150])


if __name__ == "__main__":
    main()
