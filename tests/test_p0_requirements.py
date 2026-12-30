# -*- coding: utf-8 -*-
"""P0 会议要求回归：因子权重、置信度、诉讼/执行字段、周报总分结构。"""
from __future__ import annotations

import unittest

from src.common import db as dbm
from src.common import weights
from src.subagents.collector.base import RawItem
from src.subagents.normalizer.events import build_event
from src.subagents.notifier import feishu, t1 as t1_mod
from src.subagents.normalizer.factors import FACTORS
from src.subagents.registrar import agent as registrar_agent
from src.subagents.registrar import confidence

ENT = {"name": "朗基地产集团有限公司", "credit_code": "915101006743279232",
       "category": "朗基系", "relation": "自有托管", "open_status": "开业",
       "is_core": True, "status": "active", "aliases": []}


class TestWeights(unittest.TestCase):
    def test_default_weights_cover_35_and_score(self):
        w = weights.load_weights({})
        self.assertEqual(len(w), 35)
        self.assertGreater(w["27"], w["02"])
        vals = {f.name: 0 for f in FACTORS.values()}
        vals[FACTORS["27"].name] = 2
        vals[FACTORS["02"].name] = 2
        score = weights.weighted_score(vals, w)
        self.assertAlmostEqual(score, 2 * w["27"] + 2 * w["02"], places=2)

    def test_zero_weight_removed(self):
        w = weights.load_weights({"factor_weights": {"27": 0}})
        self.assertNotIn("27", weights.enabled_codes(w))
        self.assertEqual(weights.weighted_score({"27": 100}, w), 0)

    def test_t1_plan_writes_weighted_score(self):
        conn = dbm.connect(":memory:")
        try:
            dbm.upsert_entity(conn, ENT)
            fields = {"企业名称": ENT["name"], "统一社会信用代码": ENT["credit_code"],
                      "异常因子数": 1, "异常总条数": 2, "当前最高风险": "无", "最近重大事件": "",
                      FACTORS["27"].name: 2}
            recs = [{"record_id": "r1", "fields": fields}]
            updates, _, _, _ = t1_mod.plan_t1_updates(conn, recs, mode="local_count", sources=None)
            self.assertIn(weights.SCORE_FIELD, updates["r1"])
        finally:
            conn.close()


