# -*- coding: utf-8 -*-
"""风控哨兵·新台账回写：信号 → T2 异常总表（事件流）/ T3 每日新增异常。

2026-12-28 台账外部改版后（用户指示「根据新表调整」）的分工：
  T2  summary_table_id  异常总表 = **事件流**（23 列，事件一级/二级/摘要/严重度/金额/
                        案号/法院/日期/链接…）。外部采集侧写「汇总行」（备注=汇总行，
                        摘要形如「欠税公告：2条（汇总，明细待补）」）；哨兵只**追加明细行**
                        （备注=哨兵自动写入），绝不改外部行。
  T3  daily_table_id    每日新增异常（当日增量，含「日期」列）
  T2a（detail_table_id）**已被外部删除**，不再写；原 T2a 的明细职责并入 T2 明细行。

幂等：
  T2 明细行 以 (企业名称, 事件二级, 事件摘要) + (企业名称, 事件二级, 案号) 双键判重；
  T3        以 (日期, 企业名称, 事件一级, 事件二级, 事件摘要) 判重。
先拉当日已有记录，只写差量。

铁律：
  · 空数据 ≠ 无风险，未命中不写任何「无风险」；
  · 只写台账**已存在**的事件二级类目（类目集合从 T2 现网动态取），不新造类目；
  · 不覆盖外部写入的行（汇总行、外部明细行一律只读）。
"""
import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from bootstrap import get_conn  # noqa: E402
import base_schema as bs  # noqa: E402
import lark_cli  # noqa: E402
import notifier  # noqa: E402
import signal_engine  # noqa: E402

BATCH = 50  # 批量写入每批记录数（飞书上限 200，留余量）

# T2/T3 现网「严重度」按事件二级的标定（2026-12-28 实测 159 条汇总行归纳）。
# 哨兵内部 SEVERITY 与之有 4 处差异（被执行人/终本/行政处罚/欠税口径不同），
# 共用台账以台账口径为准，避免同一列两种标准；未收录的二级回退用信号自身严重度。
TABLE_SEVERITY = {
    "司法拍卖": "P0", "失信被执行人": "P0", "股权冻结": "P0", "被执行人": "P0",
    "破产受理重整清算": "P0",
    "限制高消费": "P1", "终本案件": "P1", "欠税公告": "P1", "股权出质": "P1",
    "行政处罚": "P1", "不动产抵押": "P1", "动产抵押": "P1", "对外担保": "P1",
    "开庭公告": "P2", "立案信息": "P2", "裁判文书": "P2", "欠薪劳动争议": "P2",
}


def _post_batch(args: list[str], cwd: Path) -> dict:
    return lark_cli.call_fallback(args, cwd=cwd, logger=notifier.log)


def _lark(args: list[str]) -> dict:
    return lark_cli.call_fallback(args, logger=notifier.log)


# ---------------- 读表 ----------------


def fetch_records(cfg: dict, table_key: str) -> list[dict]:
    """分页拉指定表全量记录 → [{record_id, fields}]。"""
    base_token, table_id = cfg["base_token"], cfg[table_key]
    records, offset = [], 0
    while True:
        r = _lark(["base", "+record-list", "--base-token", base_token,
                   "--table-id", table_id, "--limit", "200", "--offset", str(offset)])
        if not r.get("ok"):
            raise RuntimeError(f"record-list({table_key}) failed: "
                               f"{json.dumps(r, ensure_ascii=False)[:300]}")
        d = r.get("data", {})
        names = d.get("fields") or []
        rows = d.get("data") or []
        rids = d.get("record_id_list") or []
        for i, arr in enumerate(rows):
            records.append({"record_id": rids[i] if i < len(rids) else None,
                            "fields": dict(zip(names, arr))})
        if not d.get("has_more"):
            break
        offset += 200
    return records


# ---------------- 写表（批量，cwd 临时目录 + --json @file） ----------------


def batch_create(cfg: dict, table_key: str, rows: list[dict]) -> tuple[int, int]:
    """批量新增记录。返回 (成功条数, 失败条数)。行形状：[{列名: CellValue}]。"""
    if not rows:
        return 0, 0
    base_token, table_id = cfg["base_token"], cfg[table_key]
    ok_n = fail_n = 0
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        pf = tmpdir / "create.json"
        for i in range(0, len(rows), BATCH):
            chunk = rows[i:i + BATCH]
            pf.write_text(json.dumps({"create_records": chunk}, ensure_ascii=False),
                          encoding="utf-8")
            r = _post_batch(["base", "+record-batch-create",
                             "--base-token", base_token,
                             "--table-id", table_id,
                             "--json", f"@{pf.name}"], tmpdir)
            if r.get("ok"):
                ok_n += len(chunk)
            else:
                fail_n += len(chunk)
                notifier.log(f"base_write create[{table_key}] fail batch {i // BATCH + 1} "
                             f"({len(chunk)} recs): {json.dumps(r, ensure_ascii=False)[:300]}")
    return ok_n, fail_n


