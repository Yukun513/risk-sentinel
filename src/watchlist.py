# -*- coding: utf-8 -*-
"""风控哨兵·清单同步：新台账 T1「企业总表」→ SQLite companies 表。

数据源：合作主体风险监测台账（Base token 与表 ID 见 config.json）
  base_table_id → T1 企业总表（只读身份列：企业名称 / 统一社会信用代码 /
                  主体类别 / 与我方关系 / 当前存续状态）
  T1 是唯一人工维护入口，本地 companies 只是快照，单向读取。
  T2 异常总表不在这里同步——它由外部采集侧写入，哨兵只按信号做单调上调（见 base_write）。

字段映射：
  企业名称         → name
  统一社会信用代码 → credit_code
  主体类别         → tag        （朗基系/合作方/子公司/关联项目主体/其他）
  与我方关系       → relation   （自有托管/合作/债权/担保/其他）
  当前存续状态     → open_status
  record_id        → base_record_id（差量同步键）

T1 无 status 列，本地一律 active；T1 删掉的企业标 removed（不物理删，保留历史信号关联）。

运行：python -X utf8 watchlist.py
"""
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from bootstrap import get_conn  # noqa: E402
import lark_cli  # noqa: E402
import notifier  # noqa: E402

# T1 列名约定（逐字对应现场字段，勿改名）
F_NAME = "企业名称"
F_CODE = "统一社会信用代码"
F_TAG = "主体类别"
F_REL = "与我方关系"
F_OPEN = "当前存续状态"

PAGE = 200


def _val(v):
    """Base 字段值归一：select 是单元素列表，text 是字符串。"""
    if isinstance(v, list):
        return v[0] if v else None
    return v


def _lark_fallback(args: list[str]) -> dict:
    return lark_cli.call_fallback(args, logger=notifier.log)


def fetch_all_records(cfg: dict) -> list[dict]:
    """分页拉 T1 全量记录 → [{record_id, fields:{列名:值}}]。

    lark-cli +record-list 返回位置数组：data.data + data.fields + data.record_id_list。
    """
    base_token, table_id = cfg["base_token"], cfg["base_table_id"]
    records, offset = [], 0
    while True:
        r = _lark_fallback(["base", "+record-list", "--base-token", base_token,
                            "--table-id", table_id,
                            "--limit", str(PAGE), "--offset", str(offset)])
        if not r.get("ok"):
            raise RuntimeError(f"record-list failed: {json.dumps(r, ensure_ascii=False)[:400]}")
        d = r.get("data", {})
        rows = d.get("data") if isinstance(d.get("data"), list) else None
        if rows is None:
            records.extend(d.get("items") or d.get("records") or [])
            if not d.get("has_more"):
                break
            offset += PAGE
            continue
        names = d.get("fields") or []
        rids = d.get("record_id_list") or []
        for i, arr in enumerate(rows):
            records.append({"record_id": rids[i] if i < len(rids) else None,
                            "fields": dict(zip(names, arr))})
        if not d.get("has_more"):
            break
        offset += PAGE
    return records


def sync() -> dict:
    cfg = lark_cli.load_config()
    if not cfg.get("base_token") or not cfg.get("base_table_id"):
        return {"ok": False, "error": "config.json base_token / base_table_id 未配置"}
    conn = get_conn(cfg["db_path"])
    try:
        records = fetch_all_records(cfg)
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        seen_rids: set[str] = set()
        added = updated = 0
        for rec in records:
            rid = rec.get("record_id")
            f = rec.get("fields", {})
            raw_name = _val(f.get(F_NAME))
            if not rid or not raw_name:
                continue
            clean_name = "".join(str(raw_name).splitlines()).strip()
            if not clean_name:
                continue
            seen_rids.add(rid)
            row = {
                "name": clean_name,
                "credit_code": str(_val(f.get(F_CODE)) or "").strip() or None,
                "tag": str(_val(f.get(F_TAG)) or "").strip() or None,
                "relation": str(_val(f.get(F_REL)) or "").strip() or None,
                "open_status": str(_val(f.get(F_OPEN)) or "").strip() or None,
                "base_record_id": rid,
            }
            # 先按 record_id 匹配；旧台账迁来的记录 record_id 变了，回退按企业名匹配
            exist = conn.execute(
                "SELECT id FROM companies WHERE base_record_id=?", (rid,)).fetchone()
            if not exist:
                exist = conn.execute(
                    "SELECT id FROM companies WHERE name=?", (clean_name,)).fetchone()
            if exist:
                conn.execute(
                    "UPDATE companies SET name=:name, credit_code=:credit_code, "
                    "tag=:tag, relation=:relation, open_status=:open_status, "
                    "base_record_id=:base_record_id, status='active', synced_at=:now "
                    "WHERE id=:id",
                    {**row, "now": now, "id": exist["id"]})
                updated += 1
            else:
                conn.execute(
                    "INSERT INTO companies(name, credit_code, tag, relation, open_status, "
                    "status, base_record_id, synced_at) "
                    "VALUES(:name,:credit_code,:tag,:relation,:open_status,'active',"
                    ":base_record_id,:now)",
                    {**row, "now": now})
                added += 1
        # T1 里已删除的企业 → 本地标 removed（保留历史信号关联，不物理删）
        if seen_rids:
            marks = ",".join("?" * len(seen_rids))
            conn.execute(
                f"UPDATE companies SET status='removed' "
                f"WHERE base_record_id NOT IN ({marks}) AND status='active'",
                tuple(seen_rids))
        conn.commit()
        n = conn.execute(
            "SELECT COUNT(*) FROM companies WHERE status='active'").fetchone()[0]
    finally:
        conn.close()
    return {"ok": True, "added": added, "updated": updated, "active_total": n}


if __name__ == "__main__":
    print(json.dumps(sync(), ensure_ascii=False))
