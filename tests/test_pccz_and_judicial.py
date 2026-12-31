# -*- coding: utf-8 -*-
"""pccz 公开案件库重构、爱企查 17/18 免费明细接入、T1 同案跨源去重测试。"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src.common import db as dbm
from src.common.pace import PaceState
from src.subagents.collector import aiqicha_adapter, pccz_adapter
from src.subagents.collector.base import RawItem
from src.subagents.normalizer.events import build_event, build_events
from src.subagents.notifier import t1 as T1

from tests.test_factors_t1_aiqicha import _basic, _run_aqc, ENT as AQC_ENT


def _case_html(case_id: str, case_no: str, ajlx: str, date: str, court: str,
               applicants: str, respondents: str) -> str:
    return (
        f'<ul><li class="clearfix">'
        f'<h4 class="cbt"><a href="gkajxq?id={case_id}&lx=0" title="{case_no}">{case_no}</a></h4>'
        f'<span class="ajlx">{ajlx}</span><span class="date">{date}</span>'
        f'<div class="center"><p>经办法院: {court}</p>'
        f'<p target="_blank" title="被申请人: {respondents}">被申请人</p>'
        f'<p target="_blank" title="申请人: {applicants}">申请人</p>'
        f'</div></li></ul>'
    )


class TestPcczCaseLib(unittest.TestCase):
    ENT_ZS = {"name": "四川荃森实业股份有限公司", "credit_code": "91510703746922730M",
              "aliases": [], "status": "active"}
    ENT_ZD = {"name": "成都中电投资管理有限公司", "credit_code": "9151010809129500XK",
              "aliases": [], "status": "active"}

    def test_parse_case_items_fields_and_parties(self):
        html = _case_html(
            "abc123", "（2026）川0108破22号", "破产案件", "2026-12-22",
            "成都市成华区人民法院", "成都欧浩光电科技有限公司", "成都中电投资管理有限公司",
        )
        got = pccz_adapter.parse_case_items(html)
        self.assertEqual(len(got), 1)
        g = got[0]
        self.assertEqual(g["id"], "abc123")
        self.assertEqual(g["case_no"], "（2026）川0108破22号")
        self.assertEqual(g["ajlx"], "破产案件")
        self.assertEqual(g["date"], "2026-12-22")
        self.assertEqual(g["court"], "成都市成华区人民法院")
        self.assertEqual(g["respondents"], ["成都中电投资管理有限公司"])
        self.assertEqual(g["applicants"], ["成都欧浩光电科技有限公司"])

    def test_short_keyword_and_org_form_matching(self):
        self.assertEqual(pccz_adapter.make_short_keyword("四川荃森实业股份有限公司"), "荃森实业")
        kw = pccz_adapter.make_short_keyword("成都中电投资管理有限公司")
        self.assertGreaterEqual(len(kw), 4)

        # 组织形式变体（有限→股份）通过
        it_org = {"respondents": ["四川荃森实业有限公司"], "applicants": []}
        ok, basis, _ = pccz_adapter.match_party(self.ENT_ZS, it_org)
        self.assertTrue(ok)
        self.assertEqual(basis, "org_form_variant")

        # 核心名不同的前缀碰撞拒绝（成都中电线缆 ≠ 成都中电投资管理）
        it_other = {"respondents": ["成都中电线缆有限责任公司"], "applicants": []}
        ok2, _, _ = pccz_adapter.match_party(self.ENT_ZD, it_other)
        self.assertFalse(ok2)

        # 仅作为申请人（债权人）出现绝不匹配
        it_applicant = {"respondents": ["别家债务人有限公司"], "applicants": ["成都中电投资管理有限公司"]}
        ok3, _, _ = pccz_adapter.match_party(self.ENT_ZD, it_applicant)
        self.assertFalse(ok3)

    def test_classify_case_type(self):
        self.assertEqual(pccz_adapter.classify_case_type({"ajlx": "破产审查案件"}), "26")
        self.assertEqual(pccz_adapter.classify_case_type({"ajlx": "破产案件"}), "27")
        self.assertEqual(pccz_adapter.classify_case_type({"ajlx": "强制清算案件"}), "")
        self.assertEqual(pccz_adapter.classify_case_type({"ajlx": "破产上诉案件"}), "")

    def test_collect_short_fallback_and_build_events(self):
        # 全称搜无匹配 → 简称兜底搜到「有限公司」旧名（匹配）与「中电线缆」式干扰（拒绝）
        full_res: list[dict] = []
        short_res = pccz_adapter.parse_case_items(
            _case_html("id_zs1", "（2017）川07破申4号", "破产审查案件", "2017-08-14",
                       "四川省绵阳市中级人民法院", "张娟, 侯燕", "四川荃森实业有限公司")
            + _case_html("id_zs2", "（2019）川07破1号", "破产案件", "2019-01-08",
                         "四川省绵阳市中级人民法院", "罗超", "四川荃森实业有限公司")
            + _case_html("id_noise", "（2019）川07清1号", "强制清算案件", "2019-05-01",
                         "四川省绵阳市中级人民法院", "某某", "四川荃森实业有限公司")
        )
        pace = PaceState(interval_sec=0, daily_limit=200)
        with mock.patch.object(pccz_adapter, "search_cases", side_effect=[full_res, short_res]) as ms:
            res = pccz_adapter.collect({}, [dict(self.ENT_ZS)], pace, today="2026-12-29")

        self.assertEqual(res.status, "ok")
        self.assertEqual(ms.call_count, 2)  # 全称 + 简称各一次
        # 强制清算案件被排除，只留 26 和 27 各一条
        self.assertEqual(len(res.items), 2)
        evs = build_events(res.items, [dict(self.ENT_ZS)])
        self.assertEqual(len(evs), 2)
        by_sub = {e["subcategory"]: e for e in evs}
        self.assertIn("26 破产申请", by_sub)
        self.assertIn("27 破产受理重整清算", by_sub)
        self.assertEqual(by_sub["27 破产受理重整清算"]["case_no"], "（2019）川07破1号")
        self.assertEqual(by_sub["27 破产受理重整清算"]["court"], "四川省绵阳市中级人民法院")
        self.assertEqual(by_sub["27 破产受理重整清算"]["occur_date"], "2019-01-08")
        # 事件主体必须是清单标准全称
        self.assertTrue(all(e["entity_name"] == "四川荃森实业股份有限公司" for e in evs))


class TestAiqichaJudicialListAndT1Dedup(unittest.TestCase):
    def test_17_18_baseline_then_increment_then_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            conn = dbm.connect(str(Path(td) / "t.db"))
            dbm.upsert_entity(conn, AQC_ENT)
            filing1 = {"filingInfoId": "f1", "caseNumber": "(2025)川0191民初100号",
                       "court": "高新法院", "date": "2025-06-01"}
            open1 = {"dataId": "o1", "caseNo": "(2026)津0319民初1号",
                     "court": "天津法院", "hearingDate": "2027-02-02", "caseReason": "保理合同纠纷"}
            lists = {"filinginfoAjax": [filing1], "opennoticeAjax": [open1]}

            def compdata1(sess, path, pid, params=None, need_sign=True):
                d = lists.get(path.rsplit("/", 1)[-1], [])
                return {"status": 0, "data": {"total": len(d), "list": d}}

            # 首扫：17/18 只建基线，不把存量明细当新事件
            r1 = _run_aqc(conn, {"sources": {"aiqicha_profile": "x"}, "pace": {"aiqicha_sub_interval_sec": 0}},
                          {"pid": "p1", "self_risk": 1, "union_risk": 2, "open_status": "开业"},
                          _basic(), "李*", compdata1, "2026-12-29 09:00:00")
            conn.commit()
            self.assertEqual(r1.items, [])
            # 17/18 写入了 stock_total 备查（非 STOCK_FACTOR_CODES 成员）
            smap = T1._stock_map(conn, AQC_ENT["name"])
            self.assertEqual(smap["17"], 1)
            self.assertEqual(smap["18"], 1)
            self.assertNotIn("17", __import__("src.subagents.normalizer.factors", fromlist=["STOCK_FACTOR_CODES"]).STOCK_FACTOR_CODES)

            # 第二轮：新增 1 立案 + 1 开庭
            filing2 = {"filingInfoId": "f2", "caseNumber": "（2026）川0105民初999号",
                       "court": "青羊法院", "date": "2026-12-29"}
            open2 = {"dataId": "o2", "caseNo": "(2027)川01民初88号",
                     "court": "成都中院", "hearingDate": "2027-03-01", "caseReason": "合同纠纷"}
            lists2 = {"filinginfoAjax": [filing1, filing2], "opennoticeAjax": [open1, open2]}

            def compdata2(sess, path, pid, params=None, need_sign=True):
                d = lists2.get(path.rsplit("/", 1)[-1], [])
                return {"status": 0, "data": {"total": len(d), "list": d}}

            r2 = _run_aqc(conn, {"sources": {"aiqicha_profile": "x"}, "pace": {"aiqicha_sub_interval_sec": 0}},
                          {"pid": "p1", "self_risk": 1, "union_risk": 2, "open_status": "开业"},
                          _basic(), "李*", compdata2, "2026-12-29 10:00:00")
            conn.commit()
            evs = build_events(r2.items, [dict(AQC_ENT)])
            by_sub = {e["subcategory"]: e for e in evs}
            self.assertIn("17 立案信息", by_sub)
            self.assertIn("18 开庭公告", by_sub)
            self.assertEqual(by_sub["17 立案信息"]["case_no"], "（2026）川0105民初999号")
            self.assertEqual(by_sub["17 立案信息"]["occur_date"], "2026-12-29")
            self.assertEqual(by_sub["18 开庭公告"]["case_no"], "(2027)川01民初88号")
            self.assertEqual(by_sub["18 开庭公告"]["occur_date"], "2027-03-01")
            # 占位符 '-' 清洗校验：案号为 '-' 时归空且不进标题
            occ2, cno2, court2, txt2 = aiqicha_adapter._detail_event_fields("18", {"caseNo": "-", "court": "某法院", "hearingDate": "2026-09-07"}, "2026-12-29")
            self.assertEqual(cno2, "")
            self.assertEqual(court2, "某法院")
            self.assertIn("法院：某法院", txt2)
            self.assertIn("开庭：2026-09-07", txt2)
            self.assertNotIn("案号：", txt2)

            # 第三轮：幂等复跑无新事件
            r3 = _run_aqc(conn, {"sources": {"aiqicha_profile": "x"}, "pace": {"aiqicha_sub_interval_sec": 0}},
                          {"pid": "p1", "self_risk": 1, "union_risk": 2, "open_status": "开业"},
                          _basic(), "李*", compdata2, "2026-12-29 11:00:00")
            self.assertEqual(r3.items, [])
            conn.close()

    def test_t1_accumulate_dedup_same_case_across_sources(self):
        with tempfile.TemporaryDirectory() as td:
            conn = dbm.connect(str(Path(td) / "t.db"))
            try:
                dbm.upsert_entity(conn, AQC_ENT)
                nm = AQC_ENT["name"]
                items = [
                    RawItem(source="rmfygg", source_id="r1", title=f"开庭公告｜{nm}",
                            case_no="（2026）川0105民初999号", extra={"announcement_type": "开庭公告", "group": "litigation"}),
                    RawItem(source="aiqicha", source_id="a1", title=f"开庭公告：{nm}",
                            case_no="(2026) 川0105民初999号", extra={"change_type": "list_add", "factor_code": "18"}),
                    RawItem(source="aiqicha", source_id="a2", title=f"开庭公告：{nm}",
                            case_no="(2027)川01民初88号", extra={"change_type": "list_add", "factor_code": "18"}),
                ]
                evs = build_events(items, [dict(AQC_ENT)])
                self.assertEqual(len(evs), 3)
                self._insert_raw(conn, evs)

                conn.execute("INSERT INTO t1_applied(norm_key, entity_name, factor_code, level, applied_at) VALUES('__t1_baseline_seeded__','','','',datetime('now'))")
                conn.commit()
                recs = [{"record_id": "rec1", "fields": {"企业名称": AQC_ENT["name"], "18 开庭公告": 10}}]
                # 默认白名单（01-10）不含 18：不往天眼查基数叠加
                u_def, _, _, _ = T1.plan_t1_updates(
                    conn, recs, mode="accumulate", sources=["aiqicha", "rmfygg"], seed_existing=True
                )
                self.assertNotIn("18 开庭公告", u_def.get("rec1", {}))
                # 显式放开 18 时：跨源同案号去重只加 2 次，3 个 norm_key 均落 t1_applied
                updates, applied, _, _ = T1.plan_t1_updates(
                    conn, recs, mode="accumulate", sources=["aiqicha", "rmfygg"],
                    seed_existing=True, accumulate_codes={"18"},
                )
                self.assertEqual(updates["rec1"]["18 开庭公告"], 12)
                self.assertEqual(len(applied["rec1"]), 3)
            finally:
                conn.close()

    def _insert_raw(self, conn, evs):
        for e in evs:
            conn.execute(
                """INSERT INTO events(norm_key, entity_name, credit_code, category, subcategory, title, level, source, case_no, created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (e["norm_key"], e["entity_name"], e["credit_code"], e["category"], e["subcategory"],
                 e["title"], e["level"], e["source"], e["case_no"], "2026-12-29 10:00:00"),
            )
        conn.commit()


if __name__ == "__main__":
    unittest.main()