def batch_update(cfg: dict, table_key: str, updates: dict[str, dict]) -> tuple[int, int]:
    """按 record_id 聚合批量更新。updates: {record_id: {列名: CellValue}}。"""
    if not updates:
        return 0, 0
    base_token, table_id = cfg["base_token"], cfg[table_key]
    ok_n = fail_n = 0
    items = list(updates.items())
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        pf = tmpdir / "update.json"
        for i in range(0, len(items), BATCH):
            chunk = dict(items[i:i + BATCH])
            pf.write_text(json.dumps({"update_records": chunk}, ensure_ascii=False),
                          encoding="utf-8")
            r = _post_batch(["base", "+record-batch-update",
                             "--base-token", base_token,
                             "--table-id", table_id,
                             "--json", f"@{pf.name}"], tmpdir)
            if r.get("ok"):
                ok_n += len(chunk)
            else:
                fail_n += len(chunk)
                notifier.log(f"base_write update[{table_key}] fail batch {i // BATCH + 1} "
                             f"({len(chunk)} recs): {json.dumps(r, ensure_ascii=False)[:300]}")
    return ok_n, fail_n


# ---------------- 信号 → 三张表 ----------------


def _cell(v):
    """select 单值单元格是单元素列表；text/number/datetime 原样。"""
    return v


def _sig_title(r) -> str:
    try:
        d = json.loads(r["detail"] or "{}")
    except (ValueError, TypeError):
        d = {}
    return (d.get("title") or d.get("noticeContent") or "")[:120]


_PUNCT = "。；;！!？?"


def _sig_summary(r, detail: dict, case_no: str, ev_date: str | None = None,
                 limit: int = 100) -> str:
    """事件摘要：台账里给人扫读的一列，优先「公告类型｜案号/日期｜法院」。

    法院公告正文常是一整段无标点长句（如「…保理合同纠纷（2026）津0319民初34663号
    一案，现依法向你公告送达…」），硬截会在词中间断掉。台账已有「案号/文号」
    「法院/机关」「原文链接」三列承载细节，摘要只承担「一眼看懂是什么事」。

    无案号时补日期：同一企业同一天可能有多个同类型公告（法院公告网常见），
    只用公告类型会互相撞车被幂等键合并掉，实测会丢 4/42 条。
    """
    nt = str(detail.get("noticeType") or "").strip()
    if nt:
        parts = [nt, case_no or (ev_date or "")]
        return "｜".join(p for p in parts if p)
    t = _sig_title(r)
    if len(t) <= limit:
        return t
    head = t[:limit]
    cut = max(head.rfind(c) for c in _PUNCT)
    return head[:cut + 1] if cut >= 20 else head


def _sig_amount(r) -> float | None:
    raw = str(r["amount"] or "").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _sig_date(r) -> str | None:
    try:
        d = json.loads(r["detail"] or "{}")
    except (ValueError, TypeError):
        d = {}
    for k in ("publishDate", "date", "filing_date"):
        if d.get(k):
            return str(d[k])[:19].replace("T", " ")
    return None


def signals_since(conn, day: str) -> list:
    """当日新增信号（回写台账用）。

    排除首次回填信号：detail.backfill=True 的历史变更（如 aiqicha
    riskBannerTotalajax 首次接入时回填的 71 条往事）发生在数月前，若按
    first_seen 写进 T3「每日新增异常」，会被误读为今日新增。
    """
    return conn.execute(
        "SELECT company_name, signal_type, severity, case_no, court, amount, "
        "detail, sources, first_seen FROM signals WHERE first_seen >= ? "
        "AND COALESCE(json_extract(detail, '$.backfill'), 0) = 0 "
        "ORDER BY first_seen", (day,)).fetchall()


def _txt(v) -> str:
    """Base 单元格 → 文本（select 读回是单元素列表）。"""
    if isinstance(v, list):
        v = v[0] if v else ""
    return str(v or "").strip()


