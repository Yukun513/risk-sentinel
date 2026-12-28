# -*- coding: utf-8 -*-
"""风控哨兵·清单同步：飞书 Base「哨兵清单」↔ SQLite companies 表。

差量同步键 = base_record_id。Base 是唯一人工维护入口（增删改企业/标签），
本地 companies 只是快照；本地不回写 Base（除错误外单向）。

依赖：Base 已创建、哨兵 bot 已加为协作者、config.json 已回填 base_token/table_id。
运行：python -X utf8 watchlist.py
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

# Base 字段名约定（建表时用这套名字）
FIELDS = {
    "name": "企业名称",        # text
    "credit_code": "信用代码",  # text
    "tag": "标签",             # single select: 自有托管/合作方/拟投
    "is_core": "核心",         # checkbox
    "status": "状态",          # single select: active/paused/removed
    "notes": "备注",           # text
}


def _lark(args: list[str], as_identity: str = "bot") -> dict:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    cmd = [cfg["lark_cli"], *args, "--as", as_identity, "--profile", PROFILE, "--json"]
    r = subprocess.run(cmd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=180)
    out = (r.stdout or "").strip()
    if not out:
        return {"ok": False, "error": {"message": (r.stderr or "empty output")[:400]}}
    return json.loads(out)


def _lark_fallback(args: list[str]) -> dict:
    """先 bot 身份；scope 未发版等授权错误 → 落回 user 身份重试一次（记日志）。"""
    r = _lark(args, "bot")
    if r.get("ok"):
        return r
    err = json.dumps(r.get("error", {}), ensure_ascii=False)
    if "scope" in err or "99991672" in err or "99991661" in err:
        notifier.log(f"watchlist: bot scope blocked, fallback to user identity")
        return _lark(args, "user")
    return r


def fetch_all_records() -> list[dict]:
    """分页拉全量记录 → [{record_id, fields:{字段名:值}}]。

    lark-cli record-list 返回形态（2026-12-24 实测）：位置数组嵌套在
    data.data，字段名列表在 data.fields，record_id 在 data.record_id_list。
    """
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    records, offset = [], 0
    while True:
        r = _lark_fallback(["base", "+record-list", "--base-token", cfg["base_token"],
                            "--table-id", cfg["base_table_id"],
                            "--limit", "200", "--offset", str(offset)])
        if not r.get("ok"):
            raise RuntimeError(f"record-list failed: {json.dumps(r, ensure_ascii=False)[:400]}")
        d = r.get("data", {})
        rows = d.get("data") if isinstance(d.get("data"), list) else None
        if rows is None:
            # 兼容字段字典形态（新版可能直接给 items）
            items = d.get("items") or d.get("records") or []
            records.extend(items)
            if not d.get("has_more"):
                break
            offset += 200
            continue
        names = d.get("fields") or []
        rids = d.get("record_id_list") or []
        for i, arr in enumerate(rows):
            fields = dict(zip(names, arr))
            records.append({"record_id": rids[i] if i < len(rids) else None,
                            "fields": fields})
        if not d.get("has_more"):
            break
        offset += 200
    return records


def _val(field: dict) -> object:
    """Base 字段值归一：select 字段是 [name] 单元素列表。"""
    v = field
    if isinstance(v, list):
        return v[0] if v else None
    return v


# 状态归一：中英文双兼容，留空默认视为 active（支持「只填企业名称即可加入监控」）
STATUS_MAP = {
    "监控中": "active",
    "active": "active",
    "暂停": "paused",
    "paused": "paused",
    "移除": "removed",
    "removed": "removed",
    "": "active",
}


def _normalize_status(raw_val: object) -> str:
    s = str(raw_val or "").strip()
    return STATUS_MAP.get(s, STATUS_MAP.get(s.lower(), "active"))


def sync() -> dict:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    if not cfg.get("base_token"):
        return {"ok": False, "error": "config.json base_token 未配置"}
    conn = get_conn(cfg["db_path"])
    records = fetch_all_records()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    seen_rids = set()
    added = updated = 0
    for rec in records:
        rid = rec.get("record_id")
        f = rec.get("fields", {})
        raw_name = _val(f.get(FIELDS["name"]))
        if not rid or not raw_name:
            continue
        clean_name = "".join(str(raw_name).splitlines()).strip()
        if not clean_name:
            continue
        seen_rids.add(rid)
        raw_status = _val(f.get(FIELDS["status"])) if FIELDS["status"] in f else _val(f.get("监控状态"))
        row = {
            "name": clean_name,
            "credit_code": str(_val(f.get(FIELDS["credit_code"])) or "").strip() or None,
            "tag": str(_val(f.get(FIELDS["tag"])) or "").strip() or None,
            "is_core": 1 if _val(f.get(FIELDS["is_core"])) in (True, 1, "true", "是") else 0,
            "status": _normalize_status(raw_status),
            "base_record_id": rid,
            "notes": str(_val(f.get(FIELDS["notes"])) or "").strip() or None,
        }
        exist = conn.execute(
            "SELECT id FROM companies WHERE base_record_id=?", (rid,)).fetchone()
        if exist:
            conn.execute(
                "UPDATE companies SET name=:name, credit_code=:credit_code, tag=:tag, "
                "is_core=:is_core, status=:status, notes=:notes, synced_at=:now "
                "WHERE base_record_id=:rid",
                {**row, "now": now, "rid": rid})
            updated += 1
        else:
            conn.execute(
                "INSERT INTO companies(name, credit_code, tag, is_core, status, "
                "base_record_id, notes, synced_at) VALUES(:name,:credit_code,:tag,"
                ":is_core,:status,:base_record_id,:notes,:now)",
                {**row, "now": now})
            added += 1
    # Base 里已删除的记录 → 本地标记 removed（不物理删，保留历史信号关联）
    if seen_rids:
        marks = ",".join("?" * len(seen_rids))
        conn.execute(
            f"UPDATE companies SET status='removed' "
            f"WHERE base_record_id NOT IN ({marks}) AND status='active'",
            tuple(seen_rids))
    conn.commit()
    n = conn.execute("SELECT COUNT(*) FROM companies WHERE status='active'").fetchone()[0]
    conn.close()
    return {"ok": True, "added": added, "updated": updated, "active_total": n}


if __name__ == "__main__":
    r = sync()
    print(json.dumps(r, ensure_ascii=False))
