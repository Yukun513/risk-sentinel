# -*- coding: utf-8 -*-
"""35 标准因子映射、爱企查工商 diff/防蜜罐、T1 写回与幂等保护测试。"""
from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src.common import db as dbm
from src.common.pace import PaceState
from src.subagents.collector import aiqicha_adapter
from src.subagents.collector.base import RawItem
from src.subagents.normalizer.events import build_event, build_events
from src.subagents.normalizer.factors import FACTORS, T1_FACTOR_COLUMNS, parse_factor
from src.subagents.notifier import feishu as F
from src.subagents.notifier import t1 as T1

ENT = {
    "name": "朗基地产集团有限公司",
    "credit_code": "915101006743279232",
    "category": "朗基系",
    "relation": "自有托管",
    "open_status": "开业",
    "is_core": True,
    "status": "active",
    "aliases": [],
}


def _basic(**kw):
    directors = kw.get("directors", [("杨绍伟", "董事长"), ("冯素兰", "经理")])
    shareholders = kw.get("shareholders", ["股东A", "股东B"])
    return {
        "basicData": {
            "entName": kw.get("ent_name", ENT["name"]),
            "unifiedCode": kw.get("credit_code", ENT["credit_code"]),
            "legalPerson": kw.get("legal_person", "冯素兰"),
            "regCapital": kw.get("reg_capital", "66,666万(元)"),
            "paidinCapital": kw.get("paidin_capital", "66,666万(元)"),
            "regAddr": kw.get("reg_addr", "成都市青羊区A街1号"),
            "scope": kw.get("scope", "房地产开发经营"),
            "openStatus": kw.get("open_status", "开业"),
            "prevEntName": [],
        },
        "directorsData": {"total": len(directors), "list": [{"name": n, "title": t} for n, t in directors]},
        "shareholdersData": {"total": len(shareholders), "list": [{"name": s} for s in shareholders]},
        "investRecordData": {"total": kw.get("invest_total", 20)},
    }


def _collect_kwargs(search_status="开业", basic=None, suspect="李*", stock_lists=None):
    stock_lists = stock_lists or {}

    def fake_compdata(sess, path, pid, params=None, need_sign=True):
        ep = path.rsplit("/", 1)[-1]
        data = stock_lists.get(ep, [])
        return {"status": 0, "data": {"total": len(data), "list": data}}

    cfg = {"sources": {"aiqicha_profile": "unused"}, "pace": {"aiqicha_sub_interval_sec": 0}}
    return cfg, dict(search_status=search_status, basic=basic or _basic(), suspect=suspect, compdata=fake_compdata)


def _run_aqc(conn, cfg, search_info, basic, suspect, compdata, today):
    pace = PaceState(interval_sec=0, daily_limit=100)
    with mock.patch.object(aiqicha_adapter, "make_session", return_value=object()), \
         mock.patch.object(aiqicha_adapter, "search_company", return_value=search_info), \
         mock.patch.object(aiqicha_adapter, "fetch_basic_all", side_effect=lambda s, p: basic), \
         mock.patch.object(aiqicha_adapter, "fetch_suspect_holder", return_value=suspect), \
         mock.patch.object(aiqicha_adapter, "fetch_risk_intel", return_value=[]), \
         mock.patch.object(aiqicha_adapter, "_fetch_compdata", side_effect=compdata):
        return aiqicha_adapter.collect(cfg, [dict(ENT)], pace, conn=conn, today=today)


