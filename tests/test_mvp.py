# -*- coding: utf-8 -*-
"""MVP 测试：主体匹配、分类、幂等。"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from src.common import db as dbm
from src.subagents.collector.base import RawItem
from src.subagents.normalizer.events import build_event, classify_auction, classify_bankruptcy, match_entity

ENTITIES = [
    {"name": "朗基地产集团有限公司", "credit_code": "", "is_core": True, "status": "active", "aliases": []},
    {"name": "四川仙林农业发展有限公司", "credit_code": "", "is_core": False, "status": "active", "aliases": []},
]


class TestMatch(unittest.TestCase):
    def test_exact_name(self):
        ent = match_entity("（2026）川0182破1号四川仙林农业发展有限公司债权申报公告", ENTITIES)
        self.assertEqual(ent["name"], "四川仙林农业发展有限公司")

    def test_no_false_positive(self):
        self.assertIsNone(match_entity("（2026）川01破1号某某无关公司公告", ENTITIES))


class TestClassify(unittest.TestCase):
    def test_bankruptcy_receipt_p0(self):
        self.assertEqual(classify_bankruptcy("（2026）川01破1号某公司破产受理公告")[1], "P0")

    def test_bankruptcy_terminate_p1(self):
        self.assertEqual(classify_bankruptcy("某公司破产程序终结公告")[1], "P1")

    def test_auction_equity(self):
        self.assertEqual(classify_auction("某公司持有的股权拍卖")[0], "股权司法拍卖")

    def test_auction_flow(self):
        self.assertEqual(classify_auction("某房产二拍流拍")[0], "司法拍卖流拍")


class TestEventAndDb(unittest.TestCase):
    def test_norm_key_stable(self):
        item = RawItem(source="bankruptcy", source_id="abc123", title="四川仙林农业发展有限公司破产受理公告", occur_date="2026-07-29")
        ev1 = build_event(item, ENTITIES[1])
        ev2 = build_event(item, ENTITIES[1])
        self.assertEqual(ev1["norm_key"], ev2["norm_key"])
        self.assertEqual(ev1["level"], "P0")

    def test_insert_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            conn = dbm.connect(str(Path(td) / "t.db"))
            item = RawItem(source="auction", source_id="x1", title="某公司不动产拍卖", occur_date="2026-12-01")
            ev = build_event(item, ENTITIES[1])
            self.assertTrue(dbm.insert_event(conn, ev))
            self.assertFalse(dbm.insert_event(conn, ev))
            n = conn.execute("select count(*) from events").fetchone()[0]
            self.assertEqual(n, 1)
            conn.close()


if __name__ == "__main__":
    unittest.main()
