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
import sys

RAW = ROOT / "data" / "coverage_raw.json"
SNAP_DIR = ROOT / "data" / "snapshots"
BASE = ""
T3 = ""
IDENTITY = "user"

if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from common_cfg import require_base_token, require_table, settings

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


def source_for(rec, lid):
    for src in ("tyc", "qixin", "qcc"):
        v = ((rec.get(src) or {}).get("counts") or {}).get(lid)
        if v is not None:
            return src
    det = rec.get("aiqicha_details") or {}
    ep = {"L11": "abnormalAjax", "L24": "stockFreezeAjax", "L28": "equityPledgeAjax"}.get(lid)
    if ep and (det.get(ep) or {}).get("total") is not None:
        return "aiqicha"
    return ""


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


def link_for(rec, lid):
    src = source_for(rec, lid)
    if not src:
        return ""
    if src == "aiqicha":
        pid = (rec.get("aiqicha") or {}).get("pid")
        return f"https://aiqicha.baidu.com/company_detail_{pid}" if pid else "https://aiqicha.baidu.com/"
    return (rec.get(src) or {}).get("url") or ""


def _norm_name(x):
    return " ".join((x or "").split())


ROLE = {"受益所有人", "实际控制人", "控股股东", "法定代表人", "大股东", "最终受益人", "疑似实际控制人"}


def _clean_sh_name(x):
    toks = [t for t in _norm_name(x).split(" ") if t]
    comp = [t for t in toks if any(k in t for k in ("公司", "企业", "合伙"))]
    if comp:
        return max(comp, key=len)
    names = [t for t in toks if len(t) in (2, 3, 4) and all("\u4e00" <= ch <= "\u9fff" for ch in t) and t not in ROLE and "天眼" not in t and "风险" not in t]
    if names:
        return max(names, key=len)
    return toks[0] if toks else ""


