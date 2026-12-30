# -*- coding: utf-8 -*-
"""P0 明细补采：pccz + rmfygg + 爱企查明细接口，逐条写入 T2（去重）。"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

import requests
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
import sys

if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from common_cfg import require_base_token, require_table, settings
from src.common import db as dbm
from src.subagents.verifier import workflow as verifier_workflow

_S = settings()
BASE = require_base_token(_S)
T2 = require_table(_S, "t2")
IDENTITY = _S["identity"]
CDP_URL = _S["cdp_url"]
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36"


def _cmd():
    node = shutil.which("node") or "node"
    runjs = Path.home() / "AppData/Roaming/npm/node_modules/@larksuite/cli/scripts/run.js"
    return [node, str(runjs)] if runjs.exists() else [shutil.which("lark-cli.cmd") or "lark-cli.cmd"]


def lark(*a):
    p = subprocess.run([*_cmd(), *a], capture_output=True, text=True, encoding="utf-8", errors="replace")
    d = json.loads(p.stdout)
    if not d.get("ok"):
        raise RuntimeError(json.dumps(d.get("error"), ensure_ascii=False)[:300])
    return d


PCCZ_ITEM = re.compile(
    r'<li class="clearfix">.*?href="\s*pcgg/ggxq\?id=([a-fA-F0-9]+)"[^>]*title="([^"]+)".*?'
    r'<span class="ajlx">\s*([^<]+?)\s*</span>.*?<span class="date">\s*([^<]+?)\s*</span>.*?<p>([^<]*)</p>',
    re.S,
)


def pccz_search(name):
    out = []
    try:
        r = requests.post(
            "https://pccz.court.gov.cn/pcajxxw/pcgg/gglb",
            data={"lx": "0", "wslx": "0", "ajlx": "", "cbt": name, "pageNum": "1"},
            headers={"User-Agent": UA, "X-Requested-With": "XMLHttpRequest",
                     "Referer": "https://pccz.court.gov.cn/pcajxxw/pcgg/ggdh?lx=0"},
            timeout=25,
        )
        for m in PCCZ_ITEM.finditer(r.text):
            aid, title, ajlx, dt, court = m.groups()
            out.append({"id": aid, "title": title.strip(), "type": ajlx.strip(), "date": dt.strip(),
                        "court": court.strip(), "url": f"https://pccz.court.gov.cn/pcajxxw/pcgg/ggxq?id={aid}"})
    except Exception as e:  # noqa: BLE001
        print("pccz ERR", name, str(e)[:100])
    return out


def rmfygg_search(sess, name):
    out = []
    url = ("https://rmfygg.court.gov.cn/web/rmfyportal/noticeinfo?p_p_id=noticelist_WAR_rmfynoticeListportlet"
           "&p_p_lifecycle=2&p_p_state=normal&p_p_mode=view&p_p_resource_id=initNoticeList"
           "&p_p_cacheability=cacheLevelPage&p_p_col_id=column-1&p_p_col_count=1")
    ao = [{"name": "sEcho", "value": 1}, {"name": "iColumns", "value": 6}, {"name": "sColumns", "value": ",,,,,"},
          {"name": "iDisplayStart", "value": 0}, {"name": "iDisplayLength", "value": 15}]
    ao += [{"name": f"mDataProp_{i}", "value": None} for i in range(6)]
    data = {
        "_noticelist_WAR_rmfynoticeListportlet_content": "",
        "_noticelist_WAR_rmfynoticeListportlet_searchContent": name,
        "_noticelist_WAR_rmfynoticeListportlet_courtParam": "",
        "_noticelist_WAR_rmfynoticeListportlet_IEVersion": "ie",
        "_noticelist_WAR_rmfynoticeListportlet_flag": "click",
        "_noticelist_WAR_rmfynoticeListportlet_noticeTypeVal": "全部",
        "_noticelist_WAR_rmfynoticeListportlet_sourceTypeVal": "全部",
        "_noticelist_WAR_rmfynoticeListportlet_aoData": json.dumps(ao, ensure_ascii=False),
    }
    try:
        r = sess.post(url, data=data, timeout=25)
        d = r.json()
        for x in d.get("data") or []:
            uuid = x.get("uuid") or ""
            out.append({
                "uuid": uuid, "type": x.get("noticeType") or "", "court": x.get("court") or "",
                "date": (x.get("publishDate") or "")[:10], "people": x.get("tosendPeople") or "",
                "content": (x.get("noticeContent") or "")[:300],
                "url": f"https://rmfygg.court.gov.cn/web/rmfyportal/noticedetail?t={uuid}&paramStr={uuid}",
            })
    except Exception as e:  # noqa: BLE001
        print("rmfygg ERR", name, str(e)[:100])
    return out


def aiqicha_lists():
    pw = sync_playwright().start()
    b = pw.chromium.connect_over_cdp(CDP_URL)
    cs = b.contexts[0].cookies()
    b.close(); pw.stop()
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Referer": "https://aiqicha.baidu.com/", "X-Requested-With": "XMLHttpRequest"})
    for c in cs:
        if "baidu.com" in c.get("domain", "") or "aiqicha" in c.get("domain", ""):
            s.cookies.set(c["name"], c["value"], domain=".baidu.com")
    raw = json.loads((ROOT / "data/coverage_raw.json").read_text(encoding="utf-8"))
    res = {}
    for name, rec in raw.items():
        pid = (rec.get("aiqicha") or {}).get("pid")
        if not pid:
            continue
        d = {}
        for ep in ("abnormalAjax", "stockFreezeAjax", "equityPledgeAjax"):
            try:
                r = s.get(f"https://aiqicha.baidu.com/details/{ep}", params={"pid": pid, "page": 1}, timeout=20)
                data = (r.json().get("data") or {})
                d[ep] = data.get("list") or []
            except Exception:
                d[ep] = []
            time.sleep(0.6)
        if any(d.values()):
            res[name] = {"pid": pid, "lists": d}
    return res


def _pccz_factor(typ_or_title: str) -> str:
    s = typ_or_title or ""
    return "26" if ("申请" in s or "审查" in s or "破申" in s) else "27"


def _rmfygg_factor(typ: str) -> str | None:
    t = typ or ""
    if "破产" in t or "清算" in t:
        return "26" if ("申请" in t or "审查" in t) else "27"
    if "拍卖" in t or "变卖" in t:
        return "25"
    if "裁判文书" in t:
        return "19"
    if "执行" in t:
        return "20"
    if "开庭" in t or "传票" in t:
        return "18"
    if "起诉状" in t or "上诉状" in t:
        return "17"
    return None


def _row_source_factor(row: dict) -> tuple[str, str] | None:
    note = row.get("备注") or ""
    sub = row.get("事件二级") or ""
    if "破产网" in note:
        return "pccz", _pccz_factor(sub)
    if "人民法院公告网" in note:
        typ = sub.replace("法院公告（", "").replace("）", "")
        code = _rmfygg_factor(typ)
        return ("rmfygg", code) if code else None
    if "abnormalAjax" in note:
        return "aiqicha_detail", "11"
    if "stockFreezeAjax" in note:
        return "aiqicha_detail", "24"
    if "equityPledgeAjax" in note:
        return "aiqicha_detail", "28"
    return None


def _party_fields(text: str) -> dict:
    import re
    out = {}
    for key, label in (("plaintiff", "原告|上诉人|申请人"), ("defendant", "被告|被上诉人|被申请人|被执行人")):
        m = re.search(rf"(?:{label})\s*[:：]\s*([^；;，,。\n]{{2,60}})", text or "")
        if m:
            out["原告/申请人" if key == "plaintiff" else "被告/被申请人"] = m.group(1).strip()
    m = re.search(r"执行标的(?:金额)?\s*[:：]?\s*([\d,，.]+\s*(?:万)?元?)", text or "")
    if m:
        out["执行标的"] = m.group(1).strip()
    m = re.search(r"(?:标的物|涉及资产|拍卖标的|变卖标的)\s*[:：]\s*([^；;，,。\n]{2,80})", text or "")
    if m:
        out["涉及资产"] = m.group(1).strip()
    return out


def _record_verifier(name: str, fetched: dict[tuple[str, str], int], new_rows: list[dict],
                     run_id: str, day: str, conn) -> None:
    """把本轮官方源事件计数与新事件写入多源核验队列（失败不影响 T2 写入）。"""
    for (src, code), cnt in fetched.items():
        verifier_workflow.record_observation(
            conn, name, code, src, cnt, run_id=run_id, day=day,
            meta={"kind": "official_event_count"},
        )
    evs = []
    for row in new_rows:
        sf = _row_source_factor(row)
        if not sf:
            continue
        src, code = sf
        nk = f"{name}|{src}|{row.get('事件二级')}|{row.get('案号/文号') or ''}|{str(row.get('事件日期') or '')[:10]}"
        evs.append({
            "norm_key": nk, "entity_name": name, "source": src,
            "title": row.get("事件摘要") or row.get("事件二级") or "",
            "occur_date": str(row.get("事件日期") or "")[:10],
            "case_no": row.get("案号/文号") or "",
            "level": (row.get("严重度") or ["P2"])[0],
            "detail": {"factor_code": code},
        })
    if evs:
        verifier_workflow.record_new_events(conn, evs, run_id=run_id, day=day)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--source", default="all", choices=["all", "pccz", "rmfygg", "aiqicha"],
                    help="只跑指定官方/明细源；all=全部")
    ap.add_argument("--entities", default="", help="只补采这些公司（逗号分隔）；空=全部")
    ap.add_argument("--delay", type=float, default=0.0, help="每家公司之间的额外间隔秒数")
    args = ap.parse_args()
    only_entities = {x.strip() for x in (args.entities or "").replace("，", ",").split(",") if x.strip()}
    do_pccz = args.source in ("all", "pccz")
    do_rmfy = args.source in ("all", "rmfygg")
    do_aqc = args.source in ("all", "aiqicha")
    ents = json.loads((ROOT / "data/entities.json").read_text(encoding="utf-8"))
    if only_entities:
        ents = [e for e in ents if e.get("name") in only_entities]
    raw = json.loads((ROOT / "data/coverage_raw.json").read_text(encoding="utf-8"))
    sess = requests.Session(); sess.headers.update({"User-Agent": UA, "Referer": "https://rmfygg.court.gov.cn/web/rmfyportal/noticeinfo"})
    day = time.strftime("%Y-%m-%d")
    run_id = f"official-{day}"
    conn = dbm.connect(_S["db_path"])

    # existing T2 keys
    existing = {}
    for i in range(0, 1000, 200):
        r = lark("base", "+record-list", "--base-token", BASE, "--table-id", T2, "--as", IDENTITY, "--limit", "200", "--offset", str(i), "--format", "json")
        data = r["data"]; f = data["fields"]; idx = {k: j for j, k in enumerate(f)}
        if not data["data"]:
            break
        for row in data["data"]:
            name = row[idx.get("企业名称", 0)]
            existing.setdefault(name, set()).add((
                row[idx.get("事件二级", 0)],
                str(row[idx.get("案号/文号")] or ""),
                str(row[idx.get("事件日期")] or "")[:10],
            ))

    aqc = aiqicha_lists() if do_aqc else {}
    new_rows = []
    for e in ents:
        name = e["name"]; rec = raw.get(name) or {}
        code = (rec.get("tyc_basic") or {}).get("credit_code") or e.get("credit_code") or ""
        status = (rec.get("aiqicha") or {}).get("status") or ""
        keys = existing.get(name, set())
        fetched: dict[tuple[str, str], int] = {}
        before = len(new_rows)

        def bump(src, code, n=1):
            if code:
                fetched[(src, code)] = fetched.get((src, code), 0) + n

        def add(row, k):
            if k in keys:
                return
            keys.add(k); new_rows.append(row)

        for p in (pccz_search(name) if do_pccz else []):
            bump("pccz", _pccz_factor((p.get("type") or "") + " " + (p.get("title") or "")))
            k = ("破产案件公告", p["id"], p["date"])
            add({"企业名称": name, "统一社会信用代码": code, "当前存续状态": status, "主体类别": ["朗基系"], "与我方关系": ["自有托管"],
                 "事件日期": (p["date"] + " 00:00") if p["date"] else "", "事件一级": ["破产"], "事件二级": f"破产公告（{p['type']}）",
                 "事件摘要": p["title"][:200], "法院/机关": p["court"], "严重度": ["P0"],
                 "对我方影响": "可能影响债权申报/受偿顺序", "建议动作": "核实案号、法院与债权申报截止日",
                 "原文链接": p["url"], "处置状态": ["待确认"], "备注": "官方源：破产网",
                 "被告/被申请人": name, "置信度": 95, "是否最新公开": "是"}, k)
        for x in (rmfygg_search(sess, name) if do_rmfy else []):
            typ = x["type"] or "法院公告"
            bump("rmfygg", _rmfygg_factor(typ))
            cat = "破产" if ("破产" in typ or "清算" in typ) else "司法执行"
            k = (f"法院公告（{typ}）", x["uuid"], x["date"])
            add({"企业名称": name, "统一社会信用代码": code, "当前存续状态": status, "主体类别": ["朗基系"], "与我方关系": ["自有托管"],
                 "事件日期": (x["date"] + " 00:00") if x["date"] else "", "事件一级": [cat], "事件二级": f"法院公告（{typ}）",
                 "事件摘要": f"{x['people']}｜{x['content'][:160]}", "法院/机关": x["court"], "严重度": ["P2"],
                 "对我方影响": "需核查是否涉及我方债权/诉讼权利", "建议动作": "核实公告原文与送达/答辩期限",
                 "原文链接": x["url"], "处置状态": ["待确认"], "备注": "官方源：人民法院公告网",
                 **_party_fields(f"{x.get('people','')} {x.get('content','')}"), "置信度": 90,
                 "涉及人员": x.get("people") or "", "是否最新公开": "是"}, k)
        if name in aqc:
            for it in aqc[name]["lists"].get("abnormalAjax") or []:
                bump("aiqicha_detail", "11")
                k = ("经营异常", "", it.get("enterDate") or "")
                add({"企业名称": name, "统一社会信用代码": code, "当前存续状态": status, "主体类别": ["朗基系"], "与我方关系": ["自有托管"],
                     "事件日期": (it.get("enterDate") or "") + " 00:00" if it.get("enterDate") else "", "事件一级": ["信用"], "事件二级": "经营异常",
                     "事件摘要": f"列入原因：{it.get('enterReason','')}｜决定机关：{it.get('authority','')}", "法院/机关": it.get("authority") or "",
                     "严重度": ["P1"], "对我方影响": "经营/信用异常，影响履约能力", "建议动作": "核实异常原因与移出条件",
                     "原文链接": "https://aiqicha.baidu.com/", "处置状态": ["待确认"], "备注": "爱企查 abnormalAjax",
                     "置信度": 80, "是否最新公开": "是"}, k)
            for it in aqc[name]["lists"].get("stockFreezeAjax") or []:
                bump("aiqicha_detail", "24")
                k = ("股权冻结", it.get("notificationNumber") or "", "")
                add({"企业名称": name, "统一社会信用代码": code, "当前存续状态": status, "主体类别": ["朗基系"], "与我方关系": ["自有托管"],
                     "事件一级": ["司法执行"], "事件二级": "股权冻结", "案号/文号": it.get("notificationNumber") or "",
                     "事件摘要": f"被执行人：{it.get('beExecutedPerson','')}｜冻结金额：{it.get('equalityAmount','')}｜状态：{it.get('status','')}",
                     "严重度": ["P0"], "对我方影响": "股权处置权受限/控制权可能变化", "建议动作": "核实冻结期限与申请执行人",
                     "原文链接": "https://aiqicha.baidu.com" + (it.get("detailUrl") or ""), "处置状态": ["待确认"], "备注": "爱企查 stockFreezeAjax",
                     "置信度": 80, "是否最新公开": "是"}, k)
            for it in aqc[name]["lists"].get("equityPledgeAjax") or []:
                bump("aiqicha_detail", "28")
                k = ("股权出质", it.get("licenseNumber") or "", it.get("issueDate") or "")
                add({"企业名称": name, "统一社会信用代码": code, "当前存续状态": status, "主体类别": ["朗基系"], "与我方关系": ["自有托管"],
                     "事件日期": (it.get("issueDate") or "") + " 00:00" if it.get("issueDate") else "", "事件一级": ["担保抵押"], "事件二级": "股权出质",
                     "事件摘要": f"出质人：{it.get('equalityPledgor','')}｜质权人：{it.get('equalityPawnee','')}｜状态：{it.get('equalityPledgeStatusCode','')}",
                     "案号/文号": it.get("licenseNumber") or "", "严重度": ["P1"], "对我方影响": "股权已出质，处置/优先权可能受影响",
                     "建议动作": "核实质权人与出质登记", "原文链接": "https://aiqicha.baidu.com" + (it.get("detailUrl") or ""),
                     "处置状态": ["待确认"], "备注": "爱企查 equityPledgeAjax", "置信度": 80}, k)
        try:
            _record_verifier(name, fetched, new_rows[before:], run_id, day, conn)
        except Exception as ex:  # noqa: BLE001  核验记录失败不阻断 T2 写入
            print("verifier ERR", name, str(ex)[:120])
        if args.delay:
            time.sleep(args.delay)
    conn.close()
    print("new rows", len(new_rows))
    for i in range(0, len(new_rows), 200):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump({"create_records": new_rows[i:i + 200]}, f, ensure_ascii=False); tmp = f.name
        try:
            res = lark("base", "+record-batch-create", "--base-token", BASE, "--table-id", T2, "--as", IDENTITY, "--json", f"@{tmp}")
            print("created", len(res["data"]["record_id_list"]))
        finally:
            Path(tmp).unlink(missing_ok=True)


if __name__ == "__main__":
    main()
