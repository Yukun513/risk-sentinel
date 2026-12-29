# -*- coding: utf-8 -*-
"""每日新增异常 diff：对比上一份快照与当前 coverage_raw，写入 T3 每日新增异常表。

首日只建基线，不写新增；次日开始按因子计数增量与状态变更生成记录。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import argparse

from common_cfg import require_base_token, require_table, settings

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
NAME = dict(FACTORS)


def _cmd():
    node = shutil.which("node") or "node"
    runjs = Path.home() / "AppData/Roaming/npm/node_modules/@larksuite/cli/scripts/run.js"
    return [node, str(runjs)] if runjs.exists() else [shutil.which("lark-cli.cmd") or "lark-cli.cmd"]


def lark(*args):
    p = subprocess.run([*_cmd(), *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    d = json.loads(p.stdout)
    if not d.get("ok"):
        raise RuntimeError(json.dumps(d.get("error"), ensure_ascii=False)[:300])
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


def _norm_name(x):
    return " ".join((x or "").split())


def current_state(raw):
    st = {}
    for name, rec in raw.items():
        b = rec.get("tyc_basic") or {}
        sh = {}
        for x in b.get("shareholders") or []:
            nm = _norm_name(x.get("name"))
            if nm:
                sh[nm] = x.get("ratio") or ""
        st[name] = {
            "counts": {lid: count_for(rec, lid) for lid, _ in FACTORS},
            "status": (rec.get("aiqicha") or {}).get("status") or b.get("status") or "",
            "credit_code": b.get("credit_code") or "",
            "shareholders": sh,
            "legal_person": b.get("legal_person") or "",
            "reg_capital": b.get("reg_capital"),
            "ent_type": b.get("ent_type") or "",
        }
    return st


def category_for(lid):
    if lid == "L27": return "破产"
    if lid in ("L11", "L12", "L13"): return "其他"
    if lid in ("L14", "L15"): return "税务"
    if lid in ("L28", "L29", "L30", "L31"): return "担保抵押"
    if lid in ("L17", "L18", "L19", "L20", "L21", "L22", "L23", "L24", "L25"): return "司法执行"
    return "其他"


def severity_for(lid):
    if lid in ("L26", "L27", "L20", "L21", "L24", "L25"): return "P0"
    if lid in ("L22", "L23", "L13", "L14", "L11", "L12", "L28", "L29", "L30", "L31"): return "P1"
    return "P2"


def main():
    global IDENTITY
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    args = ap.parse_args()
    s = settings(args.config)
    IDENTITY = s["identity"]
    BASE = require_base_token(s)
    T3 = require_table(s, "t3")
    raw = json.loads(s["raw_path"].read_text(encoding="utf-8"))
    SNAP_DIR = s["snap_dir"]
    cur = current_state(raw)
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    today = date.today().isoformat()
    snaps = sorted(p for p in SNAP_DIR.glob("*.json") if p.stem < today)
    if not snaps:
        (SNAP_DIR / f"{today}.json").write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        print("baseline saved", today, "entities", len(cur))
        return
    prev = json.loads(snaps[-1].read_text(encoding="utf-8"))
    recs = []
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    for name, c in cur.items():
        p = prev.get(name) or {}
        pc = p.get("counts") or {}
        for lid, _ in FACTORS:
            old = int(pc.get(lid) or 0)
            new = int(c["counts"].get(lid) or 0)
            if new > old:
                recs.append({
                    "日期": now, "企业名称": name, "统一社会信用代码": c.get("credit_code") or "",
                    "事件一级": [category_for(lid)], "事件二级": NAME[lid],
                    "事件摘要": f"{NAME[lid]} 新增 {new - old} 条（{old} → {new}）",
                    "变动前": str(old), "变动后": str(new), "严重度": [severity_for(lid)],
                    "对我方影响": "待补我方关系后判断", "建议动作": "核实明细并评估对我方债权/担保/项目的影响",
                    "处置状态": ["待确认"], "备注": f"计数对比 {snaps[-1].stem}",
                })
        # 股东变化
        psh = p.get("shareholders") or {}
        csh = c.get("shareholders") or {}
        if psh or csh:
            added = [k for k in csh if k not in psh]
            removed = [k for k in psh if k not in csh]
            changed = [k for k in csh if k in psh and csh[k] != psh[k]]
            if added or removed or changed:
                parts = []
                if added: parts.append("新增：" + "、".join(added))
                if removed: parts.append("退出：" + "、".join(removed))
                if changed: parts.append("比例变化：" + "、".join(f"{k} {psh[k]}→{csh[k]}" for k in changed))
                recs.append({
                    "日期": now, "企业名称": name, "统一社会信用代码": c.get("credit_code") or "",
                    "事件一级": ["股权变更"], "事件二级": "股东/持股比例变更",
                    "事件摘要": "股东变化：" + "；".join(parts),
                    "变动前": "；".join(f"{k}({v})" for k, v in psh.items())[:400],
                    "变动后": "；".join(f"{k}({v})" for k, v in csh.items())[:400],
                    "严重度": ["P1"], "对我方影响": "可能涉及控制权/偿债主体变化，需核查新股东与担保",
                    "建议动作": "核实变更记录/工商登记，评估逃废债与担保效力", "处置状态": ["待确认"],
                    "备注": f"股东快照对比 {snaps[-1].stem}",
                })
        # 法定代表人 / 注册资本
        if p.get("legal_person") and c.get("legal_person") and p["legal_person"] != c["legal_person"]:
            recs.append({
                "日期": now, "企业名称": name, "统一社会信用代码": c.get("credit_code") or "",
                "事件一级": ["股权变更"], "事件二级": "法定代表人变更",
                "事件摘要": f"法定代表人变更：{p['legal_person']} → {c['legal_person']}",
                "变动前": p["legal_person"], "变动后": c["legal_person"], "严重度": ["P1"],
                "对我方影响": "责任主体变化，需核查合同/担保签署与追索对象",
                "建议动作": "核实变更登记，评估合同履行与担保效力", "处置状态": ["待确认"],
                "备注": f"基础信息对比 {snaps[-1].stem}",
            })
        if p.get("reg_capital") is not None and c.get("reg_capital") is not None and p["reg_capital"] != c["reg_capital"]:
            down = c["reg_capital"] < p["reg_capital"]
            recs.append({
                "日期": now, "企业名称": name, "统一社会信用代码": c.get("credit_code") or "",
                "事件一级": ["股权变更"], "事件二级": "注册资本变更",
                "事件摘要": f"注册资本变更：{p['reg_capital']} 万 → {c['reg_capital']} 万",
                "变动前": str(p["reg_capital"]), "变动后": str(c["reg_capital"]),
                "严重度": ["P1" if down else "P2"],
                "对我方影响": "减资可能降低偿债能力，增资为正面信号" if down else "增资，关注实际到位",
                "建议动作": "核实变更登记与实缴情况", "处置状态": ["待确认"],
                "备注": f"基础信息对比 {snaps[-1].stem}",
            })
        if p.get("status") and c.get("status") and p["status"] != c["status"]:
            recs.append({
                "日期": now, "企业名称": name, "统一社会信用代码": c.get("credit_code") or "",
                "事件一级": ["主体资格"], "事件二级": "存续状态",
                "事件摘要": f"存续状态变更：{p['status']} → {c['status']}",
                "变动前": p["status"], "变动后": c["status"], "严重度": ["P0"],
                "对我方影响": "主体资格变化，需核查债权追索/送达对象", "建议动作": "核实登记状态并评估追索方案",
                "处置状态": ["待确认"], "备注": f"对比 {snaps[-1].stem}",
            })
    if recs:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"create_records": recs}, f, ensure_ascii=False)
            tmp = f.name
        try:
            r = lark("base", "+record-batch-create", "--base-token", BASE, "--table-id", T3,
                     "--as", IDENTITY, "--json", f"@{tmp}")
            print("new records", len(r["data"].get("record_id_list") or []))
        finally:
            Path(tmp).unlink(missing_ok=True)
    else:
        print("no new abnormalities")
    (SNAP_DIR / f"{today}.json").write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    print("snapshot saved", today)


if __name__ == "__main__":
    main()
