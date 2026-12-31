# -*- coding: utf-8 -*-
"""主 Agent 生产流程 / 登记子 Agent / 产出子 Agent 测试。"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src.common import db as dbm
from src.main_agent import orchestrator
from src.subagents.collector.base import RawItem
from src.subagents.normalizer.events import build_event
from src.subagents.notifier import feishu
from src.subagents.output import agent as output_agent
from src.subagents.registrar import agent as registrar_agent
from src.subagents.registrar import analyst, source_views

ENT = {
    "name": "朗基地产集团有限公司", "credit_code": "915101006743279232",
    "category": "朗基系", "relation": "自有托管", "open_status": "开业",
    "is_core": True, "status": "active", "aliases": [],
}


def _event(source="qcc_mcp", source_id="a1", title="新增股权冻结 100 万元", extra=None):
    item = RawItem(source=source, source_id=source_id, title=title, occur_date="2026-12-29",
                   extra=extra or {"factor_code": "24", "sub_type": "股权冻结"})
    return build_event(item, ENT)


class TestRegistrar(unittest.TestCase):
    def setUp(self):
        self.conn = dbm.connect(":memory:")
        dbm.upsert_entity(self.conn, ENT)

    def tearDown(self):
        self.conn.close()

    def test_enrich_and_dry_run_register_persists_analysis(self):
        ev = _event()
        res = registrar_agent.register_events(self.conn, {}, [ev], day="2026-12-29",
                                                write_t2=False, write_t3=False, write_t1=False, log_t6=False)
        self.assertEqual(res["processed"], 1)
        self.assertEqual(res["new_events"], 1)
        row = self.conn.execute("SELECT * FROM events WHERE norm_key=?", (ev["norm_key"],)).fetchone()
        detail = json.loads(row["detail_json"])
        self.assertIn("analysis", detail)
        self.assertIn("股权", detail["analysis"]["summary"])
        self.assertEqual(detail["analysis"]["engine"], "rule")

    def test_rule_analyst_for_known_and_unknown_factor(self):
        a = analyst.analyze_event({"subcategory": "24 股权冻结", "title": "新增股权冻结"})
        self.assertEqual(a["factor_code"], "24")
        self.assertIn("股权", a["impact"])
        u = analyst.analyze_event({"subcategory": "自定义事件", "title": "未知事项"})
        self.assertIn("核实", u["action"])

    def test_build_daily_t3_rows_aggregate_and_no_new(self):
        evs = [_event(source_id="a1"), _event(source_id="a2", title="另一笔冻结")]
        rows = feishu.build_merged_t3_rows(evs, {ENT["name"]: ENT}, "2026-12-29")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["企业名称"], ENT["name"])
        self.assertEqual(rows[0]["今日状态"], ["有新增"])
        self.assertEqual(rows[0]["因子编号"], "24")
        self.assertIn("24 股权冻结", rows[0]["事件二级"])
        self.assertEqual(rows[0]["新增日期"], "2026-12-29 00:00")
        empty = feishu.build_merged_t3_rows([], {}, "2026-12-29")
        self.assertEqual(len(empty), 1)
        self.assertEqual(empty[0]["企业名称"], "今日无任何公司新增")
        self.assertEqual(empty[0]["今日状态"], ["今日无新增"])

    def test_register_calls_feishu_steps(self):
        ev = _event()
        cfg = {"feishu": {"tables": {"t3": "tbl3"}}}
        with mock.patch.object(feishu, "sync_events", return_value={"created": 1}) as m_t2, \
             mock.patch.object(feishu, "replace_daily_t3", return_value={"created": 1}) as m_t3, \
             mock.patch.object(feishu, "log_collect", return_value={"created": 1}) as m_t6, \
             mock.patch("src.subagents.notifier.t1.sync_t1", return_value={"updated": 1}) as m_t1:
            res = registrar_agent.register_events(
                self.conn, cfg, [ev], run_id="run-1", day="2026-12-29",
                entities=[ENT], sources_ok=["aiqicha"], stats={"aiqicha": {"status": "ok"}},
                started="2026-12-29 00:35:00", ended="2026-12-29 00:36:00",
            )
        self.assertTrue(res["ok"], res)
        self.assertTrue(m_t2.called and m_t3.called and m_t1.called and m_t6.called)


class TestSummaryCompletenessRule(unittest.TestCase):
    def test_detail_summary_requires_subject_and_content(self):
        from src.subagents.registrar import analyst
        bad = analyst.summary_completeness("18", "开庭公告：2027-01-29 (2026)渝0104民初1134号 重庆市大渡口区人民法院｜甲公司", {})
        self.assertFalse(bad["ok"])
        self.assertTrue(any("主体" in x for x in bad["issues"]))
        pending = analyst.summary_completeness("12", "严重违法失信 新增 1 条（明细待补，已进入触发式补采）", {})
        self.assertFalse(pending["ok"])
        good = analyst.summary_completeness("18", "开庭公告；原告：乙公司；被告：甲公司；案由：建设工程施工合同纠纷；案号：(2026)渝0104民初1号；法院：某法院", {})
        self.assertTrue(good["ok"], good)
        # 非明细因子不强制
        self.assertTrue(analyst.summary_completeness("10", "经营状态变更", {})["ok"])

    def test_enriched_event_and_t2_note_marked_when_summary_incomplete(self):
        from src.subagents.registrar import agent as registrar_agent
        from src.subagents.notifier import feishu
        ev = {
            "norm_key": "甲公司|aiqicha|x", "entity_name": "甲公司", "credit_code": "91510100TEST",
            "category": "司法执行", "subcategory": "18 开庭公告",
            "title": "开庭公告：2027-01-29 (2026)渝0104民初1号 某法院｜甲公司",
            "occur_date": "2027-01-29", "source": "aiqicha", "source_url": "https://aiqicha.baidu.com/x",
            "level": "P2", "detail": {"factor_code": "18", "extra": {}},
        }
        out = registrar_agent.enrich_event(ev, {"name": "甲公司"}, {})
        self.assertFalse(out["detail"]["summary_quality"]["ok"])
        t2 = feishu.event_to_t2(out, {"name": "甲公司"})
        self.assertIn("摘要待补", t2.get("备注") or "")


class TestOutputAgent(unittest.TestCase):
    def test_card_payload_no_new_and_news(self):
        green = output_agent.build_daily_card([
            {"日期": "2026-12-29 00:00", "企业名称": "今日无任何公司新增", "今日状态": ["今日无新增"]},
        ], "2026-12-29")
        self.assertTrue(green["no_new"])
        self.assertIn("今日无任何公司新增", green["markdown"])
        self.assertEqual(green["card"]["header"]["template"], "green")
        red = output_agent.build_daily_card([
            {"日期": "2026-12-29 00:00", "企业名称": "甲公司", "今日状态": ["有新增"],
             "严重度": ["P0"], "事件摘要": "新增股权冻结", "新增日期": "2026-12-29 00:00"},
        ], "2026-12-29")
        self.assertFalse(red["no_new"])
        self.assertEqual(red["companies"], 1)
        self.assertEqual(red["card"]["header"]["template"], "red")
        self.assertIn("甲公司", red["markdown"])

    def test_card_layered_rows_merge_factor_increment_and_detail(self):
        rows = [
            {"日期": "2026-12-30 00:00", "企业名称": "甲公司", "今日状态": ["有新增"],
             "记录类型": "因子增量", "因子编号": "11", "事件二级": "11 经营异常", "今日新增数": 1,
             "事件摘要": "11 经营异常 新增 1 条（0 → 1）（明细待补，已进入触发式补采）"},
            {"日期": "2026-12-30 00:00", "企业名称": "甲公司", "今日状态": ["有新增"],
             "记录类型": "事件明细", "因子编号": "11", "事件二级": "11 经营异常",
             "事件摘要": "11 经营异常：通过登记的住所无法联系｜决定机关 市场监管局",
             "原文链接": "https://aiqicha.baidu.com/x"},
        ]
        res = output_agent.build_daily_card(rows, "2026-12-30")
        self.assertEqual(res["companies"], 1)
        self.assertIn("11 经营异常（+1）", res["markdown"])
        self.assertIn("通过登记的住所无法联系", res["markdown"])
        self.assertNotIn("明细待补", res["markdown"])
        self.assertEqual(res["markdown"].count("11 经营异常"), 1)

    def test_send_daily_card_dry_run(self):
        cfg = {"feishu": {"tables": {"t3": "tbl3"}}}
        rows = [{"日期": "2026-12-29 00:00", "企业名称": "今日无任何公司新增", "今日状态": ["今日无新增"]}]
        with mock.patch.object(output_agent, "fetch_t3_today", return_value=rows):
            res = output_agent.send_daily_card(cfg, day="2026-12-29", dry_run=True)
        self.assertTrue(res["dry_run"])
        self.assertTrue(res["no_new"])


class TestDailyFlow(unittest.TestCase):
    def test_run_daily_flow_orders_collect_register_output(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "entities.json").write_text(json.dumps([ENT], ensure_ascii=False), encoding="utf-8")
            cfg = {
                "db_path": str(tmp / "risk.db"), "evidence_dir": str(tmp / "ev"),
                "raw_dir": str(tmp / "raw"), "watchlist_path": str(tmp / "entities.json"),
                "sources": {"cdp_url": "http://127.0.0.1:9222"},
            }
            p = tmp / "runtime.json"
            p.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
            fake_run = {
                "run_id": "run-1", "mode": "production", "started_at": "2026-12-29 00:35:00",
                "ended_at": "2026-12-29 00:36:00", "entities": 1, "total_new": 1,
                "stats": {"aiqicha": {"status": "ok", "items": 1, "matched": 1, "new_events": 1}},
                "events": [_event()],
            }
            with mock.patch.object(orchestrator, "run", return_value=fake_run), \
                 mock.patch("src.subagents.registrar.agent.register_events",
                            return_value={"ok": True, "processed": 1, "new_events": 1}) as m_reg, \
                 mock.patch("src.subagents.output.agent.send_daily_card",
                            return_value={"ok": True, "message_id": "om_1", "companies": 0, "no_new": True}) as m_card:
                res = orchestrator.run_daily_flow(cfg_path=str(p))
            self.assertTrue(m_reg.called)
            self.assertTrue(m_card.called)
            self.assertEqual(res["card"]["message_id"], "om_1")
            self.assertEqual(res["register"]["processed"], 1)
            # 登记子 Agent 收到采集事件与 ok_sources
            args, kwargs = m_reg.call_args
            self.assertEqual(kwargs["sources_ok"], ["aiqicha"])
            self.assertEqual(len(kwargs.get("events", args[2] if len(args) > 2 else [])), 1)


class TestLayeredRegistration(unittest.TestCase):
    def test_layered_views_to_t3_rows(self):
        from src.subagents.collector import factor_store as store
        conn = dbm.connect(":memory:")
        try:
            store.ensure_schema(conn)
            # factor_change_queue + factor_detail 样例：11 有明细、32 仅计数、12 仅明细
            conn.execute(
                "INSERT INTO factor_change_queue(queue_id, detected_date, entity_name, credit_code,"
                " factor_code, factor_name, change_type, prev_value, curr_value, delta, status)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("q11", "2026-12-30", "甲公司", "91510100TEST", "11", "经营异常", "value", "0", "1", 1, "fetched"),
            )
            conn.execute(
                "INSERT INTO factor_detail(detail_id, queue_id, detected_date, entity_name, credit_code,"
                " factor_code, source, source_item_id, publish_date, summary, source_url, plaintiff, defendant,"
                " amount, confidence, is_latest, raw_json, created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("d11", "q11", "2026-12-30", "甲公司", "91510100TEST", "11", "aiqicha_detail", "i11",
                 "2026-12-29", "通过登记的住所无法联系", "https://aiqicha.baidu.com/x", "", "",
                 0, 80, "是", '{"extra":{"announcement_type":"经营异常"}}', "2026-12-30"),
            )
            conn.execute(
                "INSERT INTO factor_change_queue(queue_id, detected_date, entity_name, credit_code,"
                " factor_code, factor_name, change_type, prev_value, curr_value, delta, status)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("q32", "2026-12-30", "甲公司", "91510100TEST", "32", "对外投资", "value", "19", "20", 1, "no_detail"),
            )
            conn.execute(
                "INSERT INTO factor_change_queue(queue_id, detected_date, entity_name, credit_code,"
                " factor_code, factor_name, change_type, prev_value, curr_value, delta, status)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("q12", "2026-12-30", "乙公司", "91510100TEST2", "12", "严重违法失信", "value", "0", "1", 1, "fetched"),
            )
            conn.execute(
                "INSERT INTO factor_change_queue(queue_id, detected_date, entity_name, credit_code,"
                " factor_code, factor_name, change_type, prev_value, curr_value, delta, status)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("q13", "2026-12-30", "丙公司", "91510100TEST3", "13", "行政处罚", "value", "0", "2", 2, "manual"),
            )
            conn.execute(
                "INSERT INTO factor_detail(detail_id, queue_id, detected_date, entity_name, credit_code,"
                " factor_code, source, source_item_id, publish_date, summary, source_url, confidence, is_latest, raw_json, created_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("d12", "q12", "2026-12-30", "乙公司", "91510100TEST2", "12", "tyc_detail", "i12",
                 "2026-12-30", "列入严重违法失信名单", "https://tianyancha.com/x", 75, "是", "{}", "2026-12-30"),
            )
            conn.commit()
            rows, events = source_views.build_layered_t3_rows(
                source_views.fetch_factor_rows(conn, "2026-12-30"),
                source_views.fetch_observations(conn, "2026-12-30"),
                {}, "2026-12-30",
            )
            types = [(r.get("记录类型"), r.get("企业名称"), r.get("因子编号"), r.get("数据状态")) for r in rows]
            self.assertIn(("因子增量", "甲公司", "11", "有明细"), types)
            self.assertIn(("事件明细", "甲公司", "11", "有明细"), types)
            self.assertIn(("因子增量", "甲公司", "32", "计数变动/明细待补"), types)
            # 12 已接入爱企查第一层计数：按普通 records 因子登记，不再强行清空今日新增数
            self.assertIn(("因子增量", "乙公司", "12", "有明细"), types)
            self.assertIn(("事件明细", "乙公司", "12", "有明细"), types)
            r12 = next(r for r in rows if r.get("记录类型") == "因子增量" and r.get("企业名称") == "乙公司")
            self.assertEqual(r12.get("今日新增数"), 1)
            # 13 行政处罚仅平台计数：标「仅计数」，不写成明细待补/待核查
            self.assertIn(("因子增量", "丙公司", "13", "仅计数"), types)
            r13 = next(r for r in rows if r.get("企业名称") == "丙公司")
            self.assertEqual(r13.get("今日新增数"), 2)
            self.assertIn("仅平台计数", r13.get("事件摘要", ""))
            self.assertNotIn("触发式补采", r13.get("事件摘要", ""))
            self.assertEqual(len(events), 2)
        finally:
            conn.close()

    def test_register_layered_mocked(self):
        conn = dbm.connect(":memory:")
        try:
            with mock.patch.object(source_views, "fetch_factor_rows", return_value=[]), \
                 mock.patch.object(source_views, "fetch_observations", return_value=[]), \
                 mock.patch("src.subagents.notifier.feishu.replace_daily_t3_rows", return_value={"created": 1}) as m_t3:
                res = source_views.register_layered(conn, {}, "2026-12-30", write_t2=False)
            self.assertTrue(res["ok"])
            self.assertTrue(m_t3.called)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
