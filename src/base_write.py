# -*- coding: utf-8 -*-
"""风控哨兵·Base 八列回写：每轮扫描后把信号状态写回「哨兵清单」信号列。

列与渠道映射：
  破产         ← pccz / rmfygg（bankruptcy 类信号）
  失信         ← creditchina(shixin) / aiqicha(shixin)
  行政处罚      ← creditchina(penalty)
  欠税/税收违法  ← creditchina(tax_violation/owe_tax)
  被执行       ← aiqicha(executed)
  限高         ← aiqicha(limit_high)
  终本         ← aiqicha(zhongben)
  经营异常      ← aiqicha/gsxt(business_abnormal)

取值规则（铁律：查不到≠无风险）：
  该轮该渠道该企业 有效扫描 且 命中信号 → 有风险
  该轮该渠道该企业 有效扫描 且 未命中   → 无风险
  该企业该渠道本轮 失败/被拦/未扫到     → 未查成（绝不写无风险）

运行：python -X utf8 base_write.py   （由采集器轮末调用，也可手动）
"""
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from bootstrap import get_conn  # noqa: E402
import notifier  # noqa: E402

CONFIG_PATH = Path(r"D:\risk-sentinel\config.json")
LARK_CLI = r"C:\Users\ljadmin\AppData\Roaming\npm\lark-cli.cmd"
NODE = "node"
NODE_SCRIPT = r"C:\Users\ljadmin\AppData\Roaming\npm\node_modules\@larksuite\cli\scripts\run.js"
PROFILE = "sentinel"

# 信号类型 → Base 9 列名
TYPE_TO_COLUMN = {
    "bankruptcy": "破产", "court_meeting": "破产", "investor_recruit": "破产",
    "shixin": "失信",
    "penalty": "行政处罚", "penalty_large": "行政处罚",
    "tax_violation": "欠税/税收违法", "owe_tax": "欠税/税收违法",
    "executed": "被执行",
    "limit_high": "限高",
    "zhongben": "终本",
    "business_abnormal": "经营异常",
    "equity_freeze": "股权冻结",
}

# 渠道 → 该渠道负责"未命中也要写无风险"的列（查询型渠道才有能力判无风险；
# 轮询型渠道查不到公告≠无风险，不回写无风险）
# aiqicha（搜索雷达）为空：司法明细被配额墙拦，不可对 被执行/失信/限高/终本 断言无风险（空数据≠无风险）；
# 细粒度能力 aiqicha:abnormal / aiqicha:stock_freeze 在对接明细接口后按实测能力判定
CHANNEL_COVERS = {
    "pccz": [],
    "rmfygg": [],
    "creditchina": ["失信", "行政处罚", "欠税/税收违法"],
    "zxgk": ["被执行", "失信", "限高", "终本"],
    "aiqicha": [],
    "aiqicha:abnormal": ["经营异常"],
    "aiqicha:stock_freeze": ["股权冻结"],
    "gsxt": ["经营异常"],
}

SIGNAL_COLUMNS = ["破产", "失信", "限高", "终本", "行政处罚", "欠税/税收违法", "经营异常", "被执行", "股权冻结"]


def _lark(args: list[str], as_identity: str = "bot") -> dict:
    # node 直调 run.js（DECISIONS #4：.cmd shim 的 cmd 层会拆坏参数/吃掉 @file）
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    cmd = [NODE, NODE_SCRIPT, *args, "--as", as_identity, "--profile", PROFILE]
    if "--json" not in args:  # 写操作已用 --json @file 传 payload，勿再追加
        cmd.append("--json")
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=180)
    out = (r.stdout or "").strip()
    return json.loads(out) if out else {"ok": False, "error": (r.stderr or "")[:300]}


def _lark_fallback(args: list[str]) -> dict:
    """bot → user 身份兜底（scope 未发版期）。args 不含 --as。"""
    r = _lark(args, "bot")
    if r.get("ok"):
        return r
    err = json.dumps(r.get("error", {}), ensure_ascii=False)
    if "scope" in err or "99991672" in err:
        notifier.log("base_write: bot scope blocked, fallback to user identity")
        return _lark(args, "user")
    return r


