# -*- coding: utf-8 -*-
"""因子 34（商票逾期 / 票交所《信用信息未披露名单》）采集测试。

核心不变量：
1. 名单 PDF 解析必须逐页跳过页首页码/表头、截断金融机构附表、允许末行缺企业名；
2. 匹配是全量名单 × 主体名单一次完成（信用代码精确优先，缺代码才退回名称精确），不逐家查；
3. 期次匹配未完成时快照不得把「没算过」写成 0；
4. 0→1 变动 → 变动索引 → 第二层从本地已落库名单产明细（不再发网络请求）；
5. 表三明细必须带官方平台原文链接，口径为「官方名单（未披露口径）」。
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from src.common import db as dbm
from src.subagents.collector import detail_layer as dl
from src.subagents.collector import factor_policy as policy
from src.subagents.collector import factor_store as store
from src.subagents.collector import shcpe_adapter as shcpe
from src.subagents.collector import snapshot_layer

ENT = "朗基地产集团有限公司"
ENT_CC = "915101006743279232"
ENT2 = "成都朗基汇物业服务有限公司"
ENT2_CC = "91510100MA6C123456"
PREV_DAY = "2026-12-29"
CUR_DAY = "2026-12-30"


def _make_pdf(path: Path) -> None:
    """构造一份与真实版式同构的小 PDF：两页、跨行企业名、末行缺名、金融机构附表。"""
    import fitz

    doc = fitz.open()

    def put(page, x, y, text):
        page.insert_text(fitz.Point(x, y), text, fontname="china-s", fontsize=10)

    pg = doc.new_page()
    put(pg, 72, 60, "1")                      # 页首页码
    put(pg, 72, 80, "序号")
    put(pg, 72, 96, "企业名称")
    put(pg, 300, 96, "统一社会信用代码")
    put(pg, 72, 120, "1")
    put(pg, 72, 140, "成都朗基汇物业服务")     # 长名跨两行
    put(pg, 72, 156, "有限公司")
    put(pg, 300, 156, ENT2_CC)
    put(pg, 72, 180, "2")
    put(pg, 72, 200, "四川某建设集团有限公司")
    put(pg, 300, 200, "91510000322222222X")

    pg2 = doc.new_page()
    put(pg2, 72, 60, "2")                     # 页首页码
    put(pg2, 72, 80, "序号")
    put(pg2, 72, 96, "企业名称")
    put(pg2, 300, 96, "统一社会信用代码")
    put(pg2, 72, 120, "3")
    put(pg2, 72, 140, "成都某贸易有限公司")
    put(pg2, 300, 140, "91510100MA6C00000A")
    put(pg2, 72, 180, "序号")
    put(pg2, 72, 196, "金融机构名称")
    put(pg2, 300, 196, "统一社会信用代码")
    put(pg2, 72, 220, "1")
    put(pg2, 72, 240, "某银行股份有限公司")
    put(pg2, 300, 240, "91510000111111111B")
    doc.save(str(path))
    doc.close()


class TestPolicyWiring(unittest.TestCase):
    def test_34_is_wired_to_official_shcpe(self):
        self.assertTrue(policy.is_wired("34"))
        self.assertEqual(policy.detail_kind("34"), policy.KIND_SIGNAL)
        self.assertEqual(policy.fetch_cost("34"), policy.COST_REUSE)
        self.assertEqual(policy.source_chain("34"), ("shcpe",))
        self.assertTrue(policy.is_official_source("shcpe"))
        self.assertTrue(policy.needs_external_fetch("34"))
        self.assertFalse(policy.is_blocked("34"))
        self.assertTrue(policy.has_source("34"))
        self.assertEqual(policy.value_mode("34"), "num")

    def test_32_and_33_35_still_manual_or_count(self):
        self.assertTrue(policy.is_blocked("33"))
        self.assertTrue(policy.is_blocked("35"))
        self.assertFalse(policy.is_count_only("32"))

    def test_no_hardcoded_machine_paths(self):
        src = Path(shcpe.__file__).read_text(encoding="utf-8")
        for bad in ("C:\\", "D:\\", "E:\\", "/Users/", "C:/Python", "127.0.0.1", "9222"):
            self.assertNotIn(bad, src, f"发现硬编码 {bad}")


class TestParseListPdf(unittest.TestCase):
    def test_parse_handles_pagination_multiline_and_appendix(self):
        tmp = tempfile.mkdtemp()
        p = Path(tmp) / "list.pdf"
        _make_pdf(p)
        rows = shcpe.parse_list_pdf(p)
        self.assertEqual([r["seq"] for r in rows], [1, 2, 3])
        self.assertEqual(rows[0]["name"], "成都朗基汇物业服务有限公司")
        self.assertEqual(rows[0]["uscc"], ENT2_CC)
        # 金融机构附表不得混入正文
        self.assertFalse(any("某银行" in r["name"] for r in rows))

    def test_parse_allows_blank_name(self):
        p = str(Path(tempfile.mkdtemp()) / "list.pdf")
        _make_pdf(Path(p))
        rows = shcpe.parse_list_pdf(p)
        self.assertTrue(all(r["uscc"] for r in rows))

    def test_article_url_carries_article_id(self):
        u = shcpe.article_url("A2026121553951820")
        self.assertIn("disclosure.cpisp.shcpe.com.cn", u)
        self.assertIn("A2026121553951820", u)


class _DbBase(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.mkdtemp()
        self.conn = sqlite3.connect(str(Path(self._dir) / "t.db"))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(
            "CREATE TABLE entities (name TEXT PRIMARY KEY, credit_code TEXT DEFAULT '',"
            " tags TEXT DEFAULT '[]', is_core INTEGER DEFAULT 0, status TEXT DEFAULT 'active',"
            " aliases TEXT DEFAULT '[]', category TEXT DEFAULT '', relation TEXT DEFAULT '',"
            " open_status TEXT DEFAULT '', updated_at TEXT);"
            "CREATE TABLE aqc_snapshot (entity_name TEXT PRIMARY KEY, self_risk INTEGER,"
            " union_risk INTEGER, open_status TEXT, pid TEXT, reg_no TEXT, updated_at TEXT);"
        )
        store.ensure_schema(self.conn)
        store.ensure_upstream_tables(self.conn)

    def tearDown(self):
        self.conn.close()

    def _seed_issue(self, matched: int = 1, with_hit: bool = False):
        self.conn.execute(
            "INSERT INTO shcpe_issue(issue, article_id, title, publish_date, total_rows,"
            " source_url, matched, fetched_at) VALUES(?,?,?,?,?,?,?,?)",
            ("2026-11", "A2026121553951820", "2026年11月信用信息未披露名单",
             "2026-12-15", 3, shcpe.article_url("A2026121553951820"), matched, "x"),
        )
        for seq, name, cc in ((1, ENT2, ENT2_CC), (2, "四川某建设集团有限公司", "91510000322222222X")):
            self.conn.execute(
                "INSERT INTO shcpe_list_raw(issue, seq, entity_name, credit_code) VALUES(?,?,?,?)",
                ("2026-11", seq, name, cc),
            )
        if with_hit:
            self.conn.execute(
                "INSERT INTO shcpe_entity_hit(entity_name, credit_code, issue, seq, list_name,"
                " list_uscc, fetched_at) VALUES(?,?,?,?,?,?,?)",
                (ENT2, ENT2_CC, "2026-11", 1, ENT2, ENT2_CC, "x"),
            )
        self.conn.commit()


class TestMatching(_DbBase):
    def test_match_by_credit_code_then_name_fallback(self):
        self.conn.execute("INSERT INTO shcpe_list_raw(issue, seq, entity_name, credit_code)"
                          " VALUES('2026-11', 1, ?, ?)", (ENT2, ENT2_CC))
        self.conn.execute("INSERT INTO shcpe_list_raw(issue, seq, entity_name, credit_code)"
                          " VALUES('2026-11', 2, ?, ?)", (ENT, "91510100MA6C99999Z"))  # 名单代码错/变更
        self.conn.execute("INSERT INTO shcpe_issue(issue, title, publish_date) VALUES('2026-11','t','2026-12-15')")
        ents = [
            {"name": ENT2, "credit_code": ENT2_CC, "status": "active"},       # 代码命中
            {"name": ENT, "credit_code": "", "status": "active"},            # 缺代码 → 名称精确命中
            {"name": "不相关公司", "credit_code": "91510000000000000A", "status": "active"},
            {"name": ENT2, "credit_code": ENT2_CC, "status": "inactive"},     # 非 active 不参与
        ]
        n = shcpe.match_entities(self.conn, ents, "2026-11")
        self.assertEqual(n, 2)
        hit = self.conn.execute("SELECT matched FROM shcpe_issue WHERE issue='2026-11'").fetchone()[0]
        self.assertEqual(hit, 1)
        names = {r[0] for r in self.conn.execute("SELECT entity_name FROM shcpe_entity_hit")}
        self.assertEqual(names, {ENT2, ENT})

    def test_match_is_idempotent(self):
        self.conn.execute("INSERT INTO shcpe_list_raw(issue, seq, entity_name, credit_code)"
                          " VALUES('2026-11', 1, ?, ?)", (ENT, ENT_CC))
        self.conn.execute("INSERT INTO shcpe_issue(issue, title, publish_date) VALUES('2026-11','t','2026-12-15')")
        ents = [{"name": ENT, "credit_code": ENT_CC, "status": "active"}]
        shcpe.match_entities(self.conn, ents, "2026-11")
        shcpe.match_entities(self.conn, ents, "2026-11")
        n = self.conn.execute("SELECT COUNT(*) FROM shcpe_entity_hit").fetchone()[0]
        self.assertEqual(n, 1)


class TestSnapshotReadsCache(_DbBase):
    def _rec(self):
        ents = [{"name": ENT, "credit_code": ENT_CC, "status": "active"}]
        recs = snapshot_layer._snapshot_records_shcpe(self.conn, ents[0], CUR_DAY, {})
        return recs

    def test_unmatched_issue_yields_no_record_not_zero(self):
        self._seed_issue(matched=0)
        self.assertEqual(self._rec(), [])

    def test_matched_without_hit_is_zero(self):
        self._seed_issue(matched=1, with_hit=False)
        recs = self._rec()
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["factor_code"], "34")
        self.assertEqual(recs[0]["value"], 0)
        self.assertEqual(recs[0]["primary_source"], "shcpe")
        self.assertEqual(recs[0]["meta"]["issue"], "2026-11")
        self.assertIn("未披露", recs[0]["meta"]["note"])

    def test_matched_hit_is_one(self):
        self.conn.execute("INSERT INTO entities(name, credit_code, status) VALUES(?,?, 'active')",
                          (ENT2, ENT2_CC))
        self._seed_issue(matched=1, with_hit=True)
        recs = snapshot_layer._snapshot_records_shcpe(
            self.conn, {"name": ENT2, "credit_code": ENT2_CC}, CUR_DAY, {})
        self.assertEqual(recs[0]["value"], 1)
        self.assertEqual(recs[0]["source_url"], shcpe.article_url("A2026121553951820"))


class TestDetailFlow(_DbBase):
    def setUp(self):
        super().setUp()
        self.conn.execute("INSERT INTO entities(name, credit_code, status) VALUES(?,?, 'active')",
                          (ENT2, ENT2_CC))
        self.conn.execute("INSERT INTO aqc_snapshot(entity_name, pid, open_status) VALUES(?,?,?)",
                          (ENT2, "66233188314283", "开业"))
        self._seed_issue(matched=1, with_hit=True)
        self.conn.commit()
        wl = Path(self._dir) / "wl.json"
        wl.write_text(json.dumps([{"name": ENT2, "credit_code": ENT2_CC, "status": "active"}],
                                 ensure_ascii=False), encoding="utf-8")
        self.cfg = {"watchlist_path": str(wl), "routing": {}, "sources": {}, "pace": {}}

    def test_collect_builds_rawitem_from_cache(self):
        res = shcpe.collect(self.cfg, [{"name": ENT2, "credit_code": ENT2_CC}], None, conn=self.conn)
        self.assertEqual(res.status, "ok")
        self.assertEqual(len(res.items), 1)
        it = res.items[0]
        self.assertEqual(it.source, "shcpe")
        self.assertEqual(it.source_id, "2026-11#1")
        self.assertIn("未披露名单", it.title)
        self.assertTrue(it.url.startswith("https://disclosure.cpisp.shcpe.com.cn/"))
        self.assertEqual(it.extra["factor_code"], "34")
        self.assertEqual(it.extra["caliber"], "未披露名单口径")

    def test_collect_returns_empty_without_hit(self):
        self.conn.execute("DELETE FROM shcpe_entity_hit")
        self.conn.commit()
        res = shcpe.collect(self.cfg, [{"name": ENT2, "credit_code": ENT2_CC}], None, conn=self.conn)
        self.assertEqual(res.items, [])
        self.assertEqual(res.status, "empty")

    def test_zero_to_one_flows_to_detail_with_official_link(self):
        store.put_snapshot(self.conn, PREV_DAY, ENT2, "34", 0, status=store.STATUS_OK)
        store.put_snapshot(self.conn, CUR_DAY, ENT2, "34", 1, status=store.STATUS_OK)
        self.conn.commit()
        changes = store.detect_changes(self.conn, CUR_DAY)
        hit = [c for c in changes if c["factor_code"] == "34"]
        self.assertEqual(len(hit), 1)
        st = dl.fetch_day(self.cfg, self.conn, day=CUR_DAY)
        self.assertEqual(st["details"], 1)
        row = dict(self.conn.execute(
            "SELECT * FROM factor_detail WHERE factor_code='34'").fetchone())
        self.assertEqual(row["source"], "shcpe")
        self.assertIn("未披露名单", row["summary"])
        self.assertIn("A2026121553951820", row["source_url"])
        q = dict(self.conn.execute(
            "SELECT status FROM factor_change_queue WHERE factor_code='34'").fetchone())
        self.assertEqual(q["status"], store.QUEUE_FETCHED)

    def test_observation_view_marks_official_caliber(self):
        store.put_snapshot(self.conn, PREV_DAY, ENT2, "34", 0)
        store.put_snapshot(self.conn, CUR_DAY, ENT2, "34", 1)
        self.conn.commit()
        store.detect_changes(self.conn, CUR_DAY)
        dl.fetch_day(self.cfg, self.conn, day=CUR_DAY)
        obs = dict(self.conn.execute(
            "SELECT * FROM v_source_observations WHERE factor_code='34'").fetchone())
        self.assertEqual(obs["caliber"], "官方名单（未披露口径）")
        self.assertEqual(obs["entity_name"], ENT2)


class TestFreshDbDegrades(unittest.TestCase):
    def test_second_layer_without_cache_is_no_detail_not_crash(self):
        tmp = tempfile.mkdtemp()
        conn = dbm.connect(Path(tmp) / "f.db")
        store.ensure_schema(conn)
        store.put_snapshot(conn, PREV_DAY, ENT, "34", 0)
        store.put_snapshot(conn, CUR_DAY, ENT, "34", 1)
        store.detect_changes(conn, CUR_DAY)
        cfg = {"watchlist_path": "", "routing": {}, "sources": {}, "pace": {}}
        st = dl.fetch_day(cfg, conn, day=CUR_DAY)
        self.assertEqual(st["failed"], 0)
        self.assertEqual(st["no_detail"], 1)
        conn.close()


if __name__ == "__main__":
    unittest.main()
