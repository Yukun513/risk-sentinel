# -*- coding: utf-8 -*-
"""框架修复回归：未知源直通、信用代码匹配、周报通用因子、爱企查浏览器搜索兜底。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src.common import db as dbm
from src.common.pace import PaceState
from src.subagents.collector import aiqicha_adapter
from src.subagents.collector.base import RawItem
from src.subagents.normalizer.events import build_event, build_events
from src.subagents.weekly_report import data, report

from tests.test_factors_t1_aiqicha import ENT, _basic, _collect_kwargs


class TestNormalizerFixes(unittest.TestCase):
    def test_unknown_source_with_factor_code_passes_through(self):
        item = RawItem(
            source="qcc_mcp", source_id="tax1", title="增值税欠税 12.5 万元",
            occur_date="2026-12-29",
            extra={"factor_code": "14", "sub_type": "欠税公告", "announcement_type": "欠税公告"},
        )
        ev = build_event(item, ENT)
        self.assertIsNotNone(ev)
        self.assertEqual(ev["subcategory"], "14 欠税公告")
        self.assertEqual(ev["category"], "税务")
        self.assertEqual(ev["detail"]["factor_code"], "14")

    def test_events_match_by_credit_code_when_title_has_no_name(self):
        item = RawItem(
            source="qcc_mcp", source_id="tax2", title="增值税欠税 12.5 万元",
            occur_date="2026-12-29", extra={"factor_code": "14", "entity_credit_code": ENT["credit_code"]},
        )
        evs = build_events([item], [dict(ENT)])
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["entity_name"], ENT["name"])

    def test_unknown_source_without_factor_code_still_dropped(self):
        item = RawItem(source="qcc_mcp", source_id="x", title="随机公告", extra={})
        self.assertIsNone(build_event(item, ENT))


class TestWeeklyReportGenericFactors(unittest.TestCase):
    def _report(self, events):
        t1 = [
            {"企业名称": "甲公司", "当前最高风险": ["P0"], "异常因子数": 3, "异常总条数": 10,
             "最近重大事件": "股权冻结1", "主要股东": "股东甲", "当前存续状态": "开业",
             "与我方关系": ["自有托管"]},
            {"企业名称": "乙公司", "当前最高风险": ["P1"], "异常因子数": 1, "异常总条数": 2,
             "主要股东": "股东乙", "当前存续状态": "开业", "与我方关系": ["自有托管"]},
        ]
        t2 = [{"企业名称": "甲公司", "事件日期": "2026-12-23", "事件二级": e[0], "严重度": [e[1]],
               "事件摘要": e[2], "案号/文号": "", "涉及金额": None, "法院/机关": "某法院",
               "原文链接": "https://example.com", "备注": "爱企查"}
              for e in events]
        ev = data.sort_events(data.dedupe(data.filter_window(t2, "2026-12-21", "2026-12-27")))
        return report.build_report(t1, t2, ev, "2026-12-21", "2026-12-27", "2026-12-29 10:45")

    def test_generic_factors_have_phrase_impact_action(self):
        md = self._report([
            ("24 股权冻结", "P0", "新增股权冻结 100 万元"),
            ("27 破产受理重整清算", "P0", "法院受理破产重整申请"),
            ("14 欠税公告", "P1", "新增欠税 12 万元"),
        ])
        self.assertIn("股权冻结 1 起", md)
        self.assertIn("破产受理重整清算 1 起", md)
        self.assertIn("欠税公告 1 起", md)
        self.assertNotIn("**本周变化**：新增。", md)
        self.assertIn("股权被冻结锁定转让", md)
        self.assertIn("欠税反映现金流紧张", md)
        self.assertNotIn("**建议动作**", md)

    def test_no_event_report_uses_actual_entity_count(self):
        md = self._report([])
        self.assertIn("本周 2 家监测主体均无新增事件", md)
        self.assertNotIn("本周 31 家", md)


class TestAiqichaBrowserFallback(unittest.TestCase):
    def test_falls_back_to_browser_search_when_ssr_empty(self):
        cfg, kw = _collect_kwargs()
        cfg = {**cfg, "sources": {"aiqicha_profile": "unused", "cdp_url": "http://127.0.0.1:9222"}}
        conn = dbm.connect(":memory:")
        info = {"pid": "p1", "self_risk": 1, "union_risk": 2, "open_status": "开业",
                "reg_no": ENT["credit_code"], "logged_in": 1}
        fake_searcher = mock.Mock()
        fake_searcher.search.return_value = info
        pace = PaceState(interval_sec=0, daily_limit=100)
        with mock.patch.object(aiqicha_adapter, "make_session", return_value=object()), \
             mock.patch.object(aiqicha_adapter, "search_company", return_value={"pid": "", "self_risk": None}), \
             mock.patch.object(aiqicha_adapter, "BrowserSearcher", return_value=fake_searcher), \
             mock.patch.object(aiqicha_adapter, "fetch_basic_all", side_effect=lambda s, p: kw["basic"]), \
             mock.patch.object(aiqicha_adapter, "fetch_suspect_holder", return_value="李*"), \
             mock.patch.object(aiqicha_adapter, "fetch_risk_intel", return_value=[]), \
             mock.patch.object(aiqicha_adapter, "_fetch_compdata", side_effect=kw["compdata"]):
            res = aiqicha_adapter.collect(cfg, [dict(ENT)], pace, conn=conn, today="2026-12-29 09:00:00")
        self.assertEqual(res.status, "ok")
        self.assertTrue(fake_searcher.search.called)
        self.assertTrue(fake_searcher.close.called)
        conn.close()


if __name__ == "__main__":
    unittest.main()
