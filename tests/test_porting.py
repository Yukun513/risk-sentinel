# -*- coding: utf-8 -*-
"""移植链路的回归测试：日期归一化、案号提取、字段白名单、T3 降级。"""
from __future__ import annotations

import unittest
from datetime import date

from src.subagents.collector.base import RawItem
from src.subagents.collector.pccz_adapter import normalize_date
from src.subagents.collector.rmfygg_adapter import _real_case_no
from src.subagents.normalizer.events import build_event, classify_litigation
from src.subagents.notifier import feishu as F

ENT = {
    "name": "朗基地产集团有限公司",
    "credit_code": "915101006743279232",
    "category": "朗基系",
    "relation": "自有托管",
    "is_core": True,
    "status": "active",
    "aliases": [],
}


class TestDateNormalize(unittest.TestCase):
    def setUp(self):
        self.t = date(2026, 12, 28)

    def test_relative_minutes_is_today(self):
        self.assertEqual(normalize_date("33分钟前", self.t), "2026-12-28")

    def test_relative_days(self):
        self.assertEqual(normalize_date("3天前", self.t), "2026-12-25")

    def test_absolute(self):
        self.assertEqual(normalize_date("2026-12-20", self.t), "2026-12-20")

    def test_unparsable_is_empty(self):
        self.assertEqual(normalize_date("abc", self.t), "")


class TestCaseNo(unittest.TestCase):
    def test_rmfygg_extracts_real_case(self):
        self.assertEqual(_real_case_no("本院受理（2026）川0105民初9440号一案"), "（2026）川0105民初9440号")

    def test_rmfygg_rejects_bare_date(self):
        self.assertEqual(_real_case_no("本院于2026年1月5日立案"), "")

    def test_rmfygg_rejects_pure_number(self):
        # 纯数字是公告 id，绝不能冒充案号
        self.assertEqual(_real_case_no("26121581747003965"), "")


class TestClassifyLitigation(unittest.TestCase):
    def test_hearing(self):
        self.assertEqual(classify_litigation("x", "起诉状副本及开庭传票")[0], "开庭公告")

    def test_judgment(self):
        self.assertEqual(classify_litigation("x", "裁判文书")[0], "裁判文书")

    def test_execution_is_p0(self):
        sub, level = classify_litigation("x", "执行文书")
        self.assertEqual((sub, level), ("被执行人", "P0"))


class TestFieldWhitelist(unittest.TestCase):
    def _ev(self, **kw):
        item = RawItem(
            source="rmfygg",
            source_id="26121581747003965",
            title="起诉状副本及开庭传票｜朗基地产集团有限公司｜（2026）津0319民初34663号",
            occur_date="2026-12-16",
            url="https://rmfygg.court.gov.cn/x",
            case_no="（2026）津0319民初34663号",
            court="天津自由贸易试验区人民法院",
            extra={"announcement_type": "起诉状副本及开庭传票", "group": "litigation", **kw},
        )
        return build_event(item, ENT)

    def test_t2_no_extra_columns(self):
        rec = F.event_to_t2(self._ev(), ENT)
        self.assertEqual(set(rec) - F.T2_FIELDS, set())
        self.assertEqual(rec["统一社会信用代码"], "915101006743279232")
        self.assertTrue(rec["备注"].startswith("哨兵自动写入"))

    def test_t3_no_extra_columns(self):
        rec = F.event_to_t3(self._ev(), ENT)
        self.assertEqual(set(rec) - F.T3_FIELDS, set())

    def test_t3_downgrades_credit_category(self):
        ev = self._ev()
        ev["subcategory"] = "非标准信用类测试事件"  # 不映射到具体因子，专测信用一级保留/降级
        ev["category"] = "信用"
        rec = F.event_to_t3(ev, ENT)
        # T3 现网无「信用」选项，必须降级为「其他」
        self.assertEqual(rec["事件一级"], "其他")
        self.assertIn(rec["事件一级"], F.T3_CATEGORIES)

    def test_t2_keeps_credit_category(self):
        ev = self._ev()
        ev["subcategory"] = "非标准信用类测试事件"  # 不映射到具体因子，专测信用一级保留/降级
        ev["category"] = "信用"
        self.assertEqual(F.event_to_t2(ev, ENT)["事件一级"], "信用")

    def test_empty_values_dropped(self):
        ev = self._ev()
        ev["case_no"] = ""
        ev["court"] = ""
        rec = F.event_to_t2(ev, ENT)
        self.assertNotIn("案号/文号", rec)
        self.assertNotIn("法院/机关", rec)


class TestT6(unittest.TestCase):
    def test_failed_source_marked(self):
        rec = F.stat_to_t6("rmfygg", {"status": "failed", "items": 0, "error": "boom"},
                           "2026-12-28 18:30:00", 31)
        self.assertEqual(rec["查询结果"], "未查成")
        self.assertEqual(set(rec) - F.T6_FIELDS, set())

    def test_ok_with_items(self):
        rec = F.stat_to_t6("rmfygg", {"status": "ok", "items": 21, "matched": 21, "new_events": 21},
                           "2026-12-28 18:30:00", 31)
        self.assertEqual(rec["查询结果"], "有")
        self.assertEqual(rec["结论来源"], "官方")

    def test_zero_items_is_not_no_risk_claim(self):
        # 零结果记「无」，但摘要必须写明是 0 条采集，不得推断「无风险」
        rec = F.stat_to_t6("pccz", {"status": "ok", "items": 0, "matched": 0, "new_events": 0},
                           "2026-12-28 18:30:00", 31)
        self.assertEqual(rec["查询结果"], "无")
        self.assertIn("采集 0 条", rec["值/摘要"])


if __name__ == "__main__":
    unittest.main()