def _real_case_no(raw: str) -> str:
    """只保留真正的案号/文号（中文案号形如「（2026）川0107破申5号」）。

    signals.case_no 里混着合成值：risk_change 的 aqc_risk_3_2026-12-27、
    aiqicha 变更明细的「新增 被执行人|2026-12-20」、rmfygg 的纯数字公告 id。
    这些写进共用台账「案号/文号」列会污染人工阅读与幂等键，一律过滤。
    """
    s = (raw or "").strip()
    if not s:
        return ""
    if signal_engine.CASE_NO_RE.search(s):
        return s
    return s if "号" in s and not s.startswith(("aqc_", "新增 ")) else ""


def _sig_case_no(r, detail: dict) -> str:
    """台账「案号/文号」：优先取规范案号。case_no 是合成值/公告 id 时，
    回退到正文里正则提取的真案号（rmfygg 公告正文常带「（2026）陕0112民初23407号」）。
    """
    cn = _real_case_no((r["case_no"] or "").strip())
    if cn:
        return cn
    txt = detail.get("noticeContent") or detail.get("title") or ""
    return signal_engine.extract_case_no(str(txt))


def _sig_url(detail: dict) -> str | None:
    """原文链接：detail.url 优先；旧信号无 url 时按 rmfygg 详情页公式由 uuid 还原。"""
    if detail.get("url"):
        return detail["url"]
    u = detail.get("uuid")
    if u:
        return ("https://rmfygg.court.gov.cn/web/rmfyportal/noticedetail"
                f"?t={u}&paramStr={u}")
    return None


def _identity_index(conn) -> dict[str, dict]:
    """企业身份列（T1 同步到 companies），写 T2/T3 时补齐台账要求的身份字段。"""
    idx = {}
    for r in conn.execute("SELECT name, credit_code, tag, relation, open_status "
                          "FROM companies"):
        idx[(r["name"] or "").strip()] = {
            "统一社会信用代码": r["credit_code"] or None,
            "主体类别": r["tag"] or None,
            "与我方关系": r["relation"] or None,
            "当前存续状态": r["open_status"] or None,
        }
    return idx


def _trim(d: dict) -> dict:
    """去掉空值单元格（飞书 create 时空值=不写，不必显式传 None）。"""
    return {k: v for k, v in d.items() if v not in (None, "", [])}


def _t2_index(t2_records: list[dict]) -> tuple[set, set]:
    """T2 现有行的两套幂等键：(企业, 二级, 摘要) / (企业, 二级, 案号)。

    案号一侧**不过滤**（表内已有的值一律视为合法键）：外部行可能用任意文号
    格式，过滤掉反而会让我们重复写同一事件。过滤只在信号侧做（_real_case_no）。
    """
    by_sum, by_case = set(), set()
    for r in t2_records:
        f = r["fields"]
        comp, lv2 = _txt(f.get("企业名称")), _txt(f.get("事件二级"))
        if not comp or not lv2:
            continue
        by_sum.add((comp, lv2, _txt(f.get("事件摘要"))[:120]))
        cn = _txt(f.get("案号/文号"))
        if cn:
            by_case.add((comp, lv2, cn))
    return by_sum, by_case


