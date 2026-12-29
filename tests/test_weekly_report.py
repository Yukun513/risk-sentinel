# -*- coding: utf-8 -*-
"""周报子 Agent 测试：周期解析、去重、报告生成、图表生成。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from src.subagents.weekly_report import agent, charts, data, report


class TestPeriod(unittest.TestCase):
    def test_iso_week(self):
        self.assertEqual(agent.period_from_week("2026-W52"), ("2026-12-21", "2026-12-27", "2026-W52"))

    def test_default_rolling_7_days(self):
        from datetime import date
        s, e, key = agent.resolve_period(today=date(2026, 12, 29))
        self.assertEqual((s, e), ("2026-12-23", "2026-12-29"))
        self.assertEqual(key, "2026-12-23_2026-12-29")


class TestDedupe(unittest.TestCase):
    def test_same_event_multiple_sources_merge(self):
        rows = [
            {"企业名称": "A公司", "事件日期": "2026-12-22T00:00:00.000+08:00", "事件二级": "法院公告（裁判文书）",
             "案号/文号": "", "事件摘要": "（2026）川0191民初7937号判决"},
            {"企业名称": "A公司", "事件日期": "2026-12-22T00:00:00.000+08:00", "事件二级": "19 裁判文书",
             "案号/文号": "（2026）川0191民初7937号", "事件摘要": "裁判文书"},
            {"企业名称": "A公司", "事件日期": "2026-12-22T00:00:00.000+08:00", "事件二级": "法院公告（裁判文书）",
             "案号/文号": "（2021）成都市不动产证明第0020554号", "事件摘要": "金融借款"},
        ]
        self.assertEqual(len(data.dedupe(rows)), 1)

    def test_distinct_cases_keep_both(self):
        rows = [
            {"企业名称": "B公司", "事件日期": "2026-12-23", "事件二级": "终本案件",
             "案号/文号": "(2026)渝0104执3732号", "事件摘要": "未履行 1.00"},
            {"企业名称": "B公司", "事件日期": "2026-12-23", "事件二级": "终本案件",
             "案号/文号": "(2026)渝0104执4433号", "事件摘要": "未履行 2.00"},
        ]
        self.assertEqual(len(data.dedupe(rows)), 2)


class TestReport(unittest.TestCase):
    def _rows(self):
        t1 = [
            {"企业名称": "测试公司", "当前最高风险": ["P0"], "异常因子数": 3, "异常总条数": 10,
             "最近重大事件": "被执行人2；开庭公告1", "主要股东": "股东甲(100%)", "当前存续状态": "开业",
             "与我方关系": ["自有托管"], "是否需行动": ["是"]},
            {"企业名称": "无事件公司", "当前最高风险": ["P1"], "异常因子数": 2, "异常总条数": 5,
             "最近重大事件": "开庭公告2", "主要股东": "股东乙(100%)", "当前存续状态": "开业",
             "与我方关系": ["自有托管"], "是否需行动": ["是"]},
        ]
        t2 = [
            {"企业名称": "测试公司", "事件日期": "2026-12-23", "事件二级": "终本案件", "严重度": ["P1"],
             "事件摘要": "未履行 332,414.01｜执行标的 327,600.01｜法院 某法院", "案号/文号": "(2026)粤0605执32796号",
             "涉及金额": 332414.01, "法院/机关": "某法院", "原文链接": "[x](https://example.com/a)", "备注": "天眼查明细页"},
            {"企业名称": "测试公司", "事件日期": "2026-12-24", "事件二级": "开庭公告", "严重度": ["P2"],
             "事件摘要": "金融借款合同纠纷｜某法院", "案号/文号": "（2026）京74民初2069号",
             "涉及金额": None, "法院/机关": "某法院", "原文链接": "[x](https://example.com/b)", "备注": "官方源：人民法院公告网"},
        ]
        return t1, t2

    def test_build_report_sections(self):
        t1, t2 = self._rows()
        ev = data.sort_events(data.dedupe(data.filter_window(t2, "2026-12-21", "2026-12-27")))
        md = report.build_report(t1, t2, ev, "2026-12-21", "2026-12-27", "2026-12-29 10:45",
                                 chart_dashboard="reports/charts/a.png", chart_panorama="reports/charts/b.png")
        for key in ("## 一、本周结论与全景", "### 本周风险一图看懂", "## 二、公司逐一说明",
                    "### 1. 测试公司｜P1｜本周新增 2 起",
                    "## 三、持续跟踪与数据说明", "## 四、本周概览总表与明细", "## 附表 A"):
            self.assertIn(key, md)
        self.assertIn("P1 1 起、P2 1 起、P0 0 起", md)
        self.assertIn("核心高风险新增", md)
        self.assertNotIn("下周行动计划", md)
        self.assertIn("https://example.com/a", md)

    def test_charts_render(self):
        t1, t2 = self._rows()
        ev = data.dedupe(data.filter_window(t2, "2026-12-21", "2026-12-27"))
        with tempfile.TemporaryDirectory() as td:
            p1, p2 = Path(td) / "d.png", Path(td) / "p.png"
            charts.make_dashboard(ev, t1, "2026-12-21", "2026-12-27", p1, "2026-12-29 10:45")
            charts.make_panorama(ev, t1, "2026-12-21", "2026-12-27", p2, "2026-12-29 10:45")
            self.assertGreater(p1.stat().st_size, 10000)
            self.assertGreater(p2.stat().st_size, 10000)


if __name__ == "__main__":
    unittest.main()