class TestFactorsAndMapping(unittest.TestCase):
    def test_35_factors_exact_t1_names(self):
        self.assertEqual(len(FACTORS), 35)
        self.assertEqual(len(T1_FACTOR_COLUMNS), 35)
        self.assertIn("01 企业名称变更", T1_FACTOR_COLUMNS)
        self.assertIn("27 破产受理重整清算", T1_FACTOR_COLUMNS)
        self.assertIn("35 评级下调/实控人风险", T1_FACTOR_COLUMNS)

    def test_all_event_categories_valid_in_t2(self):
        valid_cats = set(F.EVENT_CATEGORIES)
        for f in FACTORS.values():
            self.assertIn(f.category, valid_cats, f"{f.name} 一级类别非法")

    def test_parse_factor_legacy_aliases(self):
        self.assertEqual(parse_factor("破产受理").code, "27")
        self.assertEqual(parse_factor("27 破产受理重整清算").code, "27")
        self.assertEqual(parse_factor("破产受理重整清算").code, "27")
        self.assertIsNone(parse_factor("风险总量变动"))

    def test_pccz_subcategory_unified_but_level_preserved(self):
        ev1 = build_event(RawItem(source="pccz", source_id="a", title=f"{ENT['name']}破产申请审查公告"), ENT)
        self.assertEqual((ev1["subcategory"], ev1["level"], ev1["category"]), ("26 破产申请", "P0", "破产"))
        ev2 = build_event(RawItem(source="pccz", source_id="b", title=f"{ENT['name']}破产受理公告"), ENT)
        self.assertEqual((ev2["subcategory"], ev2["level"]), ("27 破产受理重整清算", "P0"))
        self.assertEqual(ev2["detail"]["sub_type"], "破产受理")
        ev3 = build_event(RawItem(source="pccz", source_id="c", title=f"{ENT['name']}重整计划草案公告"), ENT)
        self.assertEqual((ev3["subcategory"], ev3["level"]), ("27 破产受理重整清算", "P1"))

    def test_rmfygg_litigation_unified_to_35(self):
        cases = [
            ("开庭传票", "18 开庭公告", "P2"),
            ("起诉状副本及开庭传票", "18 开庭公告", "P2"),
            ("裁判文书（执行）", "19 裁判文书", "P2"),
            ("执行文书", "20 被执行人", "P0"),
            ("拍卖公告", "25 司法拍卖", "P1"),
            ("变卖公告", "25 司法拍卖", "P1"),
        ]
        for nt, exp_sub, exp_lv in cases:
            grp = "litigation"
            it = RawItem(source="rmfygg", source_id=nt, title=f"{nt}｜{ENT['name']}",
                         extra={"announcement_type": nt, "group": grp})
            ev = build_event(it, ENT)
            self.assertEqual((ev["subcategory"], ev["level"]), (exp_sub, exp_lv), nt)
            self.assertIn(ev["subcategory"], T1_FACTOR_COLUMNS)
            rec = F.event_to_t2(ev, ENT)
            self.assertTrue(rec["建议动作"] != F.DEFAULT_ADVICE[1])

    def test_unmapped_non35_items_dropped(self):
        it = RawItem(source="rmfygg", source_id="x", title=f"{ENT['name']}送达公告",
                     extra={"announcement_type": "送达公告", "group": "litigation"})
        self.assertIsNone(build_event(it, ENT))
        risk_it = RawItem(source="aiqicha", source_id="r1", title="风险总量",
                          extra={"change_type": "risk_change"})
        self.assertIsNone(build_event(risk_it, ENT))


