# -*- coding: utf-8 -*-
"""把 coverage_raw.json 的 31 家商业源结果登记进 Base：
- T3 查询与核验记录表（企业×标签×源）
- T1 企业风险监控总表（35 标签列 + 完整度/风险数/缺口）
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import argparse

from common_cfg import require_base_token, settings

IDENTITY = "user"

LABELS = {
    "L11": "11 经营异常", "L12": "12 严重违法失信", "L13": "13 行政处罚", "L14": "14 欠税公告",
    "L15": "15 欠薪劳动争议", "L17": "17 立案信息", "L18": "18 开庭公告", "L19": "19 裁判文书",
    "L20": "20 被执行人", "L21": "21 失信被执行人", "L22": "22 限制高消费", "L23": "23 终本案件",
    "L24": "24 股权冻结", "L25": "25 司法拍卖", "L27": "27 破产受理重整清算", "L28": "28 股权出质",
    "L29": "29 动产抵押", "L30": "30 不动产抵押", "L31": "31 对外担保", "L32": "32 对外投资",
}
SRC_NAME = {"qcc": "企查查", "tyc": "天眼查", "qixin": "启信宝", "aiqicha": "爱企查"}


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


def batch_create(table, recs):
    total = 0
    for i in range(0, len(recs), 200):
        chunk = recs[i:i + 200]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"create_records": chunk}, f, ensure_ascii=False)
            tmp = f.name
        try:
            r = lark("base", "+record-batch-create", "--base-token", BASE, "--table-id", table,
                     "--as", IDENTITY, "--json", f"@{tmp}")
            total += len(r["data"].get("record_id_list") or [])
        finally:
            Path(tmp).unlink(missing_ok=True)
    return total


def batch_update(table, upd):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump({"update_records": upd}, f, ensure_ascii=False)
        tmp = f.name
    try:
        return lark("base", "+record-batch-update", "--base-token", BASE, "--table-id", table,
                    "--as", IDENTITY, "--json", f"@{tmp}")
    finally:
        Path(tmp).unlink(missing_ok=True)


def main():
    global IDENTITY
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--t1-id", default="")
    ap.add_argument("--t3-id", default="")
    args = ap.parse_args()
    s = settings(args.config)
    IDENTITY = s["identity"]
    BASE = require_base_token(s)
    T1 = args.t1_id or s["tables"].get("legacy_t1")
    T3 = args.t3_id or s["tables"].get("legacy_t3")
    if not T1 or not T3:
        raise SystemExit("register_coverage 面向旧版35标签总表/查询核验表结构，请用 --t1-id/--t3-id 或 feishu.tables.legacy_t1/legacy_t3 指定，避免误写当前 T1/T3")
    raw = json.loads(s["raw_path"].read_text(encoding="utf-8"))
    # T1 map
    r = lark("base", "+record-list", "--base-token", BASE, "--table-id", T1, "--as", IDENTITY,
             "--limit", "200", "--format", "json")
    d = r["data"]; fields = d["fields"]; rows = d["data"]; rids = d["record_id_list"]
    idx = {k: i for i, k in enumerate(fields)}
    t1_map = {}
    for rid, row in zip(rids, rows):
        t1_map[row[idx["企业名称"]]] = rid

    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    t3_recs = []
    t1_upd = {}
    covered_labels = set()

    for name, rec in raw.items():
        rid = t1_map.get(name)
        if not rid:
            continue
        # collect per label
        per_label = {}
        for src in ("qcc", "tyc", "qixin"):
            s = rec.get(src) or {}
            counts = s.get("counts") or {}
            for lid, val in counts.items():
                per_label.setdefault(lid, {})[src] = val
                covered_labels.add(lid)
                t3_recs.append({
                    "企业": [{"id": rid}], "标签": LABELS.get(lid, lid), "数据源": [SRC_NAME[src]],
                    "来源层级": ["L2 商业"], "查询时间": now,
                    "查询结果": ["有" if val > 0 else "无"],
                    "值/摘要": f"计数={val}（详情页）", "原文链接": s.get("url") or "",
                    "风控状态": ["正常"], "是否与官方一致": ["无法比对"],
                    "冲突类型": ["无"], "最终采信": ["暂定"], "结论来源": ["暂定"],
                    "备注": "31 家全量初测",
                })
        det = rec.get("aiqicha_details") or {}
        for ep, lid in (("abnormalAjax", "L11"), ("stockFreezeAjax", "L24"), ("equityPledgeAjax", "L28")):
            x = det.get(ep) or {}
            if x.get("total") is not None:
                per_label.setdefault(lid, {})["aiqicha"] = x["total"]
                t3_recs.append({
                    "企业": [{"id": rid}], "标签": LABELS.get(lid, lid), "数据源": ["爱企查"],
                    "来源层级": ["L2 商业"], "查询时间": now,
                    "查询结果": ["有" if x["total"] > 0 else "无"],
                    "值/摘要": f"当前{x['total']}条（免费明细接口）",
                    "原文链接": "https://aiqicha.baidu.com/", "风控状态": ["正常"],
                    "是否与官方一致": ["无法比对"], "冲突类型": ["无"], "最终采信": ["暂定"],
                    "结论来源": ["暂定"], "备注": ep,
                })
        j = det.get("judicialAjax") or {}
        if j.get("total") is not None:
            t3_recs.append({
                "企业": [{"id": rid}], "标签": "司法案件总量", "数据源": ["爱企查"],
                "来源层级": ["L2 商业"], "查询时间": now, "查询结果": ["未查成"],
                "值/摘要": f"total={j.get('total')}；list=null（配额墙）",
                "原文链接": "https://aiqicha.baidu.com/", "风控状态": ["正常"],
                "是否与官方一致": ["无法比对"], "冲突类型": ["无"], "最终采信": ["暂定"],
                "结论来源": ["暂定"], "备注": "judicialAjax",
            })
        aq = rec.get("aiqicha") or {}
        if aq and "self_risk" in aq:
            t3_recs.append({
                "企业": [{"id": rid}], "标签": "风险总量", "数据源": ["爱企查"], "来源层级": ["L2 商业"],
                "查询时间": now, "查询结果": ["有"],
                "值/摘要": f"自身风险{aq.get('self_risk')}；关联风险{aq.get('union_risk')}",
                "原文链接": "https://aiqicha.baidu.com/", "风控状态": ["正常"],
                "是否与官方一致": ["无法比对"], "冲突类型": ["无"], "最终采信": ["暂定"],
                "结论来源": ["暂定"], "备注": "SSR pageData",
            })

        # T1 update
        upd = {}
        pos = 0
        for lid, vals in per_label.items():
            col = LABELS.get(lid)
            if not col:
                continue
            uniq = set(vals.values())
            srcs = "/".join(SRC_NAME[k] for k in vals)
            if len(uniq) == 1:
                v = next(iter(uniq))
                cell = f"{'有' if v > 0 else '无'}｜{v}｜—｜{srcs}一致｜已核"
                if v > 0:
                    pos += 1
            else:
                detail = "/".join(f"{SRC_NAME[k]}{v}" for k, v in vals.items())
                cell = f"有｜{detail}｜—｜{srcs}｜待核（口径不同）"
                if any(v > 0 for v in vals.values()):
                    pos += 1
            upd[col] = cell
        upd["风险标签数"] = pos
        upd["数据完整度"] = round(len(per_label) / 35 * 100)
        srcs_present = [SRC_NAME[k] for k in ("qcc", "tyc", "qixin", "aiqicha")
                        if rec.get(k) and not (isinstance(rec.get(k), dict) and rec[k].get("error"))]
        upd["来源覆盖"] = f"{len(srcs_present)}/4 商业源（{'/'.join(srcs_present)}）"
        upd["最近核验时间"] = now
        missing = [LABELS[k] for k in LABELS if k not in per_label]
        miss_src = [SRC_NAME[k] for k in ("qcc", "tyc", "qixin", "aiqicha")
                    if not rec.get(k) or (isinstance(rec.get(k), dict) and rec[k].get("error"))]
        parts = []
        if missing: parts.append("未测/未覆盖：" + "、".join(missing))
        if miss_src: parts.append("源受限：" + "/".join(miss_src))
        upd["缺口清单"] = "；".join(parts)
        # 初判最高风险
        def g(lid):
            return max(per_label.get(lid, {}).values()) if per_label.get(lid) else 0
        if g("L27") > 0 or g("L21") > 0 or g("L24") > 0:
            lvl = "P0"
        elif g("L20") > 0 or g("L22") > 0 or g("L23") > 0 or g("L14") > 0:
            lvl = "P1"
        elif pos > 0:
            lvl = "P2"
        else:
            lvl = "无"
        upd["当前最高风险"] = [lvl]
        aq = rec.get("aiqicha") or {}
        if aq.get("status"):
            upd["当前存续状态"] = aq["status"]
            upd["状态来源"] = "爱企查"
        t1_upd[rid] = upd

    n3 = batch_create(T3, t3_recs) if t3_recs else 0
    print("T3 created", n3)
    # split T1 update into chunks of 50 (field map large)
    keys = list(t1_upd.keys())
    for i in range(0, len(keys), 50):
        chunk = {k: t1_upd[k] for k in keys[i:i + 50]}
        batch_update(T1, chunk)
    print("T1 updated", len(t1_upd), "covered labels", len(covered_labels))


if __name__ == "__main__":
    main()
