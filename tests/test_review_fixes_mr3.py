# -*- coding: utf-8 -*-
"""MR !3 评审修改回归测试：
1) Cookie 不被 load_config 当路径拼接、支持从 gitignore 的 secrets.json 加载；
2) feishu.sync_events(only_norm_keys=...) 防历史积压冲刷 T2，registrar 默认只写本轮事件；
3) run_slot 的 aiqicha 槽位走主 Agent 生产流程 cli daily（不写 --no-tables/--no-card）。
"""
from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from src.common import db as dbm  # noqa: E402
from src.common.runtime import load_config  # noqa: E402
from src.subagents.collector.aiqicha_adapter import resolve_cookie_str  # noqa: E402
from src.subagents.collector.base import RawItem  # noqa: E402
from src.subagents.normalizer.events import build_event  # noqa: E402
from src.subagents.notifier import feishu  # noqa: E402
from src.subagents.registrar import agent as registrar_agent  # noqa: E402

import run_slot  # noqa: E402

ENT = {
    "name": "测试主体有限公司", "credit_code": "91510000TEST00001X",
    "category": "测试", "relation": "合作方", "open_status": "存续",
}


def _base_cfg_json(db_path: Path) -> dict:
    return {
        "db_path": str(db_path),
        "evidence_dir": str(db_path.parent / "ev"),
        "raw_dir": str(db_path.parent / "raw"),
        "watchlist_path": str(db_path.parent / "entities.json"),
        "sources": {
            "bankruptcy_db": "data/source/bankruptcy.db",
            "aiqicha_profile": "chrome-profiles/aiqicha",
            "aiqicha_cookie": "ck-in-runtime=1",
        },
        "feishu": {"base_token": "b", "tables": {"t2": "tbl_t2"}},
    }