def current_state(raw):
    st = {}
    for name, rec in raw.items():
        b = rec.get("tyc_basic") or {}
        sh = {}
        for x in b.get("shareholders") or []:
            nm = _clean_sh_name(x.get("name"))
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
    global RAW, SNAP_DIR, BASE, T3, IDENTITY
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--no-t3", action="store_true",
                    help="只计算计数/快照 diff 并落本地 data/today_count_diff.json 与当日基线快照，不写飞书 T3（T3 由 registrar 唯一写入）")
    args = ap.parse_args()
    s = settings(args.config)
    IDENTITY = s["identity"]
    BASE = require_base_token(s)
    T3 = require_table(s, "t3")
    RAW = s["raw_path"]
    SNAP_DIR = s["snap_dir"]
    raw = json.loads(RAW.read_text(encoding="utf-8"))
    cur = current_state(raw)
    SNAP_DIR.mkdir(parents=True, exist_ok=True)
    today = date.today().isoformat()
    snaps = sorted(p for p in SNAP_DIR.glob("*.json") if p.stem < today)
    if not snaps:
        (SNAP_DIR / f"{today}.json").write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        if args.no_t3:
            diff_file = Path(RAW).parent / "today_count_diff.json"
            diff_file.parent.mkdir(parents=True, exist_ok=True)
            diff_file.write_text(json.dumps({"day": today, "prev_snapshot": "", "items": []}, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
        print("baseline saved", today, "entities", len(cur))
        return
    prev = json.loads(snaps[-1].read_text(encoding="utf-8"))
    for _n, _s in prev.items():
        if isinstance(_s, dict) and isinstance(_s.get("shareholders"), dict):
            _s["shareholders"] = {_clean_sh_name(k): v for k, v in _s["shareholders"].items() if _clean_sh_name(k)}
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    per = {name: [] for name in cur}
    for name, c in cur.items():
        p = prev.get(name) or {}
        pc = p.get("counts") or {}
        events = per[name]
        for lid, _ in FACTORS:
            old = int(pc.get(lid) or 0)
            new = int(c["counts"].get(lid) or 0)
            if new > old:
                events.append({
                    "日期": now, "新增日期": f"{today} 00:00", "企业名称": name, "统一社会信用代码": c.get("credit_code") or "",
                    "事件一级": [category_for(lid)], "事件二级": NAME[lid],
                    "事件摘要": f"{NAME[lid]} 新增 {new - old} 条（{old} → {new}）",
                    "因子编号": lid[1:], "今日新增数": new - old,
                    "变动前": str(old), "变动后": str(new), "严重度": [severity_for(lid)],
                    "对我方影响": "待补我方关系后判断", "建议动作": "核实明细并评估对我方债权/担保/项目的影响",
                    "处置状态": ["待确认"], "备注": f"计数对比 {snaps[-1].stem}（计数变动，明细待补）",
                    "原文链接": link_for(raw.get(name) or {}, lid),
                })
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
                events.append({
                    "日期": now, "新增日期": f"{today} 00:00", "企业名称": name, "统一社会信用代码": c.get("credit_code") or "",
                    "事件一级": ["股权变更"], "事件二级": "股东/持股比例变更",
                    "事件摘要": "股东变化：" + "；".join(parts),
                    "变动前": "；".join(f"{k}({v})" for k, v in psh.items())[:400],
                    "变动后": "；".join(f"{k}({v})" for k, v in csh.items())[:400],
                    "严重度": ["P1"], "对我方影响": "可能涉及控制权/偿债主体变化，需核查新股东与担保",
                    "建议动作": "核实变更记录/工商登记，评估逃废债与担保效力", "处置状态": ["待确认"],
                    "备注": f"股东快照对比 {snaps[-1].stem}",
                })
        if p.get("legal_person") and c.get("legal_person") and p["legal_person"] != c["legal_person"]:
            events.append({
                "日期": now, "新增日期": f"{today} 00:00", "企业名称": name, "统一社会信用代码": c.get("credit_code") or "",
                "事件一级": ["股权变更"], "事件二级": "法定代表人变更",
                "事件摘要": f"法定代表人变更：{p['legal_person']} → {c['legal_person']}",
                "变动前": p["legal_person"], "变动后": c["legal_person"], "严重度": ["P1"],
                "对我方影响": "责任主体变化，需核查合同/担保签署与追索对象",
                "建议动作": "核实变更登记，评估合同履行与担保效力", "处置状态": ["待确认"],
                "备注": f"基础信息对比 {snaps[-1].stem}",
            })
        if p.get("reg_capital") is not None and c.get("reg_capital") is not None and p["reg_capital"] != c["reg_capital"]:
            down = c["reg_capital"] < p["reg_capital"]
            events.append({
                "日期": now, "新增日期": f"{today} 00:00", "企业名称": name, "统一社会信用代码": c.get("credit_code") or "",
                "事件一级": ["股权变更"], "事件二级": "注册资本变更",
                "事件摘要": f"注册资本变更：{p['reg_capital']} 万 → {c['reg_capital']} 万",
                "变动前": str(p["reg_capital"]), "变动后": str(c["reg_capital"]),
                "严重度": ["P1" if down else "P2"],
                "对我方影响": "减资可能降低偿债能力，增资为正面信号" if down else "增资，关注实际到位",
                "建议动作": "核实变更登记与实缴情况", "处置状态": ["待确认"],
                "备注": f"基础信息对比 {snaps[-1].stem}",
            })
        if p.get("status") and c.get("status") and p["status"] != c["status"]:
            events.append({
                "日期": now, "新增日期": f"{today} 00:00", "企业名称": name, "统一社会信用代码": c.get("credit_code") or "",
                "事件一级": ["主体资格"], "事件二级": "存续状态",
                "事件摘要": f"存续状态变更：{p['status']} → {c['status']}",
                "变动前": p["status"], "变动后": c["status"], "严重度": ["P0"],
                "对我方影响": "主体资格变化，需核查债权追索/送达对象", "建议动作": "核实登记状态并评估追索方案",
                "处置状态": ["待确认"], "备注": f"对比 {snaps[-1].stem}",
            })
    if args.no_t3:
        # 只导出计数/快照 diff 观测供 registrar 合并 T3，绝不直接写飞书 T3
        flat_items = [ev for evs in per.values() for ev in evs]
        (SNAP_DIR / f"{today}.json").write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
        diff_file = Path(RAW).parent / "today_count_diff.json"
        diff_file.parent.mkdir(parents=True, exist_ok=True)
        diff_file.write_text(
            json.dumps({"day": today, "prev_snapshot": snaps[-1].stem, "items": flat_items},
                       ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"count diff saved to {diff_file} items={len(flat_items)} (no T3 write; T3 owned by registrar)")
        return

    # delete today's existing rows (idempotent rerun)
    ids_today = []
    try:
        for off in range(0, 5000, 200):
            r = lark("base", "+record-list", "--base-token", BASE, "--table-id", T3, "--as", IDENTITY, "--limit", "200", "--offset", str(off), "--format", "json")
            d = r["data"]; f = d["fields"]; idx = {k: i for i, k in enumerate(f)}
            if not d["data"]:
                break
            for rid, row in zip(d["record_id_list"], d["data"]):
                dt = str(row[idx.get("日期", 0)] or "")[:10]
                if dt == today:
                    ids_today.append(rid)
            if len(d["data"]) < 200:
                break
        for i in range(0, len(ids_today), 100):
            lark("base", "+record-delete", "--base-token", BASE, "--table-id", T3, "--as", IDENTITY, "--json", json.dumps({"record_id_list": ids_today[i:i+100]}), "--yes")
    except Exception as e:  # noqa: BLE001
        print("delete today skip", str(e)[:100])
    rows = []
    new_count = 0
    order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
    for name, c in cur.items():
        evs = per.get(name) or []
        if not evs:
            continue
        if len(evs) == 1:
            ev = evs[0]; ev["今日状态"] = ["有新增"]; new_count += 1; rows.append(ev); continue
        cats = [e.get("事件一级", ["其他"])[0] for e in evs]
        sevs = [e.get("严重度", ["P2"])[0] for e in evs]
        sev = sorted(sevs, key=lambda x: order.get(x, 9))[0]
        summary = "；".join(f"{i+1}) {e.get('事件摘要','')}" for i, e in enumerate(evs))[:900]
        impacts = "；".join(dict.fromkeys(e.get("对我方影响", "") for e in evs if e.get("对我方影响")))[:400]
        actions = "；".join(dict.fromkeys(e.get("建议动作", "") for e in evs if e.get("建议动作")))[:400]
        rows.append({
            "日期": now, "新增日期": f"{today} 00:00", "企业名称": name,
            "统一社会信用代码": c.get("credit_code") or "",
            "今日状态": ["有新增"],
            "事件一级": [cats[0] if len(set(cats)) == 1 else "其他"],
            "事件二级": f"当日多项新增（{len(evs)}项）",
            "事件摘要": summary, "严重度": [sev],
            "对我方影响": impacts, "建议动作": actions, "处置状态": ["待确认"],
            "备注": f"当日新增 {len(evs)} 项（公司级汇总）",
        })
        new_count += 1
    if not rows:
        rows.append({"日期": f"{today} 00:00", "企业名称": "今日无任何公司新增", "统一社会信用代码": "",
                     "今日状态": ["今日无新增"], "事件摘要": "今日无任何公司新增", "备注": "每日记录：今日无任何公司新增"})
    if rows:
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"create_records": rows}, f, ensure_ascii=False); tmp = f.name
        try:
            res = lark("base", "+record-batch-create", "--base-token", BASE, "--table-id", T3, "--as", IDENTITY, "--json", f"@{tmp}")
            print("daily rows", len(res["data"].get("record_id_list") or []), "with new", new_count)
        finally:
            Path(tmp).unlink(missing_ok=True)
    (SNAP_DIR / f"{today}.json").write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    print("snapshot saved", today)


if __name__ == "__main__":
    main()
