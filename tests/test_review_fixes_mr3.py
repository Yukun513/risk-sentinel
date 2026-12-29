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
    def test_aiqicha_slot_uses_cli_daily(self):
        args = SimpleNamespace(config=None, rotate=0)
        cmds = run_slot._slot_commands("aiqicha", args, {"watchlist_path": ""})
        self.assertEqual(len(cmds), 1)
        flat = " ".join(cmds[0][1])
        self.assertIn("-m src.main_agent.cli daily", flat)
        self.assertIn("--sources aiqicha", flat)
        self.assertNotIn("--no-tables", flat)
        self.assertNotIn("--no-card", flat)
        self.assertNotIn("--dry-run", flat)


if __name__ == "__main__":
    unittest.main()
