# -*- coding: utf-8 -*-
"""纯采集入口边界测试：只落本地库与交接包，绝不调用任何飞书写入接口。"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import collect_aiqicha_factors as cfa  # noqa: E402
from src.common import db as dbm  # noqa: E402


class TestPureCollectionHandoff(unittest.TestCase):
    def test_no_feishu_calls_and_handoff_complete(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db_path = tmp / "test.db"
            raw_path = tmp / "coverage_raw.json"
            raw_path.write_text(json.dumps({"甲公司": {"tyc": {"counts": {"L18": 48}}, "keep": 1}}), encoding="utf-8")

            conn = sqlite3.connect(str(db_path))
            conn.executescript(dbm.SCHEMA)
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS aqc_factor_base (
                  entity_name TEXT NOT NULL, factor_code TEXT NOT NULL,
                  stock_total INTEGER DEFAULT 0, updated_at TEXT,
                  PRIMARY KEY(entity_name, factor_code));
                CREATE TABLE IF NOT EXISTS aqc_snapshot (
                  entity_name TEXT PRIMARY KEY, open_status TEXT, pid TEXT,
                  self_risk INTEGER, union_risk INTEGER);
                INSERT INTO aqc_factor_base VALUES ('甲公司', '17', 2, '2026-12-29'),
                                                    ('甲公司', '18', 9, '2026-12-29'),
                                                    ('甲公司', '24', 0, '2026-12-29');
                INSERT INTO aqc_snapshot VALUES ('甲公司', '存续', 'pid1', 1, 2);
                INSERT INTO entities(name, credit_code) VALUES ('甲公司', 'CODE1');
                """
            )
            conn.commit()
            conn.close()

            fake_run_ret = {
                "run_id": "run-test-1", "started_at": "2026-12-29 15:00:00", "ended_at": "2026-12-29 15:01:00",
                "entities": 1, "total_new": 1,
                "stats": {"aiqicha": {"status": "ok", "error": "", "items": 3}},
                "events": [{"norm_key": "甲公司|aiqicha|new1"}, {"norm_key": "甲公司|aiqicha|new2"}],
            }
            cfg = {"db_path": str(db_path), "feishu": {}}
            with mock.patch.object(cfa, "load_config", return_value=cfg), \
                 mock.patch.object(cfa, "settings", return_value={"raw_path": raw_path}), \
                 mock.patch.object(cfa.orchestrator, "run", return_value=fake_run_ret) as m_run, \
                 mock.patch("src.subagents.notifier.feishu._run", side_effect=AssertionError("禁止调飞书")) as m_lark:
                out = cfa.collect_and_export(entity_names=["甲公司"], handoff_dir=tmp / "handoff")
                self.assertEqual(m_lark.call_count, 0)
                self.assertEqual(m_run.call_args.kwargs["mode"], "collect")
                self.assertEqual(out["new_norm_keys"], ["甲公司|aiqicha|new1", "甲公司|aiqicha|new2"])
                self.assertEqual(out["factor_totals"]["甲公司"], {"17": 2, "18": 9, "24": 0})
                self.assertFalse(out["feishu_written"])

            # 落盘交接文件与 coverage_raw 校验
            hfile = tmp / "handoff" / "aiqicha_run-test-1.json"
            self.assertTrue(hfile.exists())
            saved = json.loads(hfile.read_text(encoding="utf-8"))
            self.assertEqual(saved["factor_totals"]["甲公司"]["17"], 2)
            raw = json.loads(raw_path.read_text(encoding="utf-8"))
            self.assertEqual(raw["甲公司"]["tyc"]["counts"]["L18"], 48, "其他源观测不得被覆盖")
            self.assertEqual(raw["甲公司"]["keep"], 1)
            self.assertEqual(raw["甲公司"]["aiqicha"]["factor_totals"]["18"], 9)
            self.assertEqual(raw["甲公司"]["aiqicha_details"]["filinginfoAjax"]["total"], 2)
            self.assertEqual(raw["甲公司"]["aiqicha_details"]["opennoticeAjax"]["total"], 9)


if __name__ == "__main__":
    unittest.main()


class TestRegistrarDelegation(unittest.TestCase):
    def test_register_flag_delegates_to_registrar_agent_only(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db_path = tmp / "test.db"
            raw_path = tmp / "coverage_raw.json"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(dbm.SCHEMA)
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS aqc_factor_base (
                  entity_name TEXT NOT NULL, factor_code TEXT NOT NULL,
                  stock_total INTEGER DEFAULT 0, updated_at TEXT,
                  PRIMARY KEY(entity_name, factor_code));
                CREATE TABLE IF NOT EXISTS aqc_snapshot (
                  entity_name TEXT PRIMARY KEY, open_status TEXT, pid TEXT,
                  self_risk INTEGER, union_risk INTEGER);
                """
            )
            conn.commit()
            conn.close()
            fake_ret = {
                "run_id": "run-reg-1", "started_at": "2026-12-29 16:00:00", "ended_at": "2026-12-29 16:01:00",
                "entities": 1, "total_new": 1,
                "stats": {"aiqicha": {"status": "ok", "error": "", "items": 1}},
                "events": [{"norm_key": "甲公司|aiqicha|x", "entity_name": "甲公司"}],
            }
            cfg = {"db_path": str(db_path), "watchlist_path": str(ROOT / "data" / "entities.json"), "feishu": {}}
            with mock.patch.object(cfa, "load_config", return_value=cfg), \
                 mock.patch.object(cfa, "settings", return_value={"raw_path": raw_path}), \
                 mock.patch.object(cfa.orchestrator, "run", return_value=fake_ret), \
                 mock.patch("src.subagents.registrar.agent.register_events", return_value={"ok": True, "processed": 1}) as m_reg, \
                 mock.patch("src.subagents.notifier.feishu._run", side_effect=AssertionError("采集模块不得直调飞书")):
                out = cfa.collect_and_export(entity_names=[], handoff_dir=tmp / "h", register=True, register_write_t1=False)
                self.assertEqual(m_reg.call_count, 1)
                self.assertEqual(m_reg.call_args.kwargs["write_t1"], False)
                self.assertTrue(out["feishu_written"])
