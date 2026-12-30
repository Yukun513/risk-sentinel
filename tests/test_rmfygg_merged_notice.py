# -*- coding: utf-8 -*-
"""rmfygg 合并公告类型「执行文书、拍卖」按正文细分测试。

背景（2026-12-30 实测）：
人民法院公告网对部分执行案件使用合并类型名「执行文书、拍卖」，
同一类型名下混着两种性质完全不同的公告：
  1) 真拍卖处置（含查封、评估价、起拍价、拍卖裁定）→ 25 司法拍卖；
  2) 案外人执行异议裁定、中止执行 → 20 被执行人。
未收录该类型时 25 会稳定零产出；若收录但只看类型名一律归 25，
会把「中止执行」错报成「资产被拍卖」，属实质性误判。
"""
from __future__ import annotations

import unittest

from src.subagents.collector import rmfygg_adapter as rmf
from src.subagents.normalizer.events import classify_litigation, _LITIGATION_TO_FACTOR


AUCTION_BODY = (
    "本院依法查封了被执行人某某公司名下位于成都市成华区建业路109号1栋-4层254号车位，"
    "并裁定对上述车位进行拍卖。该公司出具的评估报告载明评估总价为10万元，"
    "本院决定以评估价的百分之七十参考确定一拍起拍价为7万元，"
    "以一拍起拍价的百分之八十参考确定二拍起拍价、变卖价为5.6万元。"
    "逾期未提出异议的，本院通过司法拍卖网络平台对上述房屋进行公开拍卖。"
)

RULING_BODY = (
    "本院受理申请人邹某某与申请执行人某某公司，被执行人某某公司"
    "（2024）川0108执异908号案外人执行异议一案，现已审查终结。"
    "依法向你公告送达（2024）川0108执异908号执行裁定书，裁定如下："
    "中止本院（2023）川0108执13299号案件对位于成都市成华区某房屋的执行。"
)


class TestMergedNoticeType(unittest.TestCase):
    def test_merged_type_is_monitored(self):
        self.assertEqual(rmf.NOTICE_GROUP.get("执行文书、拍卖"), "litigation")

    def test_auction_body_refined_to_auction(self):
        self.assertEqual(rmf._refine_notice_type("执行文书、拍卖", AUCTION_BODY), "拍卖公告")

    def test_ruling_body_refined_to_execution(self):
        self.assertEqual(rmf._refine_notice_type("执行文书、拍卖", RULING_BODY), "执行文书")

    def test_empty_content_defaults_to_execution_not_auction(self):
        # 无正文时宁可保守归执行，也不能无依据地报司法拍卖
        self.assertEqual(rmf._refine_notice_type("执行文书、拍卖", ""), "执行文书")

    def test_other_types_unchanged(self):
        for nt in ("裁判文书", "开庭传票", "拍卖公告", "执行文书", "破产文书"):
            self.assertEqual(rmf._refine_notice_type(nt, AUCTION_BODY), nt)

    def test_refined_auction_maps_to_factor_25(self):
        sub, _lv = classify_litigation("拍卖公告", "拍卖公告")
        self.assertEqual(_LITIGATION_TO_FACTOR.get(sub), "25")

    def test_refined_execution_maps_to_factor_20(self):
        sub, _lv = classify_litigation("执行文书", "执行文书")
        self.assertEqual(_LITIGATION_TO_FACTOR.get(sub), "20")

    def test_merged_name_itself_would_wrongly_map_to_25(self):
        """未细分时合并类型名会被 classify_litigation 命中「拍卖」→ 25。

        这正是必须做正文细分的原因：类型名里同时含「执行」与「拍卖」，
        而分类函数先判「拍卖」，会把纯执行裁定也报成司法拍卖。
        """
        sub, _lv = classify_litigation("执行文书、拍卖", "执行文书、拍卖")
        self.assertEqual(_LITIGATION_TO_FACTOR.get(sub), "25")


if __name__ == "__main__":
    unittest.main()