class TestCookieConfigAndSecrets(unittest.TestCase):
    def test_load_config_preserves_cookie_and_merges_secrets(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cfg_path = tmp / "runtime.json"
            cfg_path.write_text(json.dumps(_base_cfg_json(tmp / "t.db")), encoding="utf-8")
            (tmp / "secrets.json").write_text(
                json.dumps({"aiqicha_cookie": "BAIDUID=abc; BDUSS=secret_ck"}), encoding="utf-8"
            )
            with mock.patch.dict("os.environ", {"RISK_SECRETS_PATH": ""}):
                cfg = load_config(cfg_path)
            ck = cfg["sources"]["aiqicha_cookie"]
            self.assertEqual(ck, "BAIDUID=abc; BDUSS=secret_ck")
            self.assertFalse(ck.startswith(str(ROOT)))
            # 路径类 source 仍正常解析为绝对路径
            self.assertTrue(Path(cfg["sources"]["bankruptcy_db"]).is_absolute())
            self.assertIn("data", cfg["sources"]["bankruptcy_db"])

    def test_load_config_without_secrets_keeps_raw_cookie(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            raw = _base_cfg_json(tmp / "t.db")
            raw["sources"]["aiqicha_cookie"] = "BAIDUID=x; STOKEN=y/z="
            (tmp / "runtime.json").write_text(json.dumps(raw), encoding="utf-8")
            with mock.patch.dict("os.environ", {"RISK_SECRETS_PATH": str(tmp / "nonexist.json")}):
                cfg = load_config(tmp / "runtime.json")
            self.assertEqual(cfg["sources"]["aiqicha_cookie"], "BAIDUID=x; STOKEN=y/z=")

    def test_resolve_cookie_str_guards_against_path_prefix(self):
        cfg = {"sources": {"aiqicha_cookie": "D:\\risk-sentinel\\BAIDUID=keep; BDUSS=v"}}
        self.assertEqual(resolve_cookie_str(cfg), "BAIDUID=keep; BDUSS=v")


class TestSyncEventsOnlyNormKeys(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(dbm.SCHEMA)
        dbm.upsert_entity(self.conn, ENT)
        for sid, title in [("old1", "测试主体有限公司被执行动态"), ("new1", "测试主体有限公司限高动态")]:
            ev = build_event(
                RawItem(source="aiqicha", source_id=sid, title=title, occur_date="2026-12-29",
                        extra={"change_type": "risk_intel", "factor_code": "22" if "限高" in title else "20",
                               "sub_type": "风险动态"}),
                ENT,
            )
            assert ev is not None
            dbm.insert_event(self.conn, ev)
        self.conn.commit()
        self.cfg = {"feishu": {"base_token": "b", "identity": "user", "tables": {"t2": "tbl_t2"}}}

    def tearDown(self):
        self.conn.close()

    def test_empty_only_norm_keys_noop(self):
        with mock.patch.object(feishu, "_run", side_effect=AssertionError("不应调飞书")), \
             mock.patch.object(feishu, "_batch_create") as m_bc:
            res = feishu.sync_events(self.conn, self.cfg, to="t2", only_norm_keys=[])
        self.assertEqual(res["created"], 0)
        m_bc.assert_not_called()

    def test_only_norm_keys_excludes_backlog(self):
        created_recs = []

        def fake_batch(cfg, to, recs):
            created_recs.extend(recs)
            return [f"rec_{i}" for i in range(len(recs))]

        with mock.patch.object(feishu, "fetch_t2_case_index", return_value={}), \
             mock.patch.object(feishu, "_batch_create", side_effect=fake_batch):
            res = feishu.sync_events(self.conn, self.cfg, to="t2",
                                     only_norm_keys=["测试主体有限公司|aiqicha|new1"])
        self.assertEqual(res["created"], 1)
        self.assertEqual(len(created_recs), 1)
        # 历史积压那条仍未被同步进 feishu_sync
        synced = {r[0] for r in self.conn.execute("SELECT norm_key FROM feishu_sync").fetchall()}
        self.assertTrue(any(k.endswith("|new1") for k in synced))
        self.assertFalse(any(k.endswith("|old1") for k in synced))

    def test_registrar_passes_only_round_keys_to_t2(self):
        cfg = {"feishu": {"tables": {"t3": "tbl3"}}, "db_path": ":memory:"}
        evs = [
            {"norm_key": "k_round_1", "entity_name": ENT["name"], "title": "t1", "level": "P2",
             "source": "aiqicha", "detail": {}},
        ]
        # 写入本轮事件与一条历史积压事件 k_backlog
        for k in ("k_round_1", "k_backlog"):
            dbm.insert_event(self.conn, {
                "norm_key": k, "source": "aiqicha", "entity_name": ENT["name"],
                "title": "t", "category": "司法执行", "subcategory": "限制高消费", "level": "P2",
                "occur_date": "2026-12-29", "found_at": "2026-12-29 10:00:00",
                "source_url": "", "case_no": "", "court": "", "amount": None,
                "detail": {},
            })
        self.conn.commit()
        with mock.patch.object(feishu, "sync_events", return_value={"created": 1}) as m_t2, \
             mock.patch.object(feishu, "replace_daily_t3", return_value={"created": 0}), \
             mock.patch.object(feishu, "log_collect", return_value={"created": 0}), \
             mock.patch("src.subagents.notifier.t1.sync_t1", return_value={"updated": 0}):
            registrar_agent.register_events(
                self.conn, cfg, evs, day="2026-12-29", entities=[ENT],
                write_t2=True, write_t3=True, write_t1=True, log_t6=False,
            )
        kw = m_t2.call_args.kwargs
        self.assertEqual(kw.get("only_norm_keys"), ["k_round_1"])


class TestAiqichaSlotMainFlow(unittest.TestCase):
    def test_aiqicha_slot_uses_cli_daily_no_card(self):
        args = SimpleNamespace(config=None, rotate=0)
        cmds = run_slot._slot_commands("aiqicha", args, {"watchlist_path": ""})
        self.assertEqual(len(cmds), 1)
        flat = " ".join(cmds[0][1])
        self.assertIn("-m src.main_agent.cli daily", flat)
        self.assertIn("--sources aiqicha", flat)
        self.assertIn("--no-card", flat)
        self.assertNotIn("--no-tables", flat)
        self.assertNotIn("--dry-run", flat)


if __name__ == "__main__":
    unittest.main()


class TestRound2ReviewBlockers(unittest.TestCase):
    """对应紫怡 17:40 评审 note #59550 的 3 项指定测试 + T1 主源口径测试。"""

    def test_blocker1_0035_never_sends_card(self):
        # 1) cli daily --no-card 透传 publish_card=False；2) run_daily_flow 在 publish_card=False 时绝不发卡但写表
        from src.main_agent import cli, orchestrator
        with mock.patch("sys.argv", ["prog", "daily", "--sources", "aiqicha", "--no-card"]), \
             mock.patch.object(orchestrator, "run_daily_flow", return_value={
                 "run": {"run_id": "r1", "mode": "production", "entities": 1, "total_new": 0, "stats": {}},
                 "register": {"processed": 0, "new_events": 0, "errors": []},
                 "card": None,
             }) as m_flow:
            rc = cli.main()
            self.assertEqual(rc, 0)
            self.assertEqual(m_flow.call_args.kwargs["publish_card"], False)
            self.assertEqual(m_flow.call_args.kwargs["sources"], ["aiqicha"])

        with mock.patch.object(orchestrator, "run", return_value={
            "run_id": "r2", "started_at": "2026-12-30 00:35:00", "events": [], "stats": {},
        }), mock.patch("src.subagents.registrar.agent.register_events", return_value={"ok": True}) as m_reg, \
             mock.patch("src.subagents.output.agent.send_daily_card", side_effect=AssertionError("凌晨不得发卡")) as m_card:
            orchestrator.run_daily_flow(mode="production", sources=["aiqicha"], publish_card=False)
            self.assertEqual(m_reg.call_count, 1)
            self.assertEqual(m_card.call_count, 0)

    def test_blocker2_supplement_results_registered(self):
        import collect_aiqicha_factors as cfa
        import run_supplement as rs

        cmd = rs._cmd_for("aiqicha_detail", ["甲公司"], ["22"], 0.0)
        self.assertIn("--register", cmd)

        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            db_path = tmp / "t.db"
            conn = sqlite3.connect(str(db_path))
            conn.executescript(dbm.SCHEMA)
            conn.executescript(
                "CREATE TABLE IF NOT EXISTS aqc_factor_base (entity_name TEXT, factor_code TEXT, stock_total INTEGER, updated_at TEXT, PRIMARY KEY(entity_name, factor_code));"
                "CREATE TABLE IF NOT EXISTS aqc_snapshot (entity_name TEXT PRIMARY KEY, open_status TEXT, pid TEXT, self_risk INTEGER, union_risk INTEGER);"
            )
            conn.close()
            evs = [{"norm_key": "甲公司|aiqicha|sup1", "entity_name": "甲公司"}]
            fake_ret = {
                "run_id": "run-sup-1", "started_at": "2026-12-30 08:35:00", "ended_at": "2026-12-30 08:36:00",
                "entities": 1, "total_new": 1,
                "stats": {"aiqicha": {"status": "ok", "error": "", "items": 2}},
                "events": evs,
            }
            cfg = {"db_path": str(db_path), "watchlist_path": str(ROOT / "data" / "entities.json"), "feishu": {}}
            with mock.patch.object(cfa, "load_config", return_value=cfg), \
                 mock.patch.object(cfa, "settings", return_value={"raw_path": tmp / "coverage_raw.json"}), \
                 mock.patch.object(cfa.orchestrator, "run", return_value=fake_ret), \
                 mock.patch("src.subagents.registrar.agent.register_events",
                            return_value={"ok": True, "processed": 1, "t2": {"created": 1}}) as m_reg, \
                 mock.patch("src.subagents.notifier.feishu._run", side_effect=AssertionError("不得直调飞书")):
                out = cfa.collect_and_export(entity_names=["甲公司"], handoff_dir=tmp / "handoff", register=True)
            self.assertEqual(m_reg.call_count, 1)
            self.assertEqual(m_reg.call_args.args[2], evs, "补采新事件须直接传给 registrar 登记")
            self.assertEqual(m_reg.call_args.kwargs["write_t1"], False)
            self.assertTrue(out["feishu_written"])
            self.assertIsNotNone(out["registrar_result"])
            # 次要项：handoff 瘦身，不含完整 events，仅保留 new_norm_keys + factor_totals + 摘要
            self.assertNotIn("events", out)
            self.assertIn("new_norm_keys", out)
            saved = json.loads(next((tmp / "handoff").glob("*.json")).read_text(encoding="utf-8"))
            self.assertNotIn("events", saved)
            self.assertEqual(saved["new_norm_keys"], ["甲公司|aiqicha|sup1"])

    def test_blocker3_t3_not_overwritten_by_daily_diff(self):
        import daily_diff as dd
        from datetime import date, timedelta
        day = date.today().isoformat()
        prev_day = (date.today() - timedelta(days=1)).isoformat()
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            raw_path = tmp / "coverage_raw.json"
            snap_dir = tmp / "snapshots"
            snap_dir.mkdir()
            # 造一份昨日基线快照与今日 coverage_raw（开庭从 10 变 12，触发 diff）
            prev_st = {ENT["name"]: {"counts": {"L18": 10}, "shareholders": {}, "status": "存续"}}
            cur_raw = {ENT["name"]: {"tyc": {"counts": {"L18": 12}}, "aiqicha": {"status": "存续"}}}
            (snap_dir / f"{prev_day}.json").write_text(json.dumps(prev_st, ensure_ascii=False), encoding="utf-8")
            raw_path.write_text(json.dumps(cur_raw, ensure_ascii=False), encoding="utf-8")

            # 1) daily_diff --no-t3 绝不写飞书 T3，只落 today_count_diff.json 与当日 snapshot
            fake_s = {"identity": "user", "raw_path": raw_path, "snap_dir": snap_dir,
                      "cfg": {"feishu": {"base_token": "b", "tables": {"t3": "tbl3"}}},
                      "base_token": "b", "tables": {"t3": "tbl3"}}
            with mock.patch.object(dd, "settings", return_value=fake_s), \
                 mock.patch.object(dd, "require_base_token", return_value="b"), \
                 mock.patch.object(dd, "require_table", return_value="tbl3"), \
                 mock.patch("sys.argv", ["daily_diff.py", "--no-t3"]), \
                 mock.patch.object(dd, "lark", side_effect=AssertionError("daily_diff 不得写飞书 T3")):
                dd.main()

            diff_data = json.loads((tmp / "today_count_diff.json").read_text(encoding="utf-8"))
            self.assertEqual(diff_data["day"], day)
            self.assertTrue(diff_data["items"], "应产出 L18 计数 diff 条目")

            # 2) registrar 重建当日 T3：同时保留本地爱企查明细事件与计数 diff，且每公司一行
            conn = sqlite3.connect(":memory:")
            conn.row_factory = sqlite3.Row
            conn.executescript(dbm.SCHEMA)
            dbm.upsert_entity(conn, ENT)
            ev = build_event(
                RawItem(source="aiqicha", source_id="zt22", title=f"{ENT['name']}新增终本案件",
                        occur_date=day, extra={"change_type": "risk_intel", "factor_code": "23", "sub_type": "风险动态"}),
                ENT,
            )
            self.assertIsNotNone(ev)
            dbm.insert_event(conn, ev)
            # 手动固定 found_at 为指定 day 以便 _today_events 命中
            conn.execute("UPDATE events SET found_at=?", (day + " 01:00:00",))
            conn.commit()
            cfg = {"db_path": ":memory:", "raw_dir": str(tmp / "raw"), "feishu": {"base_token": "b", "tables": {"t3": "tbl3"}}}
            captured = []

            def fake_create(c, key, recs):
                captured.extend(recs)
                return [f"id{i}" for i in range(len(recs))]

            with mock.patch.object(feishu, "_run", return_value={"data": {"fields": ["日期"], "data": [], "record_id_list": []}}), \
                 mock.patch.object(feishu, "_batch_create", side_effect=fake_create):
                res = registrar_agent.register_events(
                    conn, cfg, [], day=day, entities=[ENT],
                    write_t2=False, write_t3=True, write_t1=False, log_t6=False,
                )
            self.assertTrue(res["ok"], res.get("errors"))
            mine = [r for r in captured if r.get("企业名称") == ENT["name"]]
            self.assertEqual(len(mine), 2, "同一公司按因子拆行：18 计数增量 + 23 明细事件")
            by_code = {r.get("因子编号"): r for r in mine}
            self.assertIn("18", by_code)
            self.assertIn("23", by_code)
            self.assertEqual(by_code["18"]["今日状态"], ["有新增"])
            self.assertIn("12", by_code["18"]["事件摘要"])
            self.assertTrue("终本" in by_code["23"]["事件摘要"], by_code["23"])

    def test_t1_primary_counts_override_not_cross_max(self):
        from src.subagents.notifier import t1 as t1_mod
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        conn.executescript(dbm.SCHEMA)
        dbm.upsert_entity(conn, ENT)
        # 放入一条爱企查 24 股权冻结的交叉源存量 aqc_factor_base（primary 为 tyc，不得 max 覆盖）
        conn.execute(
            "CREATE TABLE IF NOT EXISTS aqc_factor_base (entity_name TEXT, factor_code TEXT, stock_total INTEGER, updated_at TEXT, PRIMARY KEY(entity_name, factor_code))"
        )
        conn.execute("INSERT INTO aqc_factor_base VALUES (?,?,?,?)", (ENT["name"], "24", 99, "2026-12-30"))
        conn.commit()
        f24 = t1_mod.FACTORS["24"].name
        records = [{"record_id": "rec1", "fields": {"企业名称": ENT["name"], "统一社会信用代码": ENT["credit_code"], f24: 5}}]
        # primary_counts 传 tyc 主源 L24=7：应按主源 7 覆盖，而不是 max(5,99)=99
        updates, _, _, _ = t1_mod.plan_t1_updates(
            conn, records, mode="accumulate", sources=["aiqicha"],
            respect_primary=True, cfg={"routing": {}}, primary_counts={ENT["name"]: {"24": 7}},
        )
        self.assertEqual(updates["rec1"][f24], 7)
        # tyc 未抓到该键时（primary_counts 空）：保持原值 5，不被爱企查 99 覆盖也不被 0 清空
        updates2, _, _, _ = t1_mod.plan_t1_updates(
            conn, records, mode="accumulate", sources=["aiqicha"],
            respect_primary=True, cfg={"routing": {}}, primary_counts={},
        )
        self.assertNotIn(f24, updates2.get("rec1", {}), "主源未抓到 24 时不得被爱企查 99 覆盖也不清 0")
        conn.close()

    def test_tyc_pat_excludes_amounts_and_history(self):
        sys.path.insert(0, str(ROOT / "scripts"))
        from collect_commercial import TYC_PAT, parse
        out = parse("司法拍卖 1930 万元 开庭公告 48条 立案信息 12 历史开庭公告 99条 司法拍卖 3", TYC_PAT)
        self.assertEqual(out.get("L25"), 3)
        self.assertEqual(out.get("L18"), 48)
        self.assertEqual(out.get("L17"), 12)

    def test_handoff_slim_and_secrets_relative_root(self):
        # secrets_path 相对路径按 REPO_ROOT 解析
        import src.common.runtime as rt_mod
        with tempfile.TemporaryDirectory(dir=str(ROOT)) as td:
            tmp = Path(td)
            rel_secrets = str(tmp.relative_to(ROOT) / "my_sec.json")
            (ROOT / rel_secrets).write_text(json.dumps({"aiqicha_cookie": "BAIDUID=rel_test"}), encoding="utf-8")
            cfg_json = tmp / "rt.json"
            cfg_json.write_text(json.dumps(_base_cfg_json(tmp / "x.db")), encoding="utf-8")
            try:
                cfg = load_config(cfg_json)
                # cfg 未写 secrets_path 时默认同目录 secrets.json（不存在则保留 runtime 值）
                self.assertEqual(cfg["sources"]["aiqicha_cookie"], "ck-in-runtime=1")
                raw_cfg = json.loads(cfg_json.read_text(encoding="utf-8"))
                raw_cfg["secrets_path"] = rel_secrets
                cfg_json.write_text(json.dumps(raw_cfg), encoding="utf-8")
                with mock.patch.dict("os.environ", {"RISK_SECRETS_PATH": ""}):
                    cfg2 = load_config(cfg_json)
                self.assertEqual(cfg2["sources"]["aiqicha_cookie"], "BAIDUID=rel_test")
            finally:
                (ROOT / rel_secrets).unlink(missing_ok=True)
