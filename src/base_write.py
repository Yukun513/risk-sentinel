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

# 渠道 → 该渠道负责"未命中也要写无风险"的列（严格遵守空数据≠无风险：
# 爱企查免费版司法明细被 limitForward 墙拦截，绝不可把被执行/失信/限高/终本判为无风险）
CHANNEL_COVERS = {
    "pccz": [],
    "rmfygg": [],
    "creditchina": ["失信", "行政处罚", "欠税/税收违法"],
    "zxgk": ["被执行", "失信", "限高", "终本"],
    "aiqicha": [],  # 仅搜索雷达不可判具体列无风险；由细粒度能力 aiqicha:abnormal / aiqicha:stock_freeze 判定
    "aiqicha:abnormal": ["经营异常"],
    "aiqicha:stock_freeze": ["股权冻结"],
    "gsxt": ["经营异常"],
}


def _lark(args: list[str], as_identity: str = "bot") -> dict:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    cmd = [cfg["lark_cli"], *args, "--as", as_identity, "--profile", PROFILE, "--json"]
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
    """算出本轮应写入的 (record_id, 列名, 值) 列表。

    day=None 时用 scan_state 当日记录（本轮扫过的企业）。
    """
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    conn2 = get_conn(cfg["db_path"]) if conn is None else conn
    day = day or datetime.now().strftime("%Y-%m-%d")
    covers = CHANNEL_COVERS.get(channel, [])
    if not covers:
        return []
    # 本轮扫过的企业（ok/empty 都算有效轮次）
    scanned = conn2.execute(
        "SELECT s.company_id, c.base_record_id, c.name, s.last_result "
        "FROM scan_state s JOIN companies c ON c.id = s.company_id "
        "WHERE s.channel=? AND s.last_ok_date=? AND c.status='active'",
        (channel, day)).fetchall()
    updates = []
    for s in scanned:
        if not s["base_record_id"]:
            continue
        for col in covers:
            hit = conn2.execute(
                "SELECT COUNT(*) FROM signals WHERE company_name=? AND signal_type IN (%s)"
                % ",".join("?" * len([t for t, c in TYPE_TO_COLUMN.items() if c == col])),
                (s["name"], *[t for t, c in TYPE_TO_COLUMN.items() if c == col])).fetchone()[0]
            if hit:
                val = "有风险"
            elif s["last_result"] == "empty":
                val = "未查成"
            else:
                val = "无风险"
            updates.append({"record_id": s["base_record_id"], "column": col, "value": val})
    if conn is None:
        conn2.close()
    return updates


def write_updates(updates: list[dict]) -> tuple[int, int]:
    """分批写回 Base（≤50 条/批）。返回 (成功批数, 失败批数)。"""
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    if not updates:
        return 0, 0
    # 按 (column, value) 分组合批
    batches: dict[tuple, list[str]] = {}
    for u in updates:
        batches.setdefault((u["column"], u["value"]), []).append(u["record_id"])
    ok_n = fail_n = 0
    import tempfile
    old = Path.cwd()
    try:
        tmpdir = Path(tempfile.mkdtemp())
        import os
        os.chdir(tmpdir)
        for (col, val), rids in batches.items():
            for i in range(0, len(rids), 50):
                chunk = rids[i:i + 50]
                # 官方形状：update_records 为 {record_id: {字段: 值}} 字典
                payload = {"update_records": {rid: {col: [val]} for rid in chunk}}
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
                    notifier.log(f"base_write fail {col}={val}: "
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
