# -*- coding: utf-8 -*-
"""结合层缺陷修复的回归测试：实体字段落库、旧库迁移、T6 口径、多表同步、
aiqicha 幂等键、限频持久化、rmfygg/pccz 分类与运行时路径解析。
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from src.common import db as dbm
from src.common.pace import PaceState
from src.common.runtime import load_config
from src.main_agent import orchestrator
from src.subagents.collector import aiqicha_adapter, pccz_adapter
from src.subagents.collector.base import CollectResult, RawItem
from src.subagents.normalizer.events import build_event
from src.subagents.notifier import feishu as F

ENT = {
    "name": "朗基地产集团有限公司",
    "credit_code": "915101006743279232",
    "category": "朗基系",
    "relation": "自有托管",
    "open_status": "存续",
    "is_core": True,
    "status": "active",
    "aliases": [],
}


def _cfg(tmp: Path) -> dict:
    return {
        "db_path": str(tmp / "t.db"),
        "evidence_dir": str(tmp / "evidence"),
        "raw_dir": str(tmp / "raw"),
        "watchlist_path": str(tmp / "entities.json"),
        "sources": {"bankruptcy_db": str(tmp / "none.db")},
        "feishu": {
            "base_token": "test",
            "tables": {"t2": "tblT2", "t3": "tblT3", "t6": "tblT6"},
            "report_user_id": "ou_test",
        },
        "pace": {"query_interval_sec": 0, "stop_after_consecutive_invalid": 2, "daily_limit": 60},
    }


class TestEntityFieldsAndMigration(unittest.TestCase):
    def test_entity_category_relation_written_to_t2(self):
        conn = dbm.connect(":memory:")
        dbm.upsert_entity(conn, ENT)
        emap = F._entity_map(conn)
        ev = build_event(
            RawItem(source="pccz", source_id="a1", title=f"{ENT['name']}破产受理公告"),
            ENT,
        )
        rec = F.event_to_t2(ev, emap[ENT["name"]])
        self.assertEqual(rec.get("主体类别"), "朗基系")
        self.assertEqual(rec.get("与我方关系"), "自有托管")
        self.assertEqual(rec.get("当前存续状态"), "存续")

    def test_old_db_migrated_without_data_loss(self):
        with tempfile.TemporaryDirectory() as td:
            p = str(Path(td) / "old.db")
            raw = sqlite3.connect(p)
            raw.executescript(
                """CREATE TABLE entities(name TEXT PRIMARY KEY, credit_code TEXT DEFAULT '',
                     tags TEXT DEFAULT '[]', is_core INTEGER DEFAULT 0,
                     status TEXT DEFAULT 'active', aliases TEXT DEFAULT '[]', updated_at TEXT);
                   INSERT INTO entities(name) VALUES('存量公司');
                   CREATE TABLE feishu_sync(norm_key TEXT PRIMARY KEY, record_id TEXT,
                     table_name TEXT, synced_at TEXT);
                   INSERT INTO feishu_sync VALUES('k1', 'rec1', 'tblT2', '2026-12-28 10:00:00');"""
            )
            raw.commit()
            raw.close()

            conn = dbm.connect(p)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(entities)").fetchall()}
            self.assertTrue({"category", "relation", "open_status"} <= cols)
            self.assertEqual(conn.execute("SELECT name FROM entities").fetchone()[0], "存量公司")
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM feishu_sync").fetchone()[0], 1)
            # 同一 norm_key 可写入另一张表
            conn.execute(
                "INSERT INTO feishu_sync VALUES('k1','rec2','tblT3','2026-12-29 10:00:00')"
            )
            conn.commit()
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM feishu_sync").fetchone()[0], 2)
            conn.close()


class TestT6Semantics(unittest.TestCase):
    def test_failed_not_marked_healthy_or_unsynced(self):
        rec = F.stat_to_t6("pccz", {"status": "failed", "items": 0, "error": "timeout"},
                           "2026-12-29 09:00", 31)
        self.assertEqual(rec["查询结果"], "未查成")
        self.assertEqual(rec["最终采信"], "否")
        self.assertNotIn("风控状态", rec)
        self.assertNotIn("冲突类型", rec)

    def test_failed_captcha_detected(self):
        rec = F.stat_to_t6("aiqicha", {"status": "failed", "items": 0, "error": "触发验证码"},
                           "2026-12-29 09:00", 31)
        self.assertEqual(rec.get("风控状态"), "验证码")

    def test_zero_items_not_adopted_as_no_risk(self):
        rec = F.stat_to_t6("pccz", {"status": "ok", "items": 0}, "2026-12-29 09:00", 31)
        self.assertEqual(rec["查询结果"], "无")
        self.assertEqual(rec["最终采信"], "暂定")
        self.assertIn("采集 0 条", rec["值/摘要"])
        self.assertIn("不代表主体无风险", rec["值/摘要"])


class TestMultiTableSync(unittest.TestCase):
    def test_same_event_can_sync_to_t2_and_t3_once_each(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = _cfg(Path(td))
            conn = dbm.connect(cfg["db_path"])
            dbm.upsert_entity(conn, ENT)
            ev = build_event(
                RawItem(source="pccz", source_id="s1", title=f"{ENT['name']}破产受理公告"),
                ENT,
            )
            dbm.insert_event(conn, ev)
            conn.commit()
            counter = {"n": 0}

            def fake_batch(c, key, records):
                counter["n"] += 1
                return [f"rec{counter['n']}_{i}" for i in range(len(records))]

            with mock.patch.object(F, "_batch_create", side_effect=fake_batch):
                self.assertEqual(F.sync_events(conn, cfg, to="t2")["created"], 1)
                self.assertEqual(F.sync_events(conn, cfg, to="t2")["created"], 0)
                self.assertEqual(F.sync_events(conn, cfg, to="t3")["created"], 1)
                self.assertEqual(F.sync_events(conn, cfg, to="t3")["created"], 0)
            conn.close()


class TestAiqichaIdempotency(unittest.TestCase):
    def test_same_day_distinct_deltas_not_collapsed(self):
        with tempfile.TemporaryDirectory() as td:
            db_path = str(Path(td) / "aqc.db")
            conn = dbm.connect(db_path)
            ents = [dict(ENT)]
            risks = iter([10, 13, 15])

            def fake_search(sess, name):
                r = next(risks)
                return {"pid": "p1", "self_risk": r, "union_risk": r,
                        "open_status": "存续", "reg_no": "", "logged_in": 1}

            cfg = {"sources": {"aiqicha_profile": str(Path(td) / "prof")}}
            pace = PaceState(interval_sec=0)
            with mock.patch.object(aiqicha_adapter, "make_session", return_value=object()), \
                 mock.patch.object(aiqicha_adapter, "search_company", side_effect=fake_search):
                r1 = aiqicha_adapter.collect(cfg, ents, pace, conn=conn, today="2026-12-29 09:00:00")
                conn.commit()
                r2 = aiqicha_adapter.collect(cfg, ents, pace, conn=conn, today="2026-12-29 11:00:00")
                conn.commit()
                r3 = aiqicha_adapter.collect(cfg, ents, pace, conn=conn, today="2026-12-29 15:00:00")
                conn.commit()

            self.assertEqual(len(r1.items), 0)  # 首扫建基线
            self.assertEqual(len(r2.items), 1)
            self.assertEqual(len(r3.items), 1)
            ev2 = build_event(r2.items[0], ENT)
            ev3 = build_event(r3.items[0], ENT)
            self.assertNotEqual(ev2["norm_key"], ev3["norm_key"])
            self.assertTrue(dbm.insert_event(conn, ev2))
            self.assertTrue(dbm.insert_event(conn, ev3))
            conn.close()


class TestPaceAndPerPageWait(unittest.TestCase):
    def test_daily_quota_persisted_across_instances(self):
        conn = dbm.connect(":memory:")
        p1 = PaceState(interval_sec=0, daily_limit=2, conn=conn, day="2026-12-29")
        p1.record("pccz", True)
        p1.record("pccz", True)
        self.assertEqual(p1.quota_left("pccz"), 0)

        p2 = PaceState(interval_sec=0, daily_limit=2, conn=conn, day="2026-12-29")
        self.assertEqual(p2.quota_left("pccz"), 0)
        p3 = PaceState(interval_sec=0, daily_limit=2, conn=conn, day="2026-12-30")
        self.assertEqual(p3.quota_left("pccz"), 2)

    def test_pccz_pages_are_paced_and_counted(self):
        html_item = (
            '<li class="clearfix"><a title="朗基地产集团有限公司破产受理公告" '
            'href="/pcajxxw/pcgg/ggxq?id={id}">x</a>'
            '<span class="ajlx">破产受理</span><span class="date">2026-12-20</span></li>'
        )
        page1 = "".join(html_item.format(id=f"{i:040x}") for i in range(10))
        page2 = "".join(html_item.format(id=f"{i+100:040x}") for i in range(10))
        page3 = ""
        pages = {1: page1, 2: page2, 3: page3}
        pace = PaceState(interval_sec=0, daily_limit=60)
        with mock.patch.object(pccz_adapter, "_fetch_page", side_effect=lambda name, pg: pages[pg]), \
             mock.patch.object(pace, "wait", wraps=pace.wait) as w:
            items = pccz_adapter.search_company(ENT["name"], pace=pace)
        self.assertEqual(len(items), 20)
        self.assertEqual(w.call_count, 3)  # 每一页（含最后一页空页）都过限频
        self.assertEqual(pace.quota_left("pccz"), 57)


class TestClassificationAndOrchestration(unittest.TestCase):
    def test_rmfygg_auction_core_asset_p0(self):
        item = RawItem(
            source="rmfygg", source_id="u1",
            title=f"拍卖公告｜{ENT['name']}｜某处不动产拍卖",
            extra={"announcement_type": "拍卖公告", "group": "litigation"},
        )
        ev = build_event(item, ENT)
        self.assertEqual(ev["category"], "司法执行")
        self.assertEqual(ev["level"], "P0")

    def test_rmfygg_execution_judgment_is_p2(self):
        item = RawItem(
            source="rmfygg", source_id="u2", title=f"裁判文书（执行）｜{ENT['name']}｜裁定",
            extra={"announcement_type": "裁判文书（执行）", "group": "litigation"},
        )
        self.assertEqual(build_event(item, ENT)["level"], "P2")

    def test_pccz_restructuring_draft_not_p0(self):
        item = RawItem(source="pccz", source_id="p1", title=f"{ENT['name']}重整计划草案公告")
        self.assertEqual(build_event(item, ENT)["level"], "P1")

    def test_runtime_empty_source_stays_empty(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "c.json"
            p.write_text(json.dumps({
                "db_path": "data/x.db", "evidence_dir": "data/ev", "raw_dir": "data/raw",
                "watchlist_path": "data/e.json", "sources": {"pccz": ""},
            }), encoding="utf-8")
            cfg = load_config(str(p))
            self.assertEqual(cfg["sources"]["pccz"], "")

    def test_orchestrator_returns_only_new_events(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            (tmp / "entities.json").write_text(json.dumps([ENT], ensure_ascii=False), encoding="utf-8")
            cfg_p = tmp / "runtime.json"
            cfg_p.write_text(json.dumps(_cfg(tmp), ensure_ascii=False), encoding="utf-8")
            item = RawItem(source="fake", source_id="x1", title=f"{ENT['name']}破产受理公告",
                           extra={"announcement_type": "破产受理"})
            fake_spec = {"kind": "live", "fn": lambda *a, **k: CollectResult("fake", [item], "ok")}
            with mock.patch.dict(orchestrator.ADAPTERS, {"fake": fake_spec}, clear=False):
                r1 = orchestrator.run(sources=["fake"], cfg_path=str(cfg_p))
                r2 = orchestrator.run(sources=["fake"], cfg_path=str(cfg_p))
            self.assertEqual(r1["total_new"], 1)
            self.assertEqual(len(r1["events"]), 1)
            self.assertEqual(r2["total_new"], 0)
            self.assertEqual(len(r2["events"]), 0)


if __name__ == "__main__":
    unittest.main()