def write_daily(conn, cfg: dict, day: str | None = None,
                dry_run: bool = False) -> dict:
    """当日新增信号 → T2 事件流明细行 + T3 每日新增。幂等：同日重跑只补差量。

    dry_run=True：只算差量与行内容，不调飞书写接口（台账改动前预演用）。
    """
    day = day or datetime.now().strftime("%Y-%m-%d")
    rows = signals_since(conn, day)
    if not rows:
        notifier.log(f"base_write: {day} 无新增信号，跳过回写")
        return {"day": day, "signals": 0, "t2_new": 0, "t3_new": 0}

    t2 = fetch_records(cfg, "summary_table_id")
    t3 = fetch_records(cfg, "daily_table_id")
    t2_by_sum, t2_by_case = _t2_index(t2)
    t3_keys = {(str(r["fields"].get("日期") or "")[:10],
                _txt(r["fields"].get("企业名称")),
                _txt(r["fields"].get("事件一级")),
                _txt(r["fields"].get("事件二级")),
                _txt(r["fields"].get("事件摘要"))[:120])
               for r in t3}
    ident = _identity_index(conn)

    t2_rows, t3_rows = [], []
    for r in rows:
        comp = (r["company_name"] or "").strip()
        try:
            detail = json.loads(r["detail"] or "{}")
        except (ValueError, TypeError):
            detail = {}
        try:
            srcs = "/".join(json.loads(r["sources"] or "[]"))
        except (ValueError, TypeError):
            srcs = ""

        lv2, lv1, _fid = bs.signal_labels(r["signal_type"], detail)
        sev = TABLE_SEVERITY.get(lv2, r["severity"])
        case_no = _sig_case_no(r, detail)
        ev_date = (_sig_date(r) or "")[:10] or None
        summary = _sig_summary(r, detail, case_no, ev_date) or f"{lv2}（无摘要）"
        advice, impact = bs.advice_for_level(lv1)
        url = _sig_url(detail)
        base = ident.get(comp, {})

        # ---- T2 异常总表：追加明细行（不改外部汇总行） ----
        # 只写有因子映射的实质事件。risk_change（风险总量 ±N 的计数差值）无具体
        # 事件实体，写进事件表只会制造噪音行，只进 T3 留痕。
        k_sum, k_case = (comp, lv2, summary), (comp, lv2, case_no) if case_no else None
        if _fid and k_sum not in t2_by_sum and not (k_case and k_case in t2_by_case):
            t2_by_sum.add(k_sum)
            if k_case:
                t2_by_case.add(k_case)
            t2_rows.append(_trim({
                "企业名称": comp,
                "事件一级": lv1,
                "事件二级": lv2,
                "严重度": sev,
                "处置状态": "待确认",
                "事件摘要": summary,
                "案号/文号": case_no or None,
                "法院/机关": (r["court"] or "").strip() or None,
                "涉及金额": _sig_amount(r),
                "事件日期": ev_date,
                "原文链接": url,
                "建议动作": advice,
                "对我方影响": impact,
                "变动前": str(detail["before"]) if detail.get("before") is not None else None,
                "变动后": str(detail["after"]) if detail.get("after") is not None else None,
                "统一社会信用代码": base.get("统一社会信用代码"),
                "主体类别": base.get("主体类别"),
                "与我方关系": base.get("与我方关系"),
                "当前存续状态": base.get("当前存续状态"),
                "备注": f"{bs.SENTINEL_NOTE}｜来源：{srcs}" if srcs else bs.SENTINEL_NOTE,
            }))

        # ---- T3 每日新增异常：当日增量（「信用」降级为「其他」，T3 无该选项） ----
        lv1_t3 = bs.T3_LEVEL_FALLBACK.get(lv1, lv1)
        k3 = (day, comp, lv1_t3, lv2, summary)
        if k3 not in t3_keys:
            t3_keys.add(k3)
            t3_rows.append(_trim({
                "日期": day,
                "企业名称": comp,
                "事件一级": lv1_t3,
                "事件二级": lv2,
                "严重度": sev,
                "处置状态": "待确认",
                "事件摘要": summary,
                "原文链接": url,
                "统一社会信用代码": base.get("统一社会信用代码"),
                "变动前": str(detail["before"]) if detail.get("before") is not None else None,
                "变动后": str(detail["after"]) if detail.get("after") is not None else None,
                "备注": f"来源：{srcs}" if srcs else None,
            }))

    if dry_run:
        notifier.log("base_write(dry_run): " + json.dumps(
            {"day": day, "signals": len(rows), "t2_rows": len(t2_rows),
             "t3_rows": len(t3_rows)}, ensure_ascii=False))
        return {"day": day, "signals": len(rows), "dry_run": True,
                "t2_new": len(t2_rows), "t3_new": len(t3_rows),
                "preview": {"t2_rows": t2_rows, "t3_rows": t3_rows}}

    ok_t2, fail_t2 = batch_create(cfg, "summary_table_id", t2_rows)
    ok_t3, fail_t3 = batch_create(cfg, "daily_table_id", t3_rows)

    res = {"day": day, "signals": len(rows),
           "t2_new": ok_t2, "t2_fail": fail_t2,
           "t3_new": ok_t3, "t3_fail": fail_t3}
    notifier.log("base_write: " + json.dumps(res, ensure_ascii=False))
    return res


def run(channel: str | None = None) -> dict:
    """任务入口：回写当日全部新增信号（channel 参数保留兼容，不再分渠道过滤）。"""
    cfg = lark_cli.load_config()
    conn = get_conn(cfg["db_path"])
    try:
        return write_daily(conn, cfg)
    finally:
        conn.close()


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False))
