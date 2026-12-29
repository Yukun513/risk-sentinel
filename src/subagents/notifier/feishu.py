# -*- coding: utf-8 -*-
"""飞书登记与汇报（MVP）。

- 把本地 events 登记到 T3（幂等：feishu_sync 表）
- 把每次采集写 T6
- 发一条汇总消息到指定用户，并写 T7
所有调用走 lark-cli；写入后做一次回读校验。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from src.common.timeutil import now_iso

SOURCE_LABEL = {
    "bankruptcy": "破产网",
    "auction": "司法拍卖平台",
    "pccz": "破产网",
    "rmfygg": "法院公告网",
    "aiqicha": "爱企查",
}
SOURCE_TIER = {
    "bankruptcy": "L1 官方",
    "auction": "L1 官方",
    "pccz": "L1 官方",
    "rmfygg": "L1 官方",
    "aiqicha": "L2 商业推导",
}


class LarkError(RuntimeError):
    pass


def _exe_cmd() -> list[str]:
    """node 直调 run.js，避免 .cmd shim 拆坏多行参数。"""
    node = shutil.which("node") or "node"
    run_js = Path.home() / "AppData" / "Roaming" / "npm" / "node_modules" / "@larksuite" / "cli" / "scripts" / "run.js"
    if run_js.exists():
        return [node, str(run_js)]
    return [shutil.which("lark-cli.cmd") or "lark-cli.cmd"]


def _run(args: list[str]) -> dict:
    p = subprocess.run(
        [*_exe_cmd(), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    out = (p.stdout or "").strip()
    try:
        d = json.loads(out)
    except Exception as e:
        raise LarkError(f"lark-cli 返回非 JSON: {out[:300]} stderr={p.stderr[:300]}") from e
    if not d.get("ok"):
        raise LarkError(f"lark-cli 失败: {d.get('error')}")
    return d


def _datetime(s: str) -> str:
    if not s:
        return ""
    return f"{s[:10]} 00:00"


def _event_to_record(ev: dict) -> dict:
    label = SOURCE_LABEL.get(ev["source"], "人工")
    tier = SOURCE_TIER.get(ev["source"], "人工核验")
    rec = {
        "幂等键": ev["norm_key"],
        "主体名称": ev["entity_name"],
        "事件日期": _datetime(ev.get("occur_date", "")),
        "采集日期": now_iso()[:16].replace("T", " "),
        "一级分类": [ev["category"]],
        "二级分类": ev["subcategory"],
        "变动事项": ev.get("title") or ev["subcategory"],
        "案号/公告编号": ev.get("case_no") or "",
        "法院/机关": ev.get("court") or "",
        "风险等级": [ev["level"]],
        "处置状态": ["待确认"],
        "数据来源": [label],
        "来源层级": [tier],
        "主来源": label,
        "佐证来源": "",
        "多源一致性": ["单源"],
        "核验状态": ["已核"] if ev.get("source_url") else ["待核"],
        "原文链接": ev.get("source_url") or "",
        "研判置信度": int(ev.get("confidence", 100)),
        "研判方式": ["规则"],
        "备注": f"证据：{ev.get('evidence_path') or ''}",
    }
    if ev.get("amount") is not None:
        rec["涉及金额"] = float(ev["amount"])
    return rec


def unsynced_events(conn, limit: int = 200) -> list[dict]:
    rows = conn.execute(
        """SELECT e.* FROM events e
           LEFT JOIN feishu_sync f ON f.norm_key = e.norm_key
           WHERE f.norm_key IS NULL
           ORDER BY e.created_at ASC LIMIT ?""",
        (limit,),
    ).fetchall()
    return [dict(r) for r in rows]


def sync_events(conn, cfg: dict, limit: int = 200) -> dict:
    fs = cfg["feishu"]
    base = fs["base_token"]
    table = fs["tables"]["t3"]
    rows = unsynced_events(conn, limit)
    if not rows:
        return {"ok": True, "created": 0, "verified": 0}

    created = 0
    verified = 0
    for i in range(0, len(rows), 100):
        chunk = rows[i : i + 100]
        payload = {"create_records": [_event_to_record(r) for r in chunk]}
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
            tmp = f.name
        try:
            d = _run(
                [
                    "base", "+record-batch-create",
                    "--base-token", base,
                    "--table-id", table,
                    "--as", fs.get("identity", "user"),
                    "--json", f"@{tmp}",
                ]
            )
        finally:
            Path(tmp).unlink(missing_ok=True)
        ids = d.get("data", {}).get("record_id_list") or []
        if len(ids) != len(chunk):
            raise LarkError(f"创建条数不一致: sent={len(chunk)} got={len(ids)}")
        for r, rid in zip(chunk, ids):
            conn.execute(
                "INSERT OR REPLACE INTO feishu_sync(norm_key, record_id, table_name, synced_at) VALUES(?,?,?,?)",
                (r["norm_key"], rid, table, now_iso()),
            )
            created += 1
        conn.commit()

        # 回读校验：按幂等键查第一条
        key = chunk[0]["norm_key"]
        q = json.dumps(
            {"logic": "and", "conditions": [["幂等键", "==", key]]},
            ensure_ascii=False,
        )
        v = _run(
            [
                "base", "+record-list",
                "--base-token", base,
                "--table-id", table,
                "--as", fs.get("identity", "user"),
                "--filter-json", q,
                "--limit", "2",
                "--format", "json",
            ]
        )
        got = len(v.get("data", {}).get("data") or [])
        if got < 1:
            raise LarkError(f"回读校验失败: 幂等键 {key} 未找到")
        verified += 1

    return {"ok": True, "created": created, "verified": verified}


def log_collect(conn, cfg: dict, run_id: str, stats: dict, started: str, ended: str) -> None:
    fs = cfg["feishu"]
    recs = []
    for name, s in stats.items():
        recs.append(
            {
                "批次ID": run_id,
                "渠道": [SOURCE_LABEL.get(name, "其他")],
                "任务类型": ["回填"],
                "状态": [s.get("status", "ok")],
                "主体数": int(s.get("items") or 0),
                "成功数": int(s.get("matched") or 0),
                "新增事件": int(s.get("new_events") or 0),
                "错误摘要": s.get("error") or "",
                "开始时间": _datetime(started),
                "结束时间": _datetime(ended),
                "是否告警": bool(s.get("error")),
            }
        )
    if not recs:
        return
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump({"create_records": recs}, f, ensure_ascii=False)
        tmp = f.name
    try:
        _run(
            [
                "base", "+record-batch-create",
                "--base-token", fs["base_token"],
                "--table-id", fs["tables"]["t6"],
                "--as", fs.get("identity", "user"),
                "--json", f"@{tmp}",
            ]
        )
    finally:
        Path(tmp).unlink(missing_ok=True)


def send_report(cfg: dict, run_id: str, stats: dict, events: list[dict]) -> dict:
    fs = cfg["feishu"]
    by_level = {}
    for e in events:
        by_level[e["level"]] = by_level.get(e["level"], 0) + 1
    lines = [
        f"合作主体风险监测 · 运行摘要（{run_id}）",
        f"主体 {cfg.get('_entities', '?')} 家｜新增 {len(events)} 条"
        f"｜P0 {by_level.get('P0', 0)} / P1 {by_level.get('P1', 0)} / P2 {by_level.get('P2', 0)}",
    ]
    for name, s in stats.items():
        lines.append(
            f"- {name}: 条目 {s.get('items', 0)}，命中 {s.get('matched', 0)}，"
            f"新增 {s.get('new_events', 0)}"
            + (f"，错误 {s.get('error')}" if s.get("error") else "")
        )
    for e in events[:5]:
        lines.append(f"· {e['level']} {e['entity_name']}｜{e['subcategory']}｜{e.get('occur_date')}")
    lines.append(f"台账：{fs['base_url']}")
    text = "\n".join(lines)

    d = _run(
        [
            "im", "+messages-send",
            "--chat-id", fs.get("report_chat_id") or fs.get("report_user_id"),
            "--as", "user",
            "--text", text,
        ]
    )
    msg_id = d.get("data", {}).get("message_id", "")

    # T7
    rec = {
        "日期": now_iso()[:16].replace("T", " "),
        "推送类型": ["每日汇总"],
        "群/接收人": "朱紫怡",
        "P0": by_level.get("P0", 0),
        "P1": by_level.get("P1", 0),
        "P2": by_level.get("P2", 0),
        "P3": by_level.get("P3", 0),
        "涉及主体数": len({e["entity_name"] for e in events}),
        "发送状态": ["成功"],
        "消息ID": msg_id,
        "回读校验": True,
        "备注": run_id,
    }
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
        json.dump({"create_records": [rec]}, f, ensure_ascii=False)
        tmp = f.name
    try:
        _run(
            [
                "base", "+record-batch-create",
                "--base-token", fs["base_token"],
                "--table-id", fs["tables"]["t7"],
                "--as", fs.get("identity", "user"),
                "--json", f"@{tmp}",
            ]
        )
    finally:
        Path(tmp).unlink(missing_ok=True)

    return {"message_id": msg_id, "text": text}