def compute_updates(conn, channel: str, day: str | None = None) -> list[dict]:
    """算出本轮应写入的 (record_id, 列名, 值[, 值类型]) 列表。

    day=None 时用 scan_state 当日记录（本轮扫过的企业）。
    8 个信号列按 (query 渠道 / 三态) 规则；另写「最近有效扫描」，
    爱企查渠道再写「爱企查自身风险 / 关联风险数 / 信用代码（Base 空时）」，
    所有渠道最后写「最近信号摘要」。
    """
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    conn2 = get_conn(cfg["db_path"]) if conn is None else conn
    day = day or datetime.now().strftime("%Y-%m-%d")
    covers = CHANNEL_COVERS.get(channel, [])
    # 本轮扫过的企业（ok/empty 都算有效轮次）
    scanned = conn2.execute(
        "SELECT s.company_id, c.base_record_id, c.name, s.last_result "
        "FROM scan_state s JOIN companies c ON c.id = s.company_id "
        "WHERE s.channel=? AND s.last_ok_date=? AND c.status='active'",
        (channel, day)).fetchall()
    today_ms = int(datetime.now().replace(hour=0, minute=0, second=0,
                                          microsecond=0).timestamp() * 1000)
    updates = []
    for s in scanned:
        rid = s["base_record_id"]
        if not rid:
            continue
        for col in SIGNAL_COLUMNS:
            types = [t for t, c in TYPE_TO_COLUMN.items() if c == col]
            hit = conn2.execute(
                "SELECT COUNT(*) FROM signals WHERE company_name=? AND signal_type IN (%s)"
                % ",".join("?" * len(types)), (s["name"], *types)).fetchone()[0]
            if hit:
                updates.append({"record_id": rid, "column": col, "value": "有风险"})
            elif col in covers:
                val = "未查成" if s["last_result"] == "empty" else "无风险"
                updates.append({"record_id": rid, "column": col, "value": val})
        # 最近有效扫描：本渠道本轮有有效扫描即刷新
        updates.append({"record_id": rid, "column": "最近有效扫描",
                        "value": today_ms, "kind": "datetime"})
        # 爱企查快照：风险总量 + 信用代码（Base 空时才补）
        if channel == "aiqicha":
            snap = conn2.execute(
                "SELECT self_risk, union_risk, reg_no FROM aqc_snapshot WHERE company_id=?",
                (s["company_id"],)).fetchone()
            if snap:
                if snap["self_risk"] is not None:
                    updates.append({"record_id": rid, "column": "爱企查自身风险",
                                    "value": int(snap["self_risk"]), "kind": "number"})
                if snap["union_risk"] is not None:
                    updates.append({"record_id": rid, "column": "关联风险数",
                                    "value": int(snap["union_risk"]), "kind": "number"})
                cc = conn2.execute("SELECT credit_code FROM companies WHERE id=?",
                                   (s["company_id"],)).fetchone()[0]
                if snap["reg_no"] and not cc:
                    updates.append({"record_id": rid, "column": "信用代码",
                                    "value": snap["reg_no"], "kind": "text"})
        # 最近信号摘要：该企业最新一条信号（任何类型）
        sig = conn2.execute(
            "SELECT severity, last_seen, detail FROM signals WHERE company_name=? "
            "ORDER BY last_seen DESC LIMIT 1", (s["name"],)).fetchone()
        if sig:
            try:
                d = json.loads(sig["detail"] or "{}")
            except (ValueError, TypeError):
                d = {}
            title = d.get("title") or ""
            text = f"{sig['last_seen'][5:10]} {sig['severity']} {title}".strip()
            updates.append({"record_id": rid, "column": "最近信号摘要",
                            "value": text, "kind": "text"})
    if conn is None:
        conn2.close()
    return updates


def write_updates(updates: list[dict]) -> tuple[int, int]:
    """按记录聚合后分批写回 Base（≤50 条记录/批）。返回 (成功批数, 失败批数)。"""
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    if not updates:
        return 0, 0
    # 按 record_id 聚合字段，一次请求可写不同记录的各自值
    by_rid: dict[str, dict] = {}
    for u in updates:
        kind = u.get("kind", "select")
        cell = [u["value"]] if kind == "select" else u["value"]
        by_rid.setdefault(u["record_id"], {})[u["column"]] = cell
    ok_n = fail_n = 0
    import tempfile
    old = Path.cwd()
    try:
        tmpdir = Path(tempfile.mkdtemp())
        import os
        os.chdir(tmpdir)
        items = list(by_rid.items())
        for i in range(0, len(items), 50):
            chunk = dict(items[i:i + 50])
            # 官方形状：update_records 为 {record_id: {字段: 值}} 字典
            payload = {"update_records": chunk}
            pf = tmpdir / "upd.json"
            pf.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            r = _lark_fallback(["base", "+record-batch-update",
                                "--base-token", cfg["base_token"],
                                "--table-id", cfg["base_table_id"],
                                "--json", f"@{pf.name}"])
            if r.get("ok"):
                ok_n += 1
            else:
                fail_n += 1
                notifier.log("base_write fail batch "
                             f"{i // 50 + 1} ({len(chunk)} recs): "
                             f"{json.dumps(r, ensure_ascii=False)[:300]}")
    finally:
        os.chdir(old)
    return ok_n, fail_n


def run(channel: str) -> dict:
    updates = compute_updates(None, channel)
    ok_n, fail_n = write_updates(updates)
    notifier.log(f"base_write[{channel}]: {len(updates)} cells, batches ok={ok_n} fail={fail_n}")
    return {"cells": len(updates), "ok_batches": ok_n, "fail_batches": fail_n}


if __name__ == "__main__":
    print(json.dumps(run(sys.argv[1] if len(sys.argv) > 1 else "creditchina"),
                     ensure_ascii=False))
