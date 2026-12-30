# -*- coding: utf-8 -*-
"""多源核验（主源+交叉源+触发式补采）路由与任务流测试。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from src.common import db as dbm
from src.subagents.verifier import routing, workflow

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))


class TestRouting(unittest.TestCase):
    def test_all_35_covered_and_valid(self):
        routes = routing.default_routes()
        self.assertEqual(len(routes), 35)
        self.assertEqual(routing.validate_routes(routes), [])
        for code in routes:
            r = routes[code]
            self.assertTrue(r["primary"] or r["trigger"], code)
            self.assertTrue(r["name"].startswith(code + " "), code)

    def test_key_factor_roles(self):
        r24 = routing.route_for("24")
        self.assertIn("tyc", r24["primary"])
        self.assertIn("aiqicha", r24["cross"])
        self.assertIn("tyc_detail", r24["trigger"])
        r27 = routing.route_for("27")
        self.assertIn("pccz", r27["primary"])
        self.assertIn("rmfygg", r27["cross"])
        self.assertEqual(routing.route_for("L24")["code"], "24")

    def test_runtime_override(self):
        cfg = {"routing": {"24": {"cross": ["aiqicha"]}}}
        r = routing.route_for("24", cfg)
        self.assertEqual(r["cross"], ["aiqicha"])
        self.assertEqual(r["primary"], ["tyc"])

    def test_unknown_code_raises(self):
        with self.assertRaises(ValueError):
            routing.route_for("99")


class TestWorkflow(unittest.TestCase):
    def setUp(self):
        self.conn = dbm.connect(":memory:")

    def tearDown(self):
        self.conn.close()

    def test_observation_baseline_then_change_creates_task(self):
        r1 = workflow.record_observation(self.conn, "甲公司", "24", "tyc", 2, run_id="r1", day="2026-12-29")
        self.assertTrue(r1["baseline"])
        self.assertFalse(r1["changed"])
        r2 = workflow.record_observation(self.conn, "甲公司", "24", "tyc", 2, run_id="r2", day="2026-12-29")
        self.assertFalse(r2["changed"])
        self.assertEqual(r2["task_id"], "")
        r3 = workflow.record_observation(self.conn, "甲公司", "24", "tyc", 3, run_id="r3", day="2026-12-30")
        self.assertTrue(r3["changed"])
        self.assertEqual(r3["delta"], 1.0)
        t = workflow.get_task(self.conn, r3["task_id"])
        self.assertEqual(t["reason"], "daily_change")
        self.assertEqual(t["status"], "pending")
        self.assertIn("tyc", t["primary_sources"])
        self.assertIn("aiqicha", t["cross_sources"])
        self.assertIn("tyc_detail", t["trigger_sources"])
        # 同一天同主体/因子/原因去重
        r4 = workflow.record_observation(self.conn, "甲公司", "24", "tyc", 4, run_id="r4", day="2026-12-30")
        self.assertEqual(r4["task_id"], r3["task_id"])

    def test_cross_discrepancy_and_conflict(self):
        tid = workflow.detect_change_discrepancy(
            self.conn, "甲公司", "20", {"tyc": 1, "aiqicha": 0, "rmfygg": 0},
            run_id="r1", day="2026-12-29",
        )
        self.assertTrue(tid)
        t = workflow.get_task(self.conn, tid)
        self.assertEqual(t["reason"], "cross_discrepancy")
        self.assertEqual(t["detail"]["up_sources"], ["tyc"])
        # 交叉源有变化确认 → 先标记已确认；另一源无变化报不一致 → 降级为冲突待裁决
        workflow.apply_check(self.conn, tid, "tyc", "cross", "confirmed", value="1")
        self.assertEqual(workflow.get_task(self.conn, tid)["status"], "verified")
        st = workflow.apply_check(self.conn, tid, "aiqicha", "cross", "mismatch", value="0")
        self.assertEqual(st, "conflict")
        self.assertEqual(workflow.get_task(self.conn, tid)["status"], "conflict")

    def test_confirmed_check_marks_verified(self):
        tid = workflow.create_task(self.conn, "乙公司", "27", "new_event", day="2026-12-29",
                                   detail={"source": "pccz"})
        st = workflow.apply_check(self.conn, tid, "rmfygg", "cross", "confirmed", value="1",
                                  note="法院公告同案号")
        self.assertEqual(st, "verified")
        t = workflow.get_task(self.conn, tid)
        self.assertTrue(t["resolved_at"])
        self.assertIn("确认", t["resolution"])

    def test_new_events_idempotent_and_supplement_plan(self):
        ev = {"norm_key": "甲公司|pccz|p1", "entity_name": "甲公司", "source": "pccz",
              "title": "破产受理", "occur_date": "2026-12-29", "level": "P0",
              "detail": {"factor_code": "27"}}
        ids1 = workflow.record_new_events(self.conn, [ev], run_id="r1", day="2026-12-29")
        ids2 = workflow.record_new_events(self.conn, [ev], run_id="r2", day="2026-12-29")
        self.assertEqual(ids1, ids2)
        self.assertEqual(len(workflow.list_tasks(self.conn)), 1)
        plan = workflow.supplement_plan(self.conn)
        self.assertIn("rmfygg", plan)
        self.assertIn("tyc_detail", plan)
        self.assertIn("甲公司", plan["rmfygg"]["entities"])
        self.assertEqual(plan["rmfygg"]["factors"]["甲公司"], ["27"])

    def test_resolve_task(self):
        tid = workflow.create_task(self.conn, "丙公司", "11", "daily_change", day="2026-12-29")
        t = workflow.resolve_task(self.conn, tid, "dismissed", resolution="人工核实为口径差异")
        self.assertEqual(t["status"], "dismissed")
        self.assertTrue(t["resolved_at"])

    def test_queue_snapshot(self):
        workflow.record_observation(self.conn, "甲公司", "24", "tyc", 2, day="2026-12-29")
        workflow.record_observation(self.conn, "甲公司", "24", "tyc", 3, day="2026-12-30")
        snap = workflow.queue_snapshot(self.conn, "2026-12-30")
        self.assertEqual(snap["counts"].get("pending"), 1)
        self.assertEqual(snap["reasons"].get("daily_change"), 1)
        self.assertTrue(snap["supplement"])


class TestVerifyDailyScript(unittest.TestCase):
    def test_script_baseline_then_change_and_discrepancy(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("verify_daily", ROOT / "scripts" / "verify_daily.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            raw_p = tmp / "coverage_raw.json"
            def write_raw(tyc, aqc):
                raw_p.write_text(json.dumps({
                    "甲公司": {
                        "tyc": {"counts": {"L20": 1, "L24": tyc}},
                        "aiqicha_details": {"stockFreezeAjax": {"total": aqc}},
                    }
                }, ensure_ascii=False), encoding="utf-8")
            cfg = {
                "db_path": str(tmp / "risk.db"),
                "evidence_dir": str(tmp / "ev"),
                "raw_dir": str(tmp / "raw"),
                "watchlist_path": str(tmp / "entities.json"),
                "sources": {"cdp_url": "http://127.0.0.1:9222"},
                "coverage_raw_path": str(raw_p),
                "snapshots_dir": str(tmp / "snapshots"),
            }
            cfg_p = tmp / "runtime.json"
            cfg_p.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
            mod.ROOT = tmp
            # day1 baseline
            write_raw(1, 2)
            old_argv = sys.argv
            try:
                sys.argv = ["verify_daily.py", "--config", str(cfg_p), "--day", "2026-12-29",
                            "--sources", "tyc,aiqicha_detail", "--cross-sources", "tyc,aiqicha_detail"]
                mod.main()
                # day2: tyc +1, aiqicha_detail 0 → daily_change + discrepancy conflict
                write_raw(2, 2)
                sys.argv = ["verify_daily.py", "--config", str(cfg_p), "--day", "2026-12-30",
                            "--sources", "tyc,aiqicha_detail", "--cross-sources", "tyc,aiqicha_detail"]
                mod.main()
            finally:
                sys.argv = old_argv
            conn = dbm.connect(cfg["db_path"])
            try:
                tasks = workflow.list_tasks(conn)
                reasons = {t["reason"] for t in tasks}
                self.assertIn("daily_change", reasons)
                self.assertIn("cross_discrepancy", reasons)
                disc = [t for t in tasks if t["reason"] == "cross_discrepancy"][0]
                self.assertEqual(disc["status"], "conflict")
                q = json.loads((tmp / "data" / "verification_queue.json").read_text(encoding="utf-8"))
                self.assertTrue(q["pending"])
            finally:
                conn.close()


class TestRunSupplementScript(unittest.TestCase):
    def test_dry_run_and_attempt_marking(self):
        import importlib.util
        from unittest import mock
        spec = importlib.util.spec_from_file_location("run_supplement", ROOT / "scripts" / "run_supplement.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cfg = {
                "db_path": str(tmp / "risk.db"),
                "evidence_dir": str(tmp / "ev"),
                "raw_dir": str(tmp / "raw"),
                "watchlist_path": str(tmp / "entities.json"),
                "sources": {"cdp_url": "http://127.0.0.1:9222"},
            }
            cfg_p = tmp / "runtime.json"
            cfg_p.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
            conn = dbm.connect(cfg["db_path"])
            try:
                workflow.record_observation(conn, "甲公司", "24", "tyc", 2, day="2026-12-29")
                r = workflow.record_observation(conn, "甲公司", "24", "tyc", 3, day="2026-12-30")
                tid = r["task_id"]
                self.assertTrue(tid)
            finally:
                conn.close()
            mod.ROOT = tmp
            # 造一个占位的脚本路径：dry-run 只打印命令不执行
            old_argv = sys.argv
            try:
                sys.argv = ["run_supplement.py", "--config", str(cfg_p), "--day", "2026-12-30",
                            "--dry-run", "--sources", "tyc_detail,manual_gsxt"]
                mod.main()
                # 非 dry-run：mock 子进程成功，应记录 trigger/no_data 尝试且任务仍 pending
                sys.argv = ["run_supplement.py", "--config", str(cfg_p), "--day", "2026-12-30",
                            "--sources", "tyc_detail,manual_gsxt"]
                fake = mock.Mock(returncode=0)
                with mock.patch.object(mod.subprocess, "run", return_value=fake) as mr:
                    mod.main()
                self.assertTrue(mr.called)
            finally:
                sys.argv = old_argv
            conn = dbm.connect(cfg["db_path"])
            try:
                t = workflow.get_task(conn, tid)
                self.assertEqual(t["status"], "pending")
                chk = conn.execute(
                    "SELECT result FROM verification_checks WHERE task_id=? AND source='tyc_detail' AND role='trigger'",
                    (tid,),
                ).fetchone()
                self.assertIsNotNone(chk)
                self.assertEqual(chk[0], "no_data")
            finally:
                conn.close()
            todo = json.loads((tmp / "data" / "manual" / "verification_todo.json").read_text(encoding="utf-8"))
            self.assertIn("manual_gsxt", todo["sources"])
            self.assertIn("甲公司", todo["sources"]["manual_gsxt"]["entities"])


class TestSlotsAndManualIngest(unittest.TestCase):
    def test_ingest_manual_build_row(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("ingest_manual", ROOT / "scripts" / "ingest_manual.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        rec = {"企业名称": "甲公司", "因子编号": "24", "事件日期": "2026-12-29",
               "事件摘要": "新增股权冻结", "案号": "（2026）川01执1号", "来源": "manual_gsxt"}
        row = mod.build_t2_row(rec)
        self.assertIsNotNone(row)
        self.assertEqual(row["事件二级"], "24 股权冻结")
        self.assertEqual(row["事件一级"], ["司法执行"])
        self.assertEqual(row["严重度"], ["P0"])
        self.assertEqual(row["_source"], "manual_gsxt")
        self.assertEqual(row["_result"], "confirmed")
        # 用事件二级名称也能解析
        rec2 = {"企业名称": "甲公司", "事件二级": "27 破产受理重整清算", "日期": "2026-12-29"}
        self.assertEqual(mod.build_t2_row(rec2)["_factor_code"], "27")
        self.assertIsNone(mod.build_t2_row({"企业名称": "甲公司", "因子编号": "99"}))

    def test_run_slot_rotation_and_commands(self):
        import importlib.util
        from types import SimpleNamespace
        spec = importlib.util.spec_from_file_location("run_slot", ROOT / "scripts" / "run_slot.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            mod.ROOT = tmp
            names = [f"公司{i:02d}有限公司" for i in range(31)]
            (tmp / "entities.json").write_text(json.dumps([{"name": n} for n in names], ensure_ascii=False),
                                               encoding="utf-8")
            s = {"watchlist_path": str(tmp / "entities.json")}
            args = SimpleNamespace(config=None, rotate=0)
            cmds1 = mod._slot_commands("tyc-basic", args, s)
            self.assertEqual(cmds1[0][0], "tyc-basic")
            cmd1 = " ".join(cmds1[0][1])
            self.assertIn("--entities", cmd1)
            self.assertIn("公司00", cmd1)
            self.assertNotIn("公司11", cmd1)
            cmds2 = mod._slot_commands("tyc-basic", args, s)
            self.assertIn("公司11", " ".join(cmds2[0][1]))
            # 轮转游标跨天继续
            cmds3 = mod._slot_commands("tyc-basic", args, s)
            self.assertIn("公司22", " ".join(cmds3[0][1]))
            det = mod._slot_commands("tyc-details", args, s)
            det_cmd = " ".join(det[0][1])
            self.assertEqual(det_cmd.count("公司"), 12)  # 6 家公司 × 名称含 2 个“公司”
            dc = [n for n, _ in mod._slot_commands("diff-card", args, s)]
            self.assertEqual(dc, ["daily_diff", "verify_daily", "supplement", "t1_primary", "register_t3", "daily_card"])
            dd_cmd = next(c for n, c in mod._slot_commands("diff-card", args, s) if n == "daily_diff")
            self.assertIn("--no-t3", " ".join(dd_cmd))
            # 新链路开关：开启后 diff-card 不再跑旧脚本，避免重复写 T2/T3
            layered = dict(s, cfg={"layered_registration": True})
            lc = [n for n, _ in mod._slot_commands("diff-card", args, layered)]
            self.assertEqual(lc, ["pipeline", "register-views", "t1_primary", "daily_card"])
            self.assertEqual([n for n, _ in mod._slot_commands("pipeline", args, s)], ["pipeline"])
            self.assertEqual([n for n, _ in mod._slot_commands("register-views", args, s)], ["register-views"])


if __name__ == "__main__":
    unittest.main()