class TestConfidenceAndFields(unittest.TestCase):
    def _ev(self, source="rmfygg", extra=None, source_id="x1"):
        return build_event(RawItem(
            source=source, source_id=source_id, title="开庭公告｜朗基地产集团有限公司｜（2026）川01民初1号",
            occur_date="2026-12-29", case_no="（2026）川01民初1号", court="某法院",
            extra=extra or {"announcement_type": "开庭传票", "group": "litigation"},
        ), ENT)

    def test_confidence_official_higher_than_intel(self):
        ev = self._ev()
        self.assertGreaterEqual(confidence.score_event(ev), 90)
        intel = build_event(RawItem(
            source="qcc_mcp", source_id="i1", title="被执行人新增动态｜朗基地产集团有限公司",
            extra={"announcement_type": "被执行人", "change_type": "risk_intel", "factor_code": "20"},
        ), ENT)
        self.assertLess(confidence.score_event(intel), confidence.score_event(ev))

    def test_registrar_sets_confidence_and_analysis(self):
        conn = dbm.connect(":memory:")
        try:
            dbm.upsert_entity(conn, ENT)
            ev = registrar_agent.enrich_event(self._ev(), ENT, {})
            self.assertIn("analysis", ev["detail"])
            self.assertGreater(ev["confidence"], 0)
            self.assertIn(ev["detail"]["confidence_level"], ("高", "中", "低"))
        finally:
            conn.close()

    def test_t2_and_t3_carry_party_and_confidence(self):
        ev = self._ev(extra={"announcement_type": "执行文书", "group": "litigation",
                             "plaintiff": "某银行", "defendant": ENT["name"],
                             "execution_target": "100 万元"})
        ev = registrar_agent.enrich_event(ev, ENT, {})
        t2 = feishu.event_to_t2(ev, ENT)
        self.assertEqual(t2["原告/申请人"], "某银行")
        self.assertEqual(t2["被告/被申请人"], ENT["name"])
        self.assertEqual(t2["执行标的"], "100 万元")
        self.assertIn("置信度", t2)
        t3 = feishu.event_to_t3(ev, ENT)
        self.assertEqual(t3["原告/申请人"], "某银行")
        self.assertIn("置信度", t3)

    def test_multi_event_t3_keeps_p0_fields(self):
        ev1 = registrar_agent.enrich_event(self._ev(extra={"announcement_type": "执行文书", "group": "litigation",
                                                           "plaintiff": "某银行", "defendant": ENT["name"],
                                                           "execution_target": "100 万元"}), ENT, {})
        ev2 = registrar_agent.enrich_event(build_event(RawItem(
            source="rmfygg", source_id="x2", title="裁判文书｜朗基地产集团有限公司｜（2026）川01民初2号",
            occur_date="2026-12-29", case_no="（2026）川01民初2号", court="另一法院",
            extra={"announcement_type": "裁判文书", "group": "litigation", "plaintiff": "某公司"},
        ), ENT), ENT, {})
        rows = feishu.build_merged_t3_rows([ev1, ev2], {ENT["name"]: ENT}, "2026-12-29")
        self.assertEqual(len(rows), 2)
        by_code = {r["因子编号"]: r for r in rows}
        self.assertIn("20", by_code)
        self.assertEqual(by_code["20"]["原告/申请人"], "某银行")
        self.assertEqual(by_code["20"]["执行标的"], "100 万元")
        self.assertIn("置信度", by_code["20"])
        self.assertIn("19", by_code)

    def test_analysis_carries_amount_latest_and_persons(self):
        ev = self._ev(extra={"announcement_type": "执行文书", "group": "litigation",
                             "plaintiff": "某银行", "defendant": ENT["name"],
                             "execution_target": "100 万元", "amount": 1000000,
                             "related_persons": "张三（法定代表人）"})
        enriched = registrar_agent.enrich_event(ev, ENT, {})
        ana = enriched["detail"]["analysis"]
        self.assertEqual(ana["is_latest"], "是")
        self.assertEqual(ana["related_persons"], "张三（法定代表人）")
        self.assertEqual(ana["amount"], 1000000)
        t3 = feishu.event_to_t3(enriched, ENT)
        self.assertEqual(t3["是否最新公开"], "是")
        self.assertEqual(t3["涉及人员"], "张三（法定代表人）")
        self.assertEqual(t3["涉及金额"], 1000000)

    def test_tyc_invest_parser(self):
        from src.subagents.collector import tyc_invest_adapter as inv
        tables = [{
            "head": ["序号", "被投资企业名称", "状态", "成立日期", "持股比例", "认缴出资额"],
            "rows": [{"cells": ["1", "远吉朗融 宁波远吉朗融投资管理合伙企业（有限合伙）", "存续",
                                "2015-11-19", "49.99%", "50000万元人民币"]}],
        }]
        items = inv._parse_invest_tables(tables, "朗基地产集团有限公司", "https://www.tianyancha.com/sinvest/1-2")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].extra["factor_code"], "32")
        self.assertIn("宁波远吉朗融", items[0].raw_text)
        self.assertAlmostEqual(items[0].amount, 500000000.0)

    def test_daily_t3_filters_backfill_and_keeps_event_date(self):
        old = self._ev(source="rmfygg", extra={"announcement_type": "裁判文书", "group": "litigation"})
        old["occur_date"] = "2025-04-10"
        new = self._ev(source_id="new1", extra={"announcement_type": "开庭传票", "group": "litigation"})
        new["occur_date"] = "2026-12-29"
        fresh = registrar_agent._fresh_for_daily([old, new], "2026-12-30", 7)
        self.assertEqual([e["detail"]["source_id"] for e in fresh], ["new1"])
        row = feishu.event_to_t3(new, ENT)
        self.assertIn("事件日期", row)

    def test_count_diff_t3_row_carries_source_link(self):
        rec = feishu._extra_item_to_t3_rec({
            "企业名称": ENT["name"], "事件二级": "20 被执行人", "事件摘要": "新增 1 条",
            "原文链接": "https://tianyancha.com/company/1",
        }, "2026-12-30")
        self.assertEqual(rec["原文链接"], "https://tianyancha.com/company/1")
        self.assertIn("事件日期", rec)

    def test_daily_t3_rows_carry_fields(self):
        ev = registrar_agent.enrich_event(self._ev(extra={"announcement_type": "执行文书", "group": "litigation",
                                                          "plaintiff": "某银行", "defendant": ENT["name"],
                                                          "execution_target": "100 万元"}), ENT, {})
        rows = feishu.build_daily_t3_rows([ev], {ENT["name"]: ENT}, "2026-12-29")
        self.assertEqual(rows[0]["原告/申请人"], "某银行")
        self.assertEqual(rows[0]["执行标的"], "100 万元")
        self.assertIn("置信度", rows[0])


class TestEmptySource(unittest.TestCase):
    def test_empty_source_not_failed_and_no_diff(self):
        from src.subagents.collector import factor_store as store, snapshot_layer
        conn = dbm.connect(":memory:")
        try:
            store.ensure_schema(conn)
            store.ensure_upstream_tables(conn)
            conn.execute(
                "INSERT INTO aqc_biz_snapshot(entity_name, credit_code, pid, ent_name, reg_addr, scope,"
                " reg_capital, paidin_capital, legal_person, directors, shareholders, suspect_holder, updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("甲公司", "91510100000000000X", "p1", "甲公司", "地址", "经营范围", "1000万",
                 "", "张三", "[]", '["股东甲"]', "", "2026-12-30"),
            )
            conn.commit()
            cfg = {"watchlist_path": "", "routing": {}, "sources": {}, "pace": {}, "raw_dir": ""}
            import tempfile, json
            from pathlib import Path
            with tempfile.TemporaryDirectory() as td:
                wl = Path(td) / "e.json"
                wl.write_text(json.dumps([{"name": "甲公司", "credit_code": "91510100000000000X", "status": "active"}], ensure_ascii=False), encoding="utf-8")
                cfg["watchlist_path"] = str(wl)
                st = snapshot_layer.collect_day(cfg, conn, day="2026-12-30")
            self.assertGreaterEqual(st["empty_source"], 2)
            for code in ("05", "07"):
                row = conn.execute("SELECT value_num, value_text, status FROM factor_snapshot WHERE factor_code=? AND entity_name='甲公司'", (code,)).fetchone()
                self.assertEqual(row["status"], "empty_source")
                self.assertIsNone(row["value_num"])
                self.assertEqual(row["value_text"], "")
            # 空值不产 queue
            store.detect_changes(conn, "2026-12-30")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM factor_change_queue WHERE factor_code IN ('05','07')").fetchone()[0], 0)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