class TestAiqichaBizDiffAndHoneyPot(unittest.TestCase):
    def _search(self, status="开业"):
        return {"pid": "66233188314283", "self_risk": 10, "union_risk": 12,
                "open_status": status, "reg_no": ENT["credit_code"], "logged_in": 1}

    def test_ajax_header_signature_format(self):
        h = aiqicha_adapter._ajax_headers("12345")
        raw = base64.b64decode(h["aqc_ssr"]).decode("utf-8")
        ts, rest = raw.split("cal110", 1)
        self.assertTrue(ts.isdigit())
        self.assertEqual(rest, aiqicha_adapter.UA)
        self.assertEqual(h["Zx-Open-Url"], "https://aiqicha.baidu.com/company_detail_12345")

    def test_baseline_then_diff_01_08_10_and_28_list(self):
        with tempfile.TemporaryDirectory() as td:
            conn = dbm.connect(str(Path(td) / "t.db"))
            dbm.upsert_entity(conn, ENT)
            cfg, kw = _collect_kwargs()
            cfg["pace"] = {"aiqicha_sub_interval_sec": 0}
            pledge1 = {"dataId": "p1", "equalityPledgor": ENT["name"],
                       "equalityPawnee": "甲银行", "equalityPledgeStatusCode": "有效"}
            lists1 = {"abnormalAjax": [], "stockFreezeAjax": [], "equityPledgeAjax": [pledge1]}
            kw["stock_lists"] = lists1

            def compdata1(sess, path, pid, params=None, need_sign=True):
                data = lists1.get(path.rsplit("/", 1)[-1], [])
                return {"status": 0, "data": {"total": len(data), "list": data}}

            # 第 1 次：只建基线
            r1 = _run_aqc(conn, cfg, self._search("开业"), _basic(), "李*", compdata1, "2026-12-29 09:00:00")
            conn.commit()
            self.assertEqual(r1.status, "ok", r1.error)
            self.assertEqual(len(r1.items), 0)

            # 第 2 次：改法代、注册资本、新增一名董事、改实控人脱敏姓氏、新增股权出质明细
            pledge2 = {"dataId": "p2", "equalityPledgor": ENT["name"],
                       "equalityPawnee": "乙信托", "equalityPledgeStatusCode": "有效"}
            lists2 = dict(lists1, equityPledgeAjax=[pledge1, pledge2])

            def compdata2(sess, path, pid, params=None, need_sign=True):
                data = lists2.get(path.rsplit("/", 1)[-1], [])
                return {"status": 0, "data": {"total": len(data), "list": data}}

            b2 = _basic(legal_person="张三", reg_capital="70,000万(元)",
                        directors=[("杨绍伟", "董事长"), ("冯素兰", "经理"), ("王新", "董事")])
            r2 = _run_aqc(conn, cfg, self._search("注销"), b2, "王*", compdata2, "2026-12-29 10:00:00")
            conn.commit()
            evs = build_events(r2.items, [ENT])
            by_sub = {e["subcategory"]: e for e in evs}
            self.assertEqual(by_sub["06 法定代表人变更"]["detail"]["extra"]["before"], "冯素兰")
            self.assertEqual(by_sub["06 法定代表人变更"]["detail"]["extra"]["after"], "张三")
            self.assertIn("04 注册资本变更", by_sub)
            self.assertIn("07 主要人员变更", by_sub)
            self.assertIn("09 实控人变更", by_sub)
            self.assertIn("28 股权出质", by_sub)
            self.assertIn("10 经营状态变更", by_sub)
            self.assertEqual(by_sub["10 经营状态变更"]["level"], "P0")
            # 二级全部属于 35 因子标准列名
            for e in evs:
                self.assertIn(e["subcategory"], T1_FACTOR_COLUMNS)

            # 第 3 次：同样数据复跑，不得再产事件
            r3 = _run_aqc(conn, cfg, self._search("注销"), b2, "王*", compdata2, "2026-12-29 11:00:00")
            self.assertEqual(len(r3.items), 0)
            conn.close()

    def test_honeypot_credit_code_mismatch_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            conn = dbm.connect(str(Path(td) / "t.db"))
            dbm.upsert_entity(conn, ENT)
            cfg, kw = _collect_kwargs()

            def fake_compdata(sess, path, pid, params=None, need_sign=True):
                return {"status": 0, "data": {"total": 0, "list": []}}

            bad_basic = _basic(credit_code="99999999999999999X")
            r = _run_aqc(conn, cfg, self._search(), bad_basic, "李*", fake_compdata, "2026-12-29 09:00:00")
            self.assertEqual(r.status, "failed")
            self.assertIn("信用代码不一致", r.error)
            row = conn.execute("SELECT COUNT(*) FROM aqc_biz_snapshot").fetchone()[0]
            self.assertEqual(row, 0)
            conn.close()


