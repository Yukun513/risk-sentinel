# -*- coding: utf-8 -*-
"""24 个自动源因子 T1 全链路对齐（extra_stock max + pccz 26 增量防重）测试。"""
from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from src.common import db as dbm
from src.subagents.normalizer.factors import FACTORS, T1_FACTOR_COLUMNS
from src.subagents.notifier import t1 as t1_mod
import sync_t1_auto as st_mod

ENT = {"name": "测试集团有限公司", "credit_code": "91510000000000001X", "category": "朗基系",
       "relation": "自有托管", "open_status": "开业", "is_core": True, "status": "active"}


def _t1_fields(**code_vals):
    fields = {"企业名称": ENT["name"], "统一社会信用代码": ENT["credit_code"], "异常因子数": 0,
              "异常总条数": 0, "当前最高风险": "无", "最近重大事件": ""}
    for code, v in code_vals.items():
        fields[FACTORS[code].name] = v
    return fields


def _mk_conn(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(dbm.SCHEMA)
    dbm.upsert_entity(conn, ENT)
    return conn


class TestExtraStockAndPccz26Chain(unittest.TestCase):
    def test_build_extra_stock_sources_and_boundaries(self):
        conn = _mk_conn(":memory:")
        try:
            conn.execute(
                "INSERT INTO aqc_factor_base(entity_name, factor_code, stock_total, updated_at) VALUES(?,?,?,?)",
                (ENT["name"], "17", 5, "2026-12-29"),
            )
            conn.execute(
                "INSERT INTO aqc_factor_base(entity_name, factor_code, stock_total, updated_at) VALUES(?,?,?,?)",
                (ENT["name"], "28", 3, "2026-12-29"),
            )
            raw = {ENT["name"]: {
                "tyc": {"counts": {"L17": 4, "L19": 12, "L20": 8, "L21": 1, "L22": 2, "L23": 3, "L25": 0, "L27": 1}},
                "qcc": {"counts": {"L20": 9}},  # 优先级低于 tyc，不应覆盖 tyc 的 8
            }}
            extra = st_mod.build_extra_stock(conn, raw, [ENT["name"]])[ENT["name"]]
            self.assertEqual(extra["17"], 5, "17 取爱企查存量 5 与天眼查 4 的较大值")
            self.assertEqual(extra["28"], 3)
            self.assertEqual(extra["19"], 12)
            self.assertEqual(extra["20"], 8, "同优先级 tyc 优先于 qcc")
            self.assertIn("25", extra)  # 0 也是有效值，max 对齐不会误降
            self.assertNotIn("26", extra, "26 不走 extra_stock，由 pccz 增量累加")
            self.assertNotIn("01", extra, "01-10 不被动 max 覆盖")
            # 商业源未采到时不得写 0 覆盖
            extra2 = st_mod.build_extra_stock(conn, {ENT["name"]: {"tyc": {"counts": {}}}}, [ENT["name"]])[ENT["name"]]
            self.assertEqual(set(extra2.keys()), {"17", "28"})
        finally:
            conn.close()

    def test_extra_stock_plan_is_max_only_and_no_t1_applied_pollution(self):
        conn = _mk_conn(":memory:")
        try:
            recs = [{"record_id": "rec1", "fields": _t1_fields(**{"01": 3, "20": 10, "26": 2})}]
            updates, applied, details, _ = t1_mod.plan_t1_updates(
                conn, recs, mode="accumulate", sources=["__extra_stock_only__"],
                accumulate_codes=set(),
                extra_stock={ENT["name"]: {"01": 1, "20": 14, "26": 0}},
            )
            upd = updates["rec1"]
            self.assertNotIn(FACTORS["01"].name, upd, "extra_stock 值小于现值时不改小")
            self.assertEqual(upd[FACTORS["20"].name], 14, "extra_stock 值大于现值时按 max 提升")
            self.assertEqual(upd["异常总条数"], 3 + 14 + 2)
            self.assertEqual(applied["rec1"], [], "纯存量对齐不应标记 t1_applied 事件累加")
        finally:
            conn.close()

    def test_pccz26_baseline_then_increment_and_no_t2_duplicate(self):
        with tempfile.TemporaryDirectory() as td:
            conn = _mk_conn(str(Path(td) / "t.db"))
            try:
                cfg = {"feishu": {"base_token": "b", "identity": "user",
                                  "tables": {"t1": "tbl_t1", "t2": "tbl_t2"}}}
                t1_state = {"rec1": _t1_fields(**{"26": 10, "20": 5})}

                def fake_batch(c, updates):
                    for _rid, fields in updates.items():
                        t1_state["rec1"].update(fields)

                # 预置 1 条历史 pccz 事件（非本轮抓到），用于验证首扫不倒灌
                pre_ev = {
                    "norm_key": f"{ENT['name']}|pccz|old_1", "entity_name": ENT["name"],
                    "credit_code": ENT["credit_code"], "category": "破产",
                    "subcategory": "26 破产申请", "title": "历史申请公告", "occur_date": "2026-01-01",
                    "found_at": "2026-01-02T00:00:00", "amount": None, "case_no": "",
                    "court": "", "source": "pccz", "source_url": "", "evidence_path": "",
                    "level": "P1", "status": "待确认", "confidence": 100, "detail": {},
                }
                dbm.insert_event(conn, pre_ev)
                conn.commit()

                fetch_rows = [
                    {"id": "A1", "title": "破产申请审查公告", "type": "破产审查", "date": "2026-12-28", "url": "u1"},
                    {"id": "A2", "title": "申请人申请重整", "type": "破产申请", "date": "2026-12-29", "url": "u2"},
                    {"id": "B1", "title": "破产受理公告", "type": "破产案件", "date": "2026-12-29", "url": "u3"},
                ]
                with mock.patch.object(t1_mod, "_batch_update_t1", side_effect=fake_batch), \
                     mock.patch.object(t1_mod, "fetch_t1_records", side_effect=lambda _c: [{"record_id": "rec1", "fields": dict(t1_state["rec1"])}]):
                    # 第 1 轮：抓到 A1/A2（26），B1 是受理(27)应被过滤；旧 old_1 属基线，T1 26 只 +2
                    r1 = st_mod.align_pccz26(conn, cfg, [dict(ENT)], write_db=True,
                                              fetcher=lambda _n: fetch_rows)
                    self.assertEqual(r1["pccz_new_events"], 2, str(r1))
                    self.assertEqual(t1_state["rec1"][FACTORS["26"].name], 12, "基线 old_1 不累加，只加 A1/A2")

                    # 同日/次日重跑相同列表：T1 不再增加（幂等）
                    r2 = st_mod.align_pccz26(conn, cfg, [dict(ENT)], write_db=True,
                                              fetcher=lambda _n: fetch_rows)
                    self.assertEqual(r2["pccz_new_events"], 0)
                    self.assertEqual(t1_state["rec1"][FACTORS["26"].name], 12)

                    # 第 2 轮新增 1 条 A3：只 +1
                    fetch_rows.append({"id": "A3", "title": "破申申请审查", "type": "破申", "date": "2026-12-30", "url": "u4"})
                    st_mod.align_pccz26(conn, cfg, [dict(ENT)], write_db=True,
                                        fetcher=lambda _n: fetch_rows)
                    self.assertEqual(t1_state["rec1"][FACTORS["26"].name], 13)

                # 所有本地 pccz 26 事件都已预写 feishu_sync，不会经 sync_events 二次写 T2
                unsynced = [
                    r[0] for r in conn.execute(
                        "SELECT e.norm_key FROM events e LEFT JOIN feishu_sync f "
                        "ON f.norm_key=e.norm_key AND f.table_name='tbl_t2' WHERE f.norm_key IS NULL "
                        "AND e.norm_key LIKE '%|pccz|pccz_%'"
                    ).fetchall()
                ]
                self.assertEqual(unsynced, [])
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()


class TestScopedSyncEvents(unittest.TestCase):
    def test_only_norm_keys_never_flushes_backlog(self):
        from src.subagents.notifier import feishu as fmod
        conn = _mk_conn(":memory:")
        try:
            for i in ("new1", "old_backlog"):
                dbm.insert_event(conn, {
                    "norm_key": f"{ENT['name']}|aiqicha|{i}", "entity_name": ENT["name"],
                    "credit_code": ENT["credit_code"], "category": "司法", "subcategory": "18 开庭公告",
                    "title": f"开庭公告 {i}", "occur_date": "2026-12-29", "found_at": "2026-12-29T10:00:00",
                    "amount": None, "case_no": "", "court": "", "source": "aiqicha", "source_url": "",
                    "evidence_path": "", "level": "P2", "status": "待确认", "confidence": 100, "detail": {},
                })
            conn.commit()
            cfg = {"feishu": {"base_token": "b", "identity": "user", "tables": {"t2": "tbl_t2"}}}
            with mock.patch.object(fmod, "fetch_t2_case_index", return_value={}), \
                 mock.patch.object(fmod, "_batch_create", return_value=["rec_new"]) as m_bc:
                # 空集合：一条都不写
                r0 = fmod.sync_events(conn, cfg, to="t2", only_norm_keys=set())
                self.assertEqual(r0["created"], 0)
                self.assertEqual(m_bc.call_count, 0)
                # 只传 new1：积压的 old_backlog 绝不写 T2
                nk_new = f"{ENT['name']}|aiqicha|new1"
                r1 = fmod.sync_events(conn, cfg, to="t2", only_norm_keys=[nk_new])
                self.assertEqual(r1["created"], 1)
                sent_recs = m_bc.call_args[0][2]
                self.assertTrue(all("new1" in r["事件摘要"] for r in sent_recs), str(sent_recs))
        finally:
            conn.close()
