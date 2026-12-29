# -*- coding: utf-8 -*-
"""scripts 去硬编码与统一配置读取的回归测试。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import common_cfg  # noqa: E402
from src.common.runtime import load_config  # noqa: E402


class TestScriptsHardcodingFree(unittest.TestCase):
    def test_scripts_have_no_hardcoded_table_ids(self):
        import re
        pat = re.compile(r'tbl[a-zA-Z0-9]{12,}')
        for p in (ROOT / "scripts").glob("*"):
            if p.suffix in (".py", ".bat"):
                self.assertIsNone(pat.search(p.read_text(encoding="utf-8")), f"hardcoded tbl id in {p}")

    def test_run_sentinel_bat_has_no_fixed_drive_or_work_file(self):
        txt = (ROOT / "scripts" / "run_sentinel_collectors.bat").read_text(encoding="utf-8")
        self.assertNotIn("E:\\", txt)
        self.assertNotIn("work_file", txt.lower())

    def test_require_table_raises_when_missing(self):
        s = {"tables": {"t1": "tblConfigured"}}
        self.assertEqual(common_cfg.require_table(s, "t1"), "tblConfigured")
        with self.assertRaises(SystemExit):
            common_cfg.require_table(s, "t9")

    def test_settings_reads_runtime_tables_and_cdp(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "runtime.json"
            p.write_text(json.dumps({
                "db_path": "data/x.db", "evidence_dir": "data/ev", "raw_dir": "data/raw",
                "watchlist_path": "data/entities.json",
                "sources": {"cdp_url": "http://10.0.0.5:9333", "rel_db": "data/a.db"},
                "feishu": {
                    "base_token": "BT", "base_url": "https://tenantX.feishu.cn/base/BT",
                    "identity": "bot", "tables": {"t3": "tblT3x"},
                },
            }), encoding="utf-8")
            with mock.patch.dict("os.environ", {"RISK_BASE_TOKEN": "", "RISK_CDP_URL": ""}, clear=False):
                s = common_cfg.settings(p)
            self.assertEqual(s["cdp_url"], "http://10.0.0.5:9333")
            self.assertEqual(s["base_token"], "BT")
            self.assertEqual(s["identity"], "bot")
            self.assertEqual(common_cfg.require_table(s, "t3"), "tblT3x")
            self.assertEqual(common_cfg.base_url_for(s, "BT_NEW"), "https://tenantX.feishu.cn/base/BT_NEW")
            self.assertTrue(str(s["raw_path"]).endswith("coverage_raw.json"))

    def test_runtime_preserves_url_in_sources(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "c.json"
            p.write_text(json.dumps({
                "db_path": "data/x.db", "evidence_dir": "data/ev", "raw_dir": "data/raw",
                "watchlist_path": "data/e.json",
                "sources": {"cdp_url": "http://127.0.0.1:9222", "empty": ""},
            }), encoding="utf-8")
            cfg = load_config(str(p))
            self.assertEqual(cfg["sources"]["cdp_url"], "http://127.0.0.1:9222")
            self.assertEqual(cfg["sources"]["empty"], "")


if __name__ == "__main__":
    unittest.main()