class TestT1SyncPlanAndIdempotency(unittest.TestCase):
    def _setup_db(self, td: Path):
        conn = dbm.connect(str(td / "t1.db"))
        dbm.upsert_entity(conn, ENT)
        # 2 条破产受理（L27）+ 1 条立案（L17，mock source=rmfygg）
        for item in (
            RawItem(source="pccz", source_id="b0", title=f"{ENT['name']}破产受理公告"),
            RawItem(source="pccz", source_id="b10", title=f"{ENT['name']}破产重整公告"),
        ):
            ev = build_event(item, ENT)
            dbm.insert_event(conn, ev)
        rm_item = RawItem(source="rmfygg", source_id="rm1", title=f"起诉状副本｜{ENT['name']}",
                          extra={"announcement_type": "起诉状副本", "group": "litigation"})
        dbm.insert_event(conn, build_event(rm_item, ENT))
        # 存量基线：24 平台=0（T1 现有=10）、11 平台=2（T1 现有=0）
        conn.executescript(aiqicha_adapter.SNAPSHOT_SCHEMA)
        for code, st in (("11", 2), ("24", 0), ("28", 1), ("32", 20)):
            conn.execute(
                "INSERT INTO aqc_factor_base(entity_name, factor_code, stock_total) VALUES(?,?,?)",
                (ENT["name"], code, st),
            )
        conn.commit()
        return conn

    def _t1_records(self):
        return [{"record_id": "rec1", "fields": {
            "企业名称": ENT["name"], "统一社会信用代码": ENT["credit_code"],
            "24 股权冻结": 10, "28 股权出质": 5, "22 限制高消费": 6, "17 立案信息": 30,
            "异常因子数": 4, "异常总条数": 51, "当前最高风险": ["P1"], "最近重大事件": "股权冻结10",
        }}]

    def test_accumulate_preserves_stock_and_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            conn = self._setup_db(Path(td))
            try:
                recs = self._t1_records()
                # 默认白名单（01–10）下，17/27 等已有天眼查基数的非存量因子不得累加，防与 rmfygg/pccz 重复
                updates, applied, _, _ = T1.plan_t1_updates(
                    conn, recs, mode="accumulate", stock_policy="max",
                    sources=["pccz", "rmfygg", "aiqicha"], seed_existing=True,
                )
                upd = updates["rec1"]
                self.assertNotIn("27 破产受理重整清算", upd)
                self.assertNotIn("17 立案信息", upd)
                self.assertNotIn("22 限制高消费", upd)
                self.assertEqual(applied.get("rec1", []), [])
                self.assertEqual(upd["11 经营异常"], 2)      # 存量因子 max(0,2)=2 仍补入
                self.assertEqual(upd["32 对外投资"], 20)     # 存量因子 max(0,20)=20 仍补入

                # 显式放开白名单后，非存量事件可累加且幂等
                updates2, applied2, _, _ = T1.plan_t1_updates(
                    conn, recs, mode="accumulate", stock_policy="max",
                    sources=["pccz", "rmfygg", "aiqicha"], seed_existing=True,
                    accumulate_codes={"27", "17"},
                )
                upd2 = updates2["rec1"]
                self.assertEqual(upd2["27 破产受理重整清算"], 2)
                self.assertEqual(upd2["17 立案信息"], 31)
                self.assertEqual(len(applied2["rec1"]), 3)
            finally:
                conn.close()

    def test_full_numbers_and_rerun_no_double_add(self):
        with tempfile.TemporaryDirectory() as td:
            conn = self._setup_db(Path(td))
            recs = self._t1_records()
            with mock.patch.object(T1, "_batch_update_t1") as m_upd:
                r1 = T1.sync_t1(conn, {
                    "raw_dir": str(Path(td) / "raw"),
                    "feishu": {"base_token": "b", "tables": {"t1": "tbl1"}},
                }, mode="accumulate", sources=["pccz", "rmfygg", "aiqicha"], records=recs,
                    seed_existing=True, accumulate_codes={"27", "17"})
                self.assertEqual(r1["updated"], 1)
                self.assertEqual(m_upd.call_count, 1)
                sent = m_upd.call_args[0][1]["rec1"]
                self.assertEqual(sent["27 破产受理重整清算"], 2)
                self.assertEqual(sent["17 立案信息"], 31)  # 30 + 1
                self.assertEqual(sent.get("24 股权冻结", 10), 10)  # max(10,0)=10 不降
                self.assertEqual(sent.get("28 股权出质", 5), 5)    # max(5,1)=5 不降
                self.assertEqual(sent["11 经营异常"], 2)            # max(0,2)=2 新增补上
                self.assertEqual(sent["32 对外投资"], 20)           # max(0,20)=20 存量补入
                self.assertEqual(sent["异常因子数"], 7)              # 11,17,22,24,27,28,32 共 7 项非零
                # 总和：原 51 + 17 加 1 + 27 加 2 + 11 加 2 + 32 加 20 = 76
                self.assertEqual(sent["异常总条数"], 76)
                self.assertEqual(sent["当前最高风险"], "P0")
                self.assertEqual(sent["最近重大事件"], "立案信息31；对外投资20；股权冻结10")

                # 模拟飞书已落库：把 sent 合入假记录再拉一次，应无新增更新
                merged = dict(recs[0]["fields"])
                merged.update(sent)
                r2 = T1.sync_t1(conn, {
                    "raw_dir": str(Path(td) / "raw"),
                    "feishu": {"base_token": "b", "tables": {"t1": "tbl1"}},
                }, mode="accumulate", sources=["pccz", "rmfygg", "aiqicha"],
                    records=[{"record_id": "rec1", "fields": merged}], seed_existing=True,
                    accumulate_codes={"27", "17"})
                self.assertEqual(r2["planned"], 0)
                self.assertEqual(r2["updated"], 0)
                self.assertEqual(m_upd.call_count, 1)
            conn.close()

    def test_local_count_only_overwrites_covered_sources(self):
        with tempfile.TemporaryDirectory() as td:
            conn = self._setup_db(Path(td))
            updates, _, _, _ = T1.plan_t1_updates(
                conn, self._t1_records(), mode="local_count", sources=["pccz"],
            )
            upd = updates["rec1"]
            self.assertEqual(upd["27 破产受理重整清算"], 2)
            # 未选 rmfygg，17 立案信息不得被刷成 0 或本地 1
            self.assertNotIn("17 立案信息", upd)
            self.assertNotIn("22 限制高消费", upd)
            conn.close()

    def test_default_no_double_count_backlog_but_counts_new_events(self):
        """默认不把基线前积压事件或非白名单公告事件加到 T1；白名单内基线后新事件正常累加。"""
        with tempfile.TemporaryDirectory() as td:
            conn = self._setup_db(Path(td))
            try:
                recs = self._t1_records()
                cfg = {"raw_dir": str(Path(td) / "raw"),
                       "feishu": {"base_token": "b", "tables": {"t1": "tbl1"}}}
                with mock.patch.object(T1, "_batch_update_t1"):
                    T1.sync_t1(conn, cfg, sources=["pccz"], records=recs)

                ev_new = build_event(RawItem(source="rmfygg", source_id="new1",
                                             title=f"{ENT['name']}开庭传票", extra={
                                                 "announcement_type": "开庭传票", "group": "litigation"}), ENT)
                dbm.insert_event(conn, ev_new)
                # 基线后新入库的白名单工商变更（04 注册资本）可累加
                ev_biz = build_event(RawItem(source="aiqicha", source_id="biz_new1",
                                             title="注册资本变更", extra={
                                                 "change_type": "biz_change", "factor_code": "04",
                                                 "before": "10000万", "after": "20000万"}), ENT)
                dbm.insert_event(conn, ev_biz)
                conn.commit()
                updates, applied, _, _ = T1.plan_t1_updates(conn, recs, mode="accumulate", sources=["rmfygg", "aiqicha"])
                self.assertNotIn("18 开庭公告", updates.get("rec1", {}))  # 非白名单 rmfygg 公告默认不累加
                changed = {k: v for k, v in updates["rec1"].items() if k[:2].isdigit()}
                self.assertEqual(changed.get("04 注册资本变更"), 1)
                self.assertEqual(len(applied["rec1"]), 1)
                self.assertEqual(applied["rec1"][0][0], ev_biz["norm_key"])
            finally:
                conn.close()


    def test_baseline_cutoff_does_not_swallow_new_run_events(self):
        """run --feishu 首次同步：cutoff 前的历史事件入基线不累加，cutoff 后的新事件正常累加且不被误标 applied。"""
        with tempfile.TemporaryDirectory() as td:
            conn = self._setup_db(Path(td))  # 已有 2 条 pccz 事件
            conn.execute("UPDATE events SET created_at='2026-12-28 10:00:00'")
            conn.commit()
            ev_new = build_event(RawItem(source="pccz", source_id="p_new_after_cutoff",
                                         title=f"{ENT['name']}破产受理公告",
                                         extra={"announcement_type": "破产公告"}), ENT)
            dbm.insert_event(conn, ev_new)
            conn.execute(
                "UPDATE events SET created_at='2026-12-29 10:05:00' WHERE norm_key=?",
                (ev_new["norm_key"],),
            )
            conn.commit()
            recs = [{"record_id": "rec1", "fields": {
                "企业名称": ENT["name"], "统一社会信用代码": ENT["credit_code"],
                "27 破产受理重整清算": 5, "异常因子数": 1, "异常总条数": 5,
            }}]
            cfg = {"raw_dir": str(Path(td) / "raw"),
                   "feishu": {"base_token": "b", "tables": {"t1": "tbl1"}}}
            with mock.patch.object(T1, "_batch_update_t1") as m_upd:
                r1 = T1.sync_t1(conn, cfg, sources=["pccz"], records=recs,
                                baseline_cutoff="2026-12-29 10:00:00", accumulate_codes={"27"})
            self.assertEqual(r1["updated"], 1)
            sent = m_upd.call_args[0][1]["rec1"]
            self.assertEqual(sent["27 破产受理重整清算"], 6)  # 5 + 1（只加 cutoff 后那 1 条）
            # cutoff 后的新事件不得因基线种子写入被误登记为已处理之外的重复，而是正常 applied 且重跑幂等
            applied_nks = {r[0] for r in conn.execute(
                "SELECT norm_key FROM t1_applied WHERE norm_key != ?", (T1.SEED_SENTINEL,)
            ).fetchall()}
            self.assertIn(ev_new["norm_key"], applied_nks)
            self.assertEqual(len(applied_nks), 3)  # 1 新事件已应用 + 2 条基线历史种子
            with mock.patch.object(T1, "_batch_update_t1") as m_upd2:
                r2 = T1.sync_t1(conn, cfg, sources=["pccz"],
                                records=[{"record_id": "rec1", "fields": {
                                    **recs[0]["fields"], **sent}}])
            self.assertEqual(r2["planned"], 0)
            self.assertEqual(m_upd2.call_count, 0)
            conn.close()

    def test_t2_row_uses_short_subcategory_and_caliber_note(self):
        from src.subagents.notifier import feishu as fs_mod
        # T2 二级用短名对齐朱紫怡明细脚本口径；rmfygg 20 被执行人备注须带近似口径说明
        ev = build_event(RawItem(source="rmfygg", source_id="zx1",
                                 title=f"{ENT['name']}执行公告", case_no="(2026)川01执1号",
                                 extra={"announcement_type": "执行公告", "group": "litigation"}), ENT)
        rec = fs_mod.event_to_t2(ev, ENT)
        self.assertEqual(ev["subcategory"], "20 被执行人")
        self.assertEqual(rec["事件二级"], "被执行人")
        self.assertEqual(rec["事件一级"], "司法执行")
        self.assertIn("近似口径", rec["备注"])
        self.assertEqual(ev["level"], "P0")

    def test_sync_events_dedupes_by_case_no_against_existing_t2(self):
        import sqlite3
        from src.subagents.notifier import feishu as fs_mod
        conn = sqlite3.connect(":memory:")
        try:
            conn.row_factory = sqlite3.Row
            conn.executescript(dbm.SCHEMA)
            dbm.upsert_entity(conn, ENT)
            ev = build_event(RawItem(source="rmfygg", source_id="kt_dup",
                                     title=f"{ENT['name']}开庭公告", case_no="(2026)川01民初99号",
                                     extra={"announcement_type": "开庭传票", "group": "litigation"}), ENT)
            dbm.insert_event(conn, ev)
            conn.commit()
            cfg = {"feishu": {"base_token": "b", "identity": "user", "tables": {"t2": "tbl_t2"}}}
            remote = {(ENT["name"], "开庭公告", "(2026)川01民初99号"): "rec_existing_1"}
            with mock.patch.object(fs_mod, "fetch_t2_case_index", return_value=remote), \
                 mock.patch.object(fs_mod, "_batch_create") as m_bc:
                res = fs_mod.sync_events(conn, cfg, to="t2")
                self.assertEqual(res["created"], 0)
                self.assertEqual(res["deduped"], 1)
                m_bc.assert_not_called()
            row = conn.execute("SELECT record_id FROM feishu_sync WHERE norm_key=?", (ev["norm_key"],)).fetchone()
            self.assertEqual(row[0], "rec_existing_1")
        finally:
            conn.close()


class TestCliT1Wiring(unittest.TestCase):
    def test_run_feishu_syncs_t1_by_default_and_honours_no_t1(self):
        import sys
        from src.main_agent import cli

        base_argv = ["prog", "run", "--sources", "aiqicha", "--feishu"]
        fake_r = {
            "run_id": "r1", "mode": "dry-run", "entities": 1, "total_new": 0,
            "stats": {"aiqicha": {"status": "ok", "items": 0, "matched": 0, "new_events": 0, "duplicates": 0}},
            "started_at": "2026-12-29 10:00", "ended_at": "2026-12-29 10:05", "events": [],
        }
        for extra, exp_calls in (([], 1), (["--no-t1"], 0)):
            with mock.patch.object(sys, "argv", base_argv + extra), \
                 mock.patch.object(cli.orchestrator, "run", return_value=fake_r), \
                 mock.patch.object(cli, "load_config", return_value={"feishu": {}, "db_path": ":memory:"}), \
                 mock.patch.object(cli.dbm, "connect", return_value=mock.MagicMock()), \
                 mock.patch.object(cli.feishu, "sync_events", return_value={"created": 0, "table": "t2"}), \
                 mock.patch.object(cli.feishu, "log_collect", return_value={"created": 1}), \
                 mock.patch.object(cli.t1_mod, "sync_t1", return_value={"updated": 0, "planned": 0, "mode": "accumulate"}) as m_t1:
                self.assertEqual(cli.main(), 0)
                self.assertEqual(m_t1.call_count, exp_calls)


if __name__ == "__main__":
    unittest.main()


class TestSearchDuplicateNames(unittest.TestCase):
    def test_prefers_matching_credit_code_over_first_same_name(self):
        import json as _json
        from unittest import mock as _mock
        pd = {"result": {"resultList": [
            {"titleName": "<em>陕西大江置业有限公司</em>", "regNo": "OLD_CC", "pid": "p_old", "openStatus": "注销", "risk": {"selfRiskTotal": 2}},
            {"titleName": "<em>陕西大江置业有限公司</em>", "regNo": "91610112MAKLRY280U", "pid": "p_right", "openStatus": "开业", "risk": {"selfRiskTotal": 0}},
        ]}, "isLogin": 1}
        html = "<script>window.pageData = " + _json.dumps(pd) + ";</script>"
        sess = _mock.Mock()
        sess.get.return_value = _mock.Mock(text=html)
        got = aiqicha_adapter.search_company(sess, "陕西大江置业有限公司", expected_cc="91610112MAKLRY280U")
        self.assertEqual(got["pid"], "p_right")
        self.assertEqual(got["open_status"], "开业")


class TestAiqichaPureRequestsAndRiskIntel(unittest.TestCase):
    def test_resolve_cookie_priority_and_session(self):
        with mock.patch.dict("os.environ", {"AIQICHA_COOKIE": "BDUSS=env_ck"}, clear=False):
            self.assertEqual(aiqicha_adapter.resolve_cookie_str({"sources": {"aiqicha_cookie": "BDUSS=cfg"}}), "BDUSS=env_ck")
        with mock.patch.dict("os.environ", {"AIQICHA_COOKIE": ""}, clear=False), \
             mock.patch.object(aiqicha_adapter, "export_cookies_cdp", return_value=[]), \
             mock.patch.object(aiqicha_adapter, "export_cookies", return_value=[]):
            self.assertEqual(aiqicha_adapter.resolve_cookie_str({"sources": {"aiqicha_cookie": "BDUSS=cfg"}}), "BDUSS=cfg")
            sess = aiqicha_adapter.make_session({"sources": {"aiqicha_cookie": "BDUSS=cfg; PTOKEN=x"}})
            self.assertEqual(sess.headers["Cookie"], "BDUSS=cfg; PTOKEN=x")
            # 全部来源均无 Cookie 时返回 None
            self.assertIsNone(aiqicha_adapter.make_session({"sources": {}}))
            with mock.patch.object(aiqicha_adapter, "export_cookies", return_value=[{"name": "BDUSS", "value": "prof_ck", "domain": ".baidu.com"}]):
                sess2 = aiqicha_adapter.make_session(Path("some_profile"))
                self.assertEqual(sess2.cookies.get("BDUSS", domain=".baidu.com"), "prof_ck")

    def test_intel_baseline_then_increment_and_dedup(self):
        import sqlite3
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(dbm.SCHEMA)
        dbm.upsert_entity(conn, ENT)
        day1, day2 = "2026-12-28", "2026-12-29"
        base_intel = [
            {"changeDate": "2026-12-03", "changeContent": "新增 被执行人"},
            {"changeDate": "2026-12-20", "changeContent": "新增 限制消费令 变更"},
        ]
        obj = TestAiqichaBizDiffAndHoneyPot()
        search_info = obj._search()
        with mock.patch.object(aiqicha_adapter, "make_session", return_value=object()), \
             mock.patch.object(aiqicha_adapter, "search_company", return_value=search_info), \
             mock.patch.object(aiqicha_adapter, "fetch_basic_all", side_effect=lambda s, p: _basic()), \
             mock.patch.object(aiqicha_adapter, "fetch_suspect_holder", return_value=""), \
             mock.patch.object(aiqicha_adapter, "fetch_risk_intel", return_value=base_intel), \
             mock.patch.object(aiqicha_adapter, "_fetch_compdata", side_effect=lambda s, p, pid, params=None, need_sign=True: {"status": 0, "data": {"total": 0, "list": []}}):
            cfg = {"sources": {"aiqicha_profile": "unused"}, "pace": {"aiqicha_sub_interval_sec": 0}}
            pace = PaceState(interval_sec=0, daily_limit=100)
            r1 = aiqicha_adapter.collect(cfg, [dict(ENT)], pace, conn=conn, today=day1)
            self.assertEqual(r1.status, "ok", r1.error)
            self.assertEqual(len(r1.items), 0, "首扫 selfIntelData 只建基线不产事件")

            day2_intel = base_intel + [
                {"changeDate": "2026-12-28", "changeContent": "新增 限制消费令 变更"},
                {"changeDate": "2026-12-28", "changeContent": "新增 终本案件 变更"},
                {"changeDate": "2026-12-28", "changeContent": "新增 破产重整 变更"},
                {"changeDate": "2026-12-28", "changeContent": "新增 法定代表人 变更"},
            ]
            with mock.patch.object(aiqicha_adapter, "fetch_risk_intel", return_value=day2_intel):
                r2 = aiqicha_adapter.collect(cfg, [dict(ENT)], pace, conn=conn, today=day2)
            codes = sorted(ev.extra["factor_code"] for ev in r2.items if ev.extra.get("change_type") == "risk_intel")
            self.assertEqual(codes, ["22", "23", "27"], "只产 22/23/27 新动态，忽略已有的 20 基线与重叠的 06 法代")
            ev = next(e for e in r2.items if e.extra.get("factor_code") == "22")
            bev = build_event(ev, dict(ENT))
            self.assertEqual(bev["subcategory"], "22 限制高消费")
            self.assertEqual(bev["level"], "P0")

            with mock.patch.object(aiqicha_adapter, "fetch_risk_intel", return_value=day2_intel):
                r3 = aiqicha_adapter.collect(cfg, [dict(ENT)], pace, conn=conn, today=day2)
            self.assertEqual(len(r3.items), 0, "同日重跑幂等，不重复产风险动态事件")


class TestStockFreezeFieldMapping(unittest.TestCase):
    """24 股权冻结字段映射回归：样本取自 /details/stockFreezeAjax 实测响应（2026-12-30，pid=48917359411380）。"""

    REAL_ITEM = {
        "beExecutedPerson": "邓茗文",
        "detailUrl": "/Stockfreeze?pid=48917359411380&stockFreezeKey=a4435ff647044438cf0fefc9e11df927",
        "equalityAmount": "205.5749万元人民币",
        "notificationNumber": "(2020)川0106执恢747号之五",
        "status": "冻结",
        "stockFreezeKey": "a4435ff647044438cf0fefc9e11df927",
        "type": "股权冻结",
        "typeAndStatus": "股权冻结|冻结",
    }

    def test_summary_uses_real_fields(self):
        s = aiqicha_adapter._item_summary("24", self.REAL_ITEM)
        for part in ("邓茗文", "205.5749万元人民币", "冻结", "(2020)川0106执恢747号之五"):
            self.assertIn(part, s)

    def test_stale_keys_absent_from_real_response(self):
        """旧实现依赖的三个键接口均不返回，这是 24 摘要全空的根因，必须留在回归里。"""
        for stale in ("executor", "equityAmount", "freezeStartDate"):
            self.assertNotIn(stale, self.REAL_ITEM)
        self.assertTrue(aiqicha_adapter._item_summary("24", self.REAL_ITEM))

    def test_item_key_prefers_stock_freeze_key(self):
        self.assertEqual(aiqicha_adapter._item_key("24", self.REAL_ITEM), "a4435ff647044438cf0fefc9e11df927")

    def test_item_key_stable_when_status_changes(self):
        """状态冻结→解冻只改 status，主键不得漂移（否则会被误判为新增记录）。"""
        unfrozen = dict(self.REAL_ITEM, status="解冻", typeAndStatus="股权冻结|解冻")
        self.assertEqual(aiqicha_adapter._item_key("24", self.REAL_ITEM), aiqicha_adapter._item_key("24", unfrozen))

    def test_dash_placeholder_dropped(self):
        s = aiqicha_adapter._item_summary("24", {"beExecutedPerson": "-", "equalityAmount": "--",
                                                  "status": "冻结", "notificationNumber": ""})
        self.assertEqual(s, "冻结")


class TestCookieSourceFallback(unittest.TestCase):
    """CDP 不可用时必须 stop 掉 playwright，否则本地 profile 兜底会一起失效。"""

    def test_cdp_connect_failure_stops_playwright(self):
        fake_pw = mock.MagicMock()
        fake_pw.start.return_value = fake_pw
        fake_pw.chromium.connect_over_cdp.side_effect = RuntimeError("ECONNREFUSED")
        with mock.patch("playwright.sync_api.sync_playwright", return_value=fake_pw):
            with self.assertRaises(RuntimeError):
                aiqicha_adapter.export_cookies_cdp("http://127.0.0.1:9222")
        fake_pw.stop.assert_called_once()
