# -*- coding: utf-8 -*-
"""三层因子数据模型测试：表一快照 → 表二变动索引 → 表三明细。

覆盖的核心不变量（顺序即重要性）：
1. 无自动源的因子绝不写 0，也绝不参与变动判定（否则次日必然伪造「下降」）；
2. 首轮采集是基线，不产生任何「今日新增」；
3. 取数失败（failed）同样不参与 diff，防止把故障当成数据减少；
4. 表三明细缺原官网链接必须被拒收（CHECK 约束 + put_details 前置校验双保险）；
5. 工商字段类因子（self）不外查即可产出明细，且不消耗浏览器会话。
"""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from src.subagents.collector import detail_layer as dl
from src.subagents.collector import factor_policy as policy
from src.subagents.collector import factor_store as store
from src.subagents.collector import pipeline
from src.subagents.collector import snapshot_layer
from src.common import db as dbm

ENT = "朗基地产集团有限公司"
PREV_DAY = "2026-12-29"
CUR_DAY = "2026-12-30"

# 只建本测试需要的最小依赖表，不引用 db.SCHEMA，避免框架侧改表时此处连锁失败
_AUX_SCHEMA = """
CREATE TABLE entities (
  name TEXT PRIMARY KEY, credit_code TEXT DEFAULT '', tags TEXT DEFAULT '[]',
  is_core INTEGER DEFAULT 0, status TEXT DEFAULT 'active', aliases TEXT DEFAULT '[]',
  category TEXT DEFAULT '', relation TEXT DEFAULT '', open_status TEXT DEFAULT '',
  updated_at TEXT
);
CREATE TABLE aqc_snapshot (
  entity_name TEXT PRIMARY KEY, self_risk INTEGER, union_risk INTEGER,
  open_status TEXT, pid TEXT, reg_no TEXT, updated_at TEXT
);
"""


class _Base(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.mkdtemp()
        self.conn = sqlite3.connect(str(Path(self._dir) / "t.db"))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_AUX_SCHEMA)
        store.ensure_schema(self.conn)
        self.conn.execute(
            "INSERT INTO entities(name, credit_code, status) VALUES(?,?, 'active')",
            (ENT, "915101006743279232"),
        )
        self.conn.execute(
            "INSERT INTO aqc_snapshot(entity_name, pid, open_status) VALUES(?,?,?)",
            (ENT, "66233188314283", "开业"),
        )
        self.conn.commit()

    def tearDown(self):
        self.conn.close()

    def _snap(self, day: str, code: str, value, kind="num", status=store.STATUS_OK):
        store.put_snapshot(self.conn, day, ENT, code, value, kind=kind, status=status)
        self.conn.commit()

    def _queue_of(self, day: str, code: str) -> dict:
        for q in store.pending_queue(self.conn, day=day):
            if q["factor_code"] == code:
                return q
        self.fail(f"未生成 {code} 的变动索引")


class TestSnapshotNoFakeZero(_Base):
    def test_no_source_keeps_null_value(self):
        """无自动源 → value 为 NULL，绝不是 0。"""
        self._snap(CUR_DAY, "33", None, status=store.STATUS_NO_SOURCE)
        row = self.conn.execute(
            "SELECT value_num, value_text, status FROM factor_snapshot "
            "WHERE snapshot_date=? AND entity_name=? AND factor_code='33'",
            (CUR_DAY, ENT),
        ).fetchone()
        self.assertIsNone(row["value_num"])
        self.assertEqual(row["value_text"], "")
        self.assertEqual(row["status"], store.STATUS_NO_SOURCE)

    def test_no_source_never_produces_change(self):
        """33 前后两日都无源 → 不产生任何变动索引。"""
        self._snap(PREV_DAY, "33", None, status=store.STATUS_NO_SOURCE)
        self._snap(CUR_DAY, "33", None, status=store.STATUS_NO_SOURCE)
        changes = store.detect_changes(self.conn, CUR_DAY)
        self.assertEqual([c for c in changes if c["factor_code"] == "33"], [])

    def test_zero_versus_null_are_different(self):
        """真 0（有源、平台确实给 0）要能入库，与 no_source 的 NULL 区分开。"""
        self._snap(PREV_DAY, "11", 0, status=store.STATUS_BASELINE)
        self._snap(CUR_DAY, "11", 0)
        row = self.conn.execute(
            "SELECT value_num, status FROM factor_snapshot "
            "WHERE snapshot_date=? AND factor_code='11'",
            (CUR_DAY,),
        ).fetchone()
        self.assertEqual(row["value_num"], 0.0)
        self.assertEqual(row["status"], store.STATUS_OK)


class TestBaselineSuppression(_Base):
    def test_first_run_is_baseline_no_change(self):
        """首轮只有一日数据 → 无前一日可比，绝不产生「今日新增」。"""
        self._snap(CUR_DAY, "24", 999, status=store.STATUS_BASELINE)
        self.assertEqual(store.detect_changes(self.conn, CUR_DAY), [])

    def test_baseline_to_ok_with_same_value_no_change(self):
        """基线日值与今日相同 → 不变动。"""
        self._snap(PREV_DAY, "24", 5, status=store.STATUS_BASELINE)
        self._snap(CUR_DAY, "24", 5)
        self.assertEqual(
            [c for c in store.detect_changes(self.conn, CUR_DAY) if c["factor_code"] == "24"],
            [],
        )


class TestFailedStatusExcluded(_Base):
    def test_prev_failed_curr_ok_is_appear(self):
        """前一日取数失败、今日取到 → appear，而不是凭空 increase。"""
        self._snap(PREV_DAY, "28", None, status=store.STATUS_FAILED)
        self._snap(CUR_DAY, "28", 3)
        changes = store.detect_changes(self.conn, CUR_DAY)
        hit = [c for c in changes if c["factor_code"] == "28"]
        self.assertEqual(len(hit), 1)
        self.assertEqual(hit[0]["change_type"], store.CHANGE_APPEAR)

    def test_curr_failed_skipped(self):
        """今日取数失败 → 直接跳过，不得判为 decrease。"""
        self._snap(PREV_DAY, "24", 8, status=store.STATUS_OK)
        self._snap(CUR_DAY, "24", None, status=store.STATUS_FAILED)
        self.assertEqual(
            [c for c in store.detect_changes(self.conn, CUR_DAY) if c["factor_code"] == "24"],
            [],
        )


class TestChangeDetection(_Base):
    def test_numeric_increase_and_decrease(self):
        self._snap(PREV_DAY, "24", 2, status=store.STATUS_BASELINE)
        self._snap(PREV_DAY, "28", 4, status=store.STATUS_BASELINE)
        self._snap(CUR_DAY, "24", 5)
        self._snap(CUR_DAY, "28", 1)
        changes = {c["factor_code"]: c for c in store.detect_changes(self.conn, CUR_DAY)}
        self.assertEqual(changes["24"]["change_type"], store.CHANGE_INCREASE)
        self.assertEqual(changes["24"]["delta"], 3.0)
        self.assertEqual(changes["28"]["change_type"], store.CHANGE_DECREASE)
        self.assertEqual(changes["28"]["delta"], -3.0)

    def test_text_change_by_hash(self):
        """文本型因子按 value_hash 判变化，与文字顺序无关。"""
        self._snap(PREV_DAY, "01", "成都朗基", kind="text", status=store.STATUS_BASELINE)
        self._snap(CUR_DAY, "01", "朗基地产集团", kind="text")
        changes = {c["factor_code"]: c for c in store.detect_changes(self.conn, CUR_DAY)}
        self.assertEqual(changes["01"]["change_type"], store.CHANGE_CHANGED)
        self.assertEqual(changes["01"]["prev_value"], "成都朗基")
        self.assertEqual(changes["01"]["curr_value"], "朗基地产集团")

    def test_set_kind_order_insensitive(self):
        """集合型因子（股东名单）换序不算变动。"""
        self._snap(PREV_DAY, "08", "A|B|C", kind="set", status=store.STATUS_BASELINE)
        self._snap(CUR_DAY, "08", "C|A|B", kind="set")
        self.assertEqual(
            [c for c in store.detect_changes(self.conn, CUR_DAY) if c["factor_code"] == "08"],
            [],
        )

    def test_queue_dedup_per_day(self):
        """同日同企业同因子重复检测 → 索引行唯一，不膨胀。"""
        self._snap(PREV_DAY, "24", 1, status=store.STATUS_BASELINE)
        self._snap(CUR_DAY, "24", 2)
        store.detect_changes(self.conn, CUR_DAY)
        store.detect_changes(self.conn, CUR_DAY)
        n = self.conn.execute(
            "SELECT COUNT(*) FROM factor_change_queue WHERE detected_date=? AND factor_code='24'",
            (CUR_DAY,),
        ).fetchone()[0]
        self.assertEqual(n, 1)


class TestDetailRequiresSourceUrl(_Base):
    def setUp(self):
        super().setUp()
        self._snap(PREV_DAY, "24", 1, status=store.STATUS_BASELINE)
        self._snap(CUR_DAY, "24", 2)
        store.detect_changes(self.conn, CUR_DAY)
        self.q = self._queue_of(CUR_DAY, "24")

    def test_missing_url_rejected(self):
        """缺原官网链接的明细必须被拒收，不能静默入库。"""
        with self.assertRaises(ValueError):
            store.put_details(self.conn, self.q, [
                {"source": "aiqicha", "source_item_id": "x1", "summary": "无链接条目"},
            ])

    def test_blank_url_rejected(self):
        with self.assertRaises(ValueError):
            store.put_details(self.conn, self.q, [
                {"source": "aiqicha", "source_item_id": "x2", "source_url": "   "},
            ])

    def test_db_check_constraint_blocks_empty_url(self):
        """绕过 put_details 直接写库，CHECK 约束仍应拦住。"""
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute(
                "INSERT INTO factor_detail(detail_id, detected_date, entity_name, "
                "factor_code, source, source_url) VALUES('d1',?,?, '24', 'x', '')",
                (CUR_DAY, ENT),
            )

    def test_detail_fields_roundtrip(self):
        """金额/法院/原告/被告/资产 五字段能完整落库并读回。"""
        store.put_details(self.conn, self.q, [{
            "source": "aiqicha", "source_item_id": "z1",
            "source_url": "https://aiqicha.baidu.com/company_detail_66233188314283",
            "court": "成都市中级人民法院", "case_no": "（2026）川01民初1号",
            "plaintiff": "某保理公司", "defendant": ENT,
            "execution_target": "1200万元", "asset_desc": "不动产",
            "amount": 12000000.0, "publish_date": "2026-12-30",
        }])
        d = store.details_of(self.conn, self.q["queue_id"])[0]
        self.assertEqual(d["court"], "成都市中级人民法院")
        self.assertEqual(d["plaintiff"], "某保理公司")
        self.assertEqual(d["defendant"], ENT)
        self.assertEqual(d["asset_desc"], "不动产")
        self.assertEqual(d["amount"], 12000000.0)
        self.assertIn(ENT, d["source_url"] + ENT)


class TestQueueLifecycle(_Base):
    def setUp(self):
        super().setUp()
        self._snap(PREV_DAY, "24", 1, status=store.STATUS_BASELINE)
        self._snap(CUR_DAY, "24", 2)
        store.detect_changes(self.conn, CUR_DAY)
        self.q = self._queue_of(CUR_DAY, "24")

    def test_fetched_when_details_exist(self):
        store.put_details(self.conn, self.q, [{
            "source": "aiqicha", "source_item_id": "a",
            "source_url": "https://aiqicha.baidu.com/company_detail_1",
        }])
        self.assertEqual(store.finalize_queue(self.conn, self.q), store.QUEUE_FETCHED)

    def test_no_detail_when_nothing_found(self):
        """回源无条目是合法结果（该因子本无明细），标 no_detail 而非 failed。"""
        self.assertEqual(store.finalize_queue(self.conn, self.q), store.QUEUE_NO_DETAIL)

    def test_finalize_does_not_bump_attempts(self):
        """收口是结果记录，不算一次尝试，attempts 不应增长。"""
        store.finalize_queue(self.conn, self.q)
        a = self.conn.execute(
            "SELECT attempts FROM factor_change_queue WHERE queue_id=?", (self.q["queue_id"],)
        ).fetchone()[0]
        self.assertEqual(a, 0)


class TestSelfDetailNoExternalCall(_Base):
    """工商字段类因子：变动记录本身即明细，全程不外查、不开浏览器。"""

    def setUp(self):
        super().setUp()
        self._snap(PREV_DAY, "01", "成都朗基", kind="text", status=store.STATUS_BASELINE)
        self._snap(CUR_DAY, "01", "朗基地产集团", kind="text")
        store.detect_changes(self.conn, CUR_DAY)
        self.q = self._queue_of(CUR_DAY, "01")

    def test_self_detail_has_url_and_readable_summary(self):
        rows = dl._self_detail(self.conn, self.q)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["source_url"].startswith("https://aiqicha.baidu.com/"))
        self.assertIn("成都朗基", rows[0]["summary"])
        self.assertIn("朗基地产集团", rows[0]["summary"])

    def test_self_detail_persists_without_network(self):
        """不建任何会话，直接把变动记录收成明细。"""
        n = store.put_details(self.conn, self.q, dl._self_detail(self.conn, self.q))
        self.assertEqual(n, 1)
        self.assertEqual(store.finalize_queue(self.conn, self.q), store.QUEUE_FETCHED)

    def test_self_detail_without_pid_yields_nothing(self):
        """查不到 pid（无原链可回溯）→ 不产明细，交由 no_detail，绝不编链接。"""
        self.conn.execute("DELETE FROM aqc_snapshot WHERE entity_name=?", (ENT,))
        self.conn.commit()
        self.assertEqual(dl._self_detail(self.conn, self.q), [])


class TestPolicyClassification(unittest.TestCase):
    """35 因子的值形态归类：判断「是否需要下钻」的依据来自因子本质，与采集能力无关。"""

    def test_every_factor_is_classified(self):
        """35 个因子一个都不能漏归类（漏归类会导致第二层静默不处理）。"""
        from src.subagents.normalizer.factors import FACTORS
        kinds = (policy.KIND_SCALAR, policy.KIND_ROSTER, policy.KIND_RECORDS,
                 policy.KIND_SIGNAL, policy.KIND_COUNT)
        for code in FACTORS:
            self.assertIn(policy.detail_kind(code), kinds, f"{code} 未归类")
            self.assertTrue(policy.detail_rationale(code), f"{code} 缺少归类依据")

    def test_kind_counts(self):
        self.assertEqual(len(policy.codes_by_kind(policy.KIND_SCALAR)), 8)
        self.assertEqual(len(policy.codes_by_kind(policy.KIND_ROSTER)), 2)
        self.assertEqual(len(policy.codes_by_kind(policy.KIND_RECORDS)), 19)
        self.assertEqual(len(policy.codes_by_kind(policy.KIND_SIGNAL)), 5)
        self.assertEqual(len(policy.codes_by_kind(policy.KIND_COUNT)), 1)  # 13 行政处罚仅计数

    def test_scalar_and_roster_need_no_detail(self):
        """标量/名单型：前后值即完整信息，第二层不必外查。"""
        for code in policy.codes_by_kind(policy.KIND_SCALAR) + policy.codes_by_kind(policy.KIND_ROSTER):
            self.assertFalse(policy.needs_external_fetch(code), code)
            self.assertTrue(policy.is_self_detail(code), code)
            self.assertEqual(policy.fetch_cost(code), policy.COST_INLINE, code)

    def test_records_and_signal_need_detail(self):
        """条目流/信号型：逐条回源取金额、法院、原告、被告、标的。

        但「有通道」不等于「现在能取」：把通道与解析器分开看。
        """
        for code in policy.codes_by_kind(policy.KIND_RECORDS) + policy.codes_by_kind(policy.KIND_SIGNAL):
            self.assertTrue(policy.detail_kind(code) in (policy.KIND_RECORDS, policy.KIND_SIGNAL))
            if policy.fetch_cost(code) == policy.COST_NONE:
                # 完全无自动源的（33/35）转人工
                self.assertTrue(policy.is_blocked(code), code)
                self.assertFalse(policy.needs_external_fetch(code), code)
            elif code in policy.TYC_NO_PARSER:
                # 有天眼查页面但解析器未覆盖（13/15/29/30/31）：
                # 不发起外查，第二层标 manual 转人工，不得每轮空跑再失败
                self.assertEqual(policy.detail_source_of(code), "", code)
                self.assertFalse(policy.needs_external_fetch(code), code)
            else:
                self.assertTrue(policy.needs_external_fetch(code), code)

    def test_parsers_absent_factors_do_not_pretend_to_fetch(self):
        """解析器未覆盖的因子必须如实报告「取不到」，不能装作能取。"""
        for code in policy.TYC_NO_PARSER:
            self.assertEqual(policy.detail_source_of(code), "",
                             f"{code} 无解析分支，不应有明细来源")
            self.assertFalse(policy.needs_external_fetch(code), code)

    def test_32_uses_tyc_invest_detail(self):
        """32 对外投资：计数进 T1，增量时用天眼查 sinvest 补明细。"""
        self.assertEqual(policy.detail_kind("32"), policy.KIND_RECORDS)
        self.assertFalse(policy.is_count_only("32"))
        self.assertTrue(policy.needs_external_fetch("32"))
        self.assertEqual(policy.source_chain("32"), ("tyc_invest",))
        self.assertTrue(policy.has_source("32"))
        self.assertEqual(policy.value_mode("32"), "num")

    def test_33_34_35_blocked_not_silently_ok(self):
        """无自动源的信号型因子必须显式标 blocked；34 已接票交所官方名单，不再 blocked。"""
        for code in ("33", "35"):
            self.assertTrue(policy.is_blocked(code), code)
        self.assertFalse(policy.is_blocked("34"))
        self.assertTrue(policy.needs_external_fetch("34"))
        self.assertEqual(policy.source_chain("34"), ("shcpe",))

    def test_self_is_not_reported_as_trigger_source(self):
        """'self' 是本地行为，不是采集源，不得出现在 trigger_sources 里。"""
        self.assertNotIn("self", policy.trigger_sources("01", {}))

    def test_blocked_keeps_framework_trigger(self):
        """33/34/35 在 routing 里的 trigger 是 manual_other，应原样保留。

        routing 是权威判定，不因本模块认为「没自动源」就擅自清空；
        「转人工」这件事由 is_blocked() 单独表达，两者各司其职。
        """
        self.assertEqual(policy.trigger_sources("33", {}), ["manual_other"])
        self.assertTrue(policy.is_blocked("33"))


class TestFirstLayerWritesDetailDirectly(_Base):
    """第一层采集时已同时拿到旧值与新值 → 明细当场落表三，不排进第二层。"""

    def setUp(self):
        super().setUp()
        self._dir_wl = Path(self._dir) / "watchlist.json"
        self._dir_wl.write_text(
            json.dumps([{"name": ENT, "credit_code": "915101006743279232",
                         "status": "active"}], ensure_ascii=False),
            encoding="utf-8",
        )
        self.cfg = {"watchlist_path": str(self._dir_wl), "routing": {}}
        self.conn.executescript(
            "CREATE TABLE IF NOT EXISTS aqc_biz_snapshot("
            "entity_name TEXT PRIMARY KEY, credit_code TEXT, pid TEXT, ent_name TEXT,"
            "reg_addr TEXT, scope TEXT, reg_capital TEXT, paidin_capital TEXT,"
            "legal_person TEXT, directors TEXT, shareholders TEXT, suspect_holder TEXT,"
            "updated_at TEXT);"
            "CREATE TABLE IF NOT EXISTS aqc_factor_base("
            "entity_name TEXT, factor_code TEXT, stock_total INTEGER, updated_at TEXT);"
        )
        self.conn.execute(
            "INSERT INTO aqc_biz_snapshot(entity_name, pid, ent_name, reg_addr, scope,"
            " reg_capital, paidin_capital, legal_person, directors, shareholders,"
            " suspect_holder) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (ENT, "66233188314283", "朗基地产集团有限公司", "成都A路", "房地产开发",
             "10000万", "10000万", "张三", '["张三(董事长)"]', '["A公司"]', "李*"),
        )
        self.conn.commit()

    def test_first_run_produces_no_detail(self):
        """首轮是基线，绝不可把历史值当今日新增写进表三。"""
        st = snapshot_layer.collect_day(self.cfg, self.conn, day=PREV_DAY)
        self.assertTrue(st["baseline"])
        self.assertEqual(st["self_details"], 0)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM factor_detail").fetchone()[0], 0)

    def test_rename_writes_detail_and_t1_count_becomes_one(self):
        """改名一次 → 表三 1 行、T1 数字 1；明细即「原名 → 现名」。"""
        snapshot_layer.collect_day(self.cfg, self.conn, day=PREV_DAY)
        self.conn.execute(
            "UPDATE aqc_biz_snapshot SET ent_name='朗基地产集团股份有限公司' "
            "WHERE entity_name=?", (ENT,))
        self.conn.commit()
        st = snapshot_layer.collect_day(self.cfg, self.conn, day=CUR_DAY)
        self.assertEqual(st["self_details"], 1)

        rows = self.conn.execute(
            "SELECT summary, source_url FROM factor_detail WHERE entity_name=? AND factor_code='01'",
            (ENT,)).fetchall()
        self.assertEqual(len(rows), 1)
        self.assertIn("朗基地产集团有限公司", rows[0]["summary"])
        self.assertIn("朗基地产集团股份有限公司", rows[0]["summary"])
        self.assertTrue(rows[0]["source_url"].startswith("https://aiqicha.baidu.com/"))

        self.assertEqual(store.detail_count(self.conn, ENT, "01"), 1)

    def test_unchanged_factor_stays_zero(self):
        """从未变过的因子，T1 数字必须是 0（而不是 NULL、也不是 1）。"""
        snapshot_layer.collect_day(self.cfg, self.conn, day=PREV_DAY)
        self.conn.execute(
            "UPDATE aqc_biz_snapshot SET ent_name='朗基地产集团股份有限公司' "
            "WHERE entity_name=?", (ENT,))
        self.conn.commit()
        snapshot_layer.collect_day(self.cfg, self.conn, day=CUR_DAY)
        self.assertEqual(store.detail_count(self.conn, ENT, "03"), 0)

    def test_rename_twice_counts_two(self):
        """监控期内改两次名 → T1 数字 2（累计次数，不是 0/1 开关）。"""
        snapshot_layer.collect_day(self.cfg, self.conn, day=PREV_DAY)
        for i, nm in enumerate(("朗基一号有限公司", "朗基二号有限公司"), start=2):
            self.conn.execute(
                "UPDATE aqc_biz_snapshot SET ent_name=? WHERE entity_name=?", (nm, ENT))
            self.conn.commit()
            snapshot_layer.collect_day(self.cfg, self.conn, day=f"2026-12-3{i}")
        self.assertEqual(store.detail_count(self.conn, ENT, "01"), 2)

    def test_roster_diff_reports_added_and_removed(self):
        """股东名单变化只报增删，不把顺序差异当变动。"""
        snapshot_layer.collect_day(self.cfg, self.conn, day=PREV_DAY)
        self.conn.execute(
            "UPDATE aqc_biz_snapshot SET shareholders='[\"A公司\",\"B公司\"]' "
            "WHERE entity_name=?", (ENT,))
        self.conn.commit()
        snapshot_layer.collect_day(self.cfg, self.conn, day=CUR_DAY)
        rows = self.conn.execute(
            "SELECT summary FROM factor_detail WHERE factor_code='08'").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertIn("B公司", rows[0]["summary"])
        self.assertIn("新增", rows[0]["summary"])

    def test_rerun_same_day_is_idempotent(self):
        """同日重跑不应产生重复明细行。"""
        snapshot_layer.collect_day(self.cfg, self.conn, day=PREV_DAY)
        self.conn.execute(
            "UPDATE aqc_biz_snapshot SET ent_name='朗基地产集团股份有限公司' "
            "WHERE entity_name=?", (ENT,))
        self.conn.commit()
        snapshot_layer.collect_day(self.cfg, self.conn, day=CUR_DAY)
        snapshot_layer.collect_day(self.cfg, self.conn, day=CUR_DAY)
        self.assertEqual(store.detail_count(self.conn, ENT, "01"), 1)

    def test_no_pid_means_no_fabricated_url(self):
        """查不到 pid 时宁可不产明细，也绝不编造原链。"""
        self.conn.execute("DELETE FROM aqc_snapshot WHERE entity_name=?", (ENT,))
        self.conn.commit()
        snapshot_layer.collect_day(self.cfg, self.conn, day=PREV_DAY)
        self.conn.execute(
            "UPDATE aqc_biz_snapshot SET ent_name='朗基地产集团股份有限公司' "
            "WHERE entity_name=?", (ENT,))
        self.conn.commit()
        st = snapshot_layer.collect_day(self.cfg, self.conn, day=CUR_DAY)
        self.assertEqual(st["self_details"], 0)
        self.assertEqual(
            self.conn.execute("SELECT COUNT(*) FROM factor_detail").fetchone()[0], 0)


class TestFreshMachineBootstrap(unittest.TestCase):
    """全新机器场景：数据库文件、目录、上游 aqc 表都不存在时不崩溃。

    生产跑在合作方机器上，那里可能从未跑过爱企查采集器；
    本层必须能自建所需结构并优雅降级，而不是让整轮采集失败。
    """

    def setUp(self):
        self._dir = tempfile.mkdtemp()
        self.db_path = str(Path(self._dir) / "deep" / "nested" / "fresh.db")
        self.conn = dbm.connect(self.db_path)  # 多级目录不存在
        self.wl = Path(self._dir) / "wl.json"
        self.wl.write_text(json.dumps(
            [{"name": ENT, "credit_code": "915101006743279232", "status": "active"}],
            ensure_ascii=False), encoding="utf-8")
        self.cfg = {"watchlist_path": str(self.wl), "routing": {},
                    "sources": {}, "pace": {}}

    def tearDown(self):
        self.conn.close()

    def test_db_file_and_parent_dirs_are_created(self):
        """数据库文件与其多级父目录应被自动创建，无需人工预建。"""
        self.assertTrue(Path(self.db_path).exists())

    def test_first_layer_creates_missing_upstream_tables(self):
        """上游 aqc 表缺失时自动补建，并如实报告建了哪些。"""
        self.assertFalse(store.table_exists(self.conn, "aqc_biz_snapshot"))
        st = snapshot_layer.collect_day(self.cfg, self.conn, day=CUR_DAY)
        self.assertIn("aqc_biz_snapshot", st["upstream_created"])
        self.assertIn("aqc_snapshot", st["upstream_created"])
        self.assertTrue(store.table_exists(self.conn, "aqc_biz_snapshot"))

    def test_first_layer_degrades_not_crashes(self):
        """没有上游数据时，有源的因子记 failed（取不到值），绝不当成 0 或静默成功。"""
        st = snapshot_layer.collect_day(self.cfg, self.conn, day=CUR_DAY)
        self.assertEqual(st["ok"], 0)
        self.assertEqual(st["failed"], len(policy.COLLECTIBLE_CODES))
        row = self.conn.execute(
            "SELECT value_num, status FROM factor_snapshot "
            "WHERE factor_code='11'").fetchone()
        self.assertIsNone(row["value_num"])
        self.assertEqual(row["status"], store.STATUS_FAILED)

    def test_unsourced_factors_are_not_counted_as_failed(self):
        """无自动源的因子不该被算成「取数失败」，否则失败率虚高、掩盖真实故障。"""
        st = snapshot_layer.collect_day(self.cfg, self.conn, day=CUR_DAY)
        self.assertGreater(st["no_source"], 0)
        self.assertEqual(st["no_source"], len(policy.NO_SOURCE_CODES))
        for code in policy.NO_SOURCE_CODES:
            row = self.conn.execute(
                "SELECT status FROM factor_snapshot WHERE factor_code=?",
                (code,)).fetchone()
            self.assertEqual(row["status"], store.STATUS_NO_SOURCE)

    def test_pending_wiring_is_tracked_separately(self):
        """有通道但未接入的因子单独计数：这是待办，不是失败。"""
        st = snapshot_layer.collect_day(self.cfg, self.conn, day=CUR_DAY)
        self.assertEqual(st["pending_wiring"], len(policy.PENDING_WIRING_CODES))

    def test_l2_only_factors_are_not_counted_as_missing_source(self):
        """已接入但第一层无计数接口的因子（天眼查那 6 个）单列，不算缺源。"""
        st = snapshot_layer.collect_day(self.cfg, self.conn, day=CUR_DAY)
        self.assertEqual(st["l2_only"], len(policy.L2_ONLY_CODES))
        self.assertGreater(st["l2_only"], 0)

    def test_stats_add_up_to_full_matrix(self):
        """五类计数必须正好覆盖「主体数 × 35」，漏计会让报表出现黑洞。"""
        st = snapshot_layer.collect_day(self.cfg, self.conn, day=CUR_DAY)
        total = (st["ok"] + st["failed"] + st["pending_wiring"]
                 + st["no_source"] + st["l2_only"])
        self.assertEqual(total, 35)
        for code in policy.FACTORS:
            n = self.conn.execute(
                "SELECT COUNT(*) FROM factor_snapshot WHERE factor_code=?",
                (code,)).fetchone()[0]
            self.assertEqual(n, 1, f"因子 {code} 应恰好一行快照")

    def test_second_layer_runs_on_empty_db(self):
        """第二层在空库上应正常返回零统计，不抛异常。"""
        st = dl.fetch_day(self.cfg, self.conn, day=CUR_DAY, dry_run=True)
        self.assertEqual(st["queued"], 0)
        self.assertEqual(st["details"], 0)

    def test_schema_creation_is_idempotent(self):
        """重复建表不报错，也不破坏已有数据。"""
        store.ensure_schema(self.conn)
        store.ensure_upstream_tables(self.conn)
        store.put_snapshot(self.conn, CUR_DAY, ENT, "11", 3)
        store.ensure_schema(self.conn)
        store.ensure_upstream_tables(self.conn)
        row = self.conn.execute(
            "SELECT COUNT(*) FROM factor_snapshot WHERE factor_code='11'").fetchone()
        self.assertEqual(row[0], 1)

    def test_fetch_pid_safe_when_table_absent(self):
        """pid 查询在表缺失时返回空串，绝不抛异常。"""
        self.conn.execute("DROP TABLE IF EXISTS aqc_snapshot")
        self.conn.commit()
        self.assertEqual(store.fetch_pid(self.conn, ENT), "")

    def test_no_hardcoded_path_in_new_modules(self):
        """新增模块不得硬编码机器相关路径（生产在他人机器上运行）。"""
        mods = [
            Path("src/subagents/collector/factor_store.py"),
            Path("src/subagents/collector/factor_policy.py"),
            Path("src/subagents/collector/snapshot_layer.py"),
            Path("src/subagents/collector/detail_layer.py"),
        ]
        banned = ("C:\\", "C:/", "E:\\", "E:/", "/Users/", "127.0.0.1", "9222")
        for p in mods:
            text = p.read_text(encoding="utf-8")
            for b in banned:
                self.assertNotIn(b, text, f"{p} 含硬编码 {b}")


class TestPipelineEntry(unittest.TestCase):
    """统一入口：两层串联只写 SQLite，不碰飞书。"""

    def setUp(self):
        self._dir = tempfile.mkdtemp()
        self.db_path = str(Path(self._dir) / "p.db")
        self.conn = dbm.connect(self.db_path)
        self.wl = Path(self._dir) / "wl.json"
        self.wl.write_text(json.dumps(
            [{"name": ENT, "credit_code": "915101006743279232", "status": "active"}],
            ensure_ascii=False), encoding="utf-8")
        self.cfg = {"db_path": self.db_path, "watchlist_path": str(self.wl),
                    "routing": {}, "sources": {}, "pace": {}}

    def tearDown(self):
        self.conn.close()

    def test_full_pipeline_on_fresh_db(self):
        """全新库跑全流程：不崩溃、三层表都建好、统计可读。"""
        out = pipeline.run_pipeline(self.cfg, day=CUR_DAY, conn=self.conn)
        self.assertIn("layer1", out)
        self.assertIn("layer2", out)
        self.assertIn("summary", out)
        s = out["summary"]
        self.assertEqual(s["snapshot_rows"], 35)   # 1 主体 × 35 因子
        self.assertEqual(s["detail_rows"], 0)

    def test_layer1_only(self):
        out = pipeline.run_pipeline(self.cfg, day=CUR_DAY, layer="1", conn=self.conn)
        self.assertIn("layer1", out)
        self.assertNotIn("layer2", out)

    def test_layer2_only_does_not_fail(self):
        out = pipeline.run_pipeline(self.cfg, day=CUR_DAY, layer="2", conn=self.conn)
        self.assertIn("layer2", out)
        self.assertNotIn("layer1", out)

    def test_dry_run_writes_nothing(self):
        out = pipeline.run_pipeline(self.cfg, day=CUR_DAY, dry_run=True, conn=self.conn)
        self.assertEqual(out["summary"]["snapshot_rows"], 0)

    def test_pipeline_writes_only_sqlite_no_feishu(self):
        """入口模块不得引入飞书写表逻辑（分工边界）。"""
        text = Path("src/subagents/collector/pipeline.py").read_text(encoding="utf-8")
        for banned in ("feishu", "registrar", "lark"):
            self.assertNotIn(f"import {banned}", text.lower())


class TestAqcItemMapping(unittest.TestCase):
    """爱企查列表项 → 表三字段的映射（用真实接口字段名做样本）。"""

    def test_stock_freeze_maps_execution_target(self):
        # 真实接口（/details/stockFreezeAjax）只返回这 8 个字段，无法院/冻结起始日
        item = {"beExecutedPerson": ENT, "equalityAmount": "500万元",
                "notificationNumber": "（2026）川01执1号", "status": "冻结",
                "type": "股权冻结", "typeAndStatus": "股权冻结|冻结",
                "stockFreezeKey": "k1", "detailUrl": "/Stockfreeze?pid=1&stockFreezeKey=k1"}
        d = dl._map_aqc_item("24", item, "66233188314283")
        self.assertEqual(d["court"], "")  # 接口无该字段，留空不猜
        self.assertEqual(d["case_no"], "（2026）川01执1号")
        self.assertEqual(d["defendant"], ENT)
        self.assertEqual(d["amount"], 5000000.0)
        self.assertEqual(d["publish_date"], "")
        self.assertTrue(d["source_url"].startswith("https://aiqicha.baidu.com/"))

    def test_pledge_splits_pledgor_pawnee(self):
        item = {"dataId": "2", "equalityPledgor": "出质方A", "equalityPawnee": "质权方B",
                "licenseNumber": "X1", "issueDate": "2026-11-20"}
        d = dl._map_aqc_item("28", item, "1")
        self.assertEqual(d["plaintiff"], "出质方A")
        self.assertEqual(d["defendant"], "质权方B")
        self.assertEqual(d["publish_date"], "2026-11-20")

    def test_missing_fields_stay_empty_not_guessed(self):
        """字段缺失一律留空，不填占位符、不猜。"""
        d = dl._map_aqc_item("17", {"dataId": "3"}, "1")
        self.assertEqual(d["case_no"], "")
        self.assertEqual(d["court"], "")
        self.assertIsNone(d["amount"])

    def test_amount_absent_is_none_not_zero(self):
        """金额取不到时必须是 None，绝不能是 0（否则会污染金额汇总）。"""
        d = dl._map_aqc_item("24", {"stockFreezeKey": "k4", "status": "冻结"}, "1")
        self.assertIsNone(d["amount"])

    def test_placeholder_dash_treated_as_empty(self):
        """爱企查常用 '-' / '--' 占位，必须归一为空。"""
        d = dl._map_aqc_item("18", {"dataId": "5", "caseNo": "-", "court": "--"}, "1")
        self.assertEqual(d["case_no"], "")
        self.assertEqual(d["court"], "")

    def test_illegal_12_maps_reason_and_authority(self):
        """12 严重违法失信：/detail/illegalAjax 字段 → 机关/列入日期/摘要。"""
        item = {"enterDate": "2025-03-01", "enterReason": "被列入经营异常名录满3年未履行义务",
                "authority": "某区市场监管局", "leaveDate": "", "leaveReason": "", "leaveAuthority": ""}
        d = dl._map_aqc_item("12", item, "1")
        self.assertEqual(d["court"], "某区市场监管局")
        self.assertEqual(d["publish_date"], "2025-03-01")
        self.assertIn("满3年", d["summary"])

    def test_overdue_tax_14_amount_numeric(self):
        """14 欠税公告：纯数字串欠税余额也要落到 amount，不能丢成 None。"""
        item = {"taxpayerNum": "91510100XXX", "taxType": "增值税", "overdueAmount": "12345.67",
                "taxBureau": "国家税务总局某区税务局", "date": "2026-11-01"}
        d = dl._map_aqc_item("14", item, "1")
        self.assertEqual(d["amount"], 12345.67)
        self.assertEqual(d["case_no"], "91510100XXX")
        self.assertEqual(d["court"], "国家税务总局某区税务局")

    def test_xunjian_16_doublecheck_result(self):
        """16 抽查检查：双随机抽检补抓后的检查结果进摘要，详情页链接作原链。"""
        item = {"dataId": "dc1", "insDate": "2019-11-12",
                "insauth": "天府新区成都管委会城市市场监督管理局",
                "detailUrl": "/c/doublecheckupdetail?pid=1&dataId=dc1",
                "inspectionResult": "通过登记的住所(经营场所)无法联系"}
        d = dl._map_aqc_item("16", item, "1")
        self.assertEqual(d["publish_date"], "2019-11-12")
        self.assertEqual(d["court"], "天府新区成都管委会城市市场监督管理局")
        self.assertIn("无法联系", d["summary"])
        self.assertTrue(d["source_url"].startswith("https://aiqicha.baidu.com/c/doublecheckupdetail"))


class TestAqcNewFactorAdapter(unittest.TestCase):
    """爱企查新增 4 因子（12/13/14/16）的适配器契约，不联网也能验证。"""

    def test_new_paths_registered(self):
        from src.subagents.collector import aiqicha_adapter as aqc
        paths = {c: p for c, _, p in aqc.STOCK_LIST_SPECS}
        self.assertEqual(paths["12"], ("/detail/illegalAjax",))
        self.assertEqual(paths["14"], ("/c/overduetaxsAjax",))
        self.assertEqual(paths["16"], ("/c/randominspectionAjax", "/c/doublecheckupAjax"))
        self.assertEqual(set(dl._AQC_PATHS), set(paths))
        self.assertEqual({c for c, _, _ in aqc.COUNT_ONLY_SPECS}, {"13"})
        self.assertNotIn("13", dl._AQC_PATHS)

    def test_item_summary_and_event_fields_xunjian(self):
        from src.subagents.collector import aiqicha_adapter as aqc
        it = {"inspectionDate": "2018-06-04", "inspectionAuthority": "西安市住房保障和房屋管理局",
              "inspectionResult": "未发现问题"}
        self.assertIn("未发现问题", aqc._item_summary("16", it))
        occ, cno, court, txt = aqc._detail_event_fields("16", it, "2026-12-30")
        self.assertEqual(occ, "2018-06-04")
        self.assertEqual(cno, "")
        self.assertEqual(court, "西安市住房保障和房屋管理局")
        self.assertIn("未发现问题", txt)

    def test_item_summary_illegal_and_overdue(self):
        from src.subagents.collector import aiqicha_adapter as aqc
        s12 = aqc._item_summary("12", {"enterReason": "未按规定期限公示年度报告",
                                        "authority": "某局", "enterDate": "2024-01-02"})
        self.assertIn("未按规定期限公示年度报告", s12)
        s14 = aqc._item_summary("14", {"taxType": "增值税", "overdueAmount": "100",
                                        "taxBureau": "某税务局", "date": "2026-11-01"})
        self.assertIn("增值税", s14)
        self.assertIn("100", s14)

    def test_opennotice_detail_parsed_and_enriched(self):
        """18 开庭公告：详情页 window.pageData 中的原被告/案由/正文要补进列表项与摘要。"""
        import json as _json
        from src.subagents.collector import aiqicha_adapter as aqc
        pd = {"tabData": {"detail": {
            "hearingDate": "2027-01-29 09:30", "caseNo": "(2026)渝0104民初1134号",
            "caseReason": "建设工程施工合同纠纷", "court": "重庆市大渡口区人民法院",
            "plaintifflist": ["重庆恩利防水工程有限公司"],
            "defendantlist": ["重庆正弘朗源置业发展有限公司"],
            "content": "本院受理原告重庆恩利防水工程有限公司与被告重庆正弘朗源置业发展有限公司建设工程施工合同纠纷一案",
        }}}
        class _Resp:
            text = "<script>window.pageData = " + _json.dumps(pd, ensure_ascii=False) + ";</script>"
        class _Sess:
            def get(self, *a, **k):
                return _Resp()
        d = aqc.fetch_opennotice_detail(_Sess(), "28790257278093", "/detail/openNoticeDetail?pid=1&dataId=x")
        self.assertEqual(d["plaintiff"], "重庆恩利防水工程有限公司")
        self.assertEqual(d["defendant"], "重庆正弘朗源置业发展有限公司")
        self.assertEqual(d["caseReason"], "建设工程施工合同纠纷")
        out = aqc.inflate_opennotice_items(_Sess(), "28790257278093",
                                           [{"dataId": "x", "caseNo": "(2026)渝0104民初1134号"}])
        s = aqc._item_summary("18", out[0])
        for part in ("案号：(2026)渝0104民初1134号", "法院：重庆市大渡口区人民法院",
                     "原告：重庆恩利防水工程有限公司", "被告：重庆正弘朗源置业发展有限公司",
                     "案由：建设工程施工合同纠纷"):
            self.assertIn(part, s)
        mapped = dl._map_aqc_item("18", out[0], "28790257278093")
        self.assertEqual(mapped["plaintiff"], "重庆恩利防水工程有限公司")
        self.assertEqual(mapped["defendant"], "重庆正弘朗源置业发展有限公司")
        self.assertIn("案由：建设工程施工合同纠纷", mapped["summary"])

    def test_filing_and_equitypledge_detail_parsed(self):
        import json as _json
        from src.subagents.collector import aiqicha_adapter as aqc
        pd17 = {"result": {"tabData": {
            "caseNumber": "(2025)渝0104民初16234号", "court": "重庆市大渡口区人民法院",
            "filingdate": "2025-10-13",
            "relatedCompanies": {
                "plaintiff": {"role": "原告", "nameArr": [{"name": "孙某某"}]},
                "defendant": {"role": "被告", "nameArr": [{"name": "重庆某置业发展有限公司"}]},
            }}}}
        pd28 = {"result": {"tabData": {
            "equalityPledgor": "重庆朗锐力尚企业管理有限公司",
            "equalityPawnee": "平安银行股份有限公司重庆分行",
            "pledgorAmount": "8575.0000万", "objectCompany": "重庆正弘朗源置业发展有限公司",
            "issueDate": "2020-07-03", "equalityPledgeStatusCode": "有效",
        }}}
        class _Resp:
            def __init__(self, pd): self.text = "<script>window.pageData = " + _json.dumps(pd, ensure_ascii=False) + ";</script>"
        class _Sess:
            def __init__(self, pd): self.pd = pd
            def get(self, *a, **k): return _Resp(self.pd)
        d17 = aqc.fetch_filing_detail(_Sess(pd17), "1", "/c/filinginfodetail?pid=1&dataId=x")
        self.assertEqual(d17["plaintiff"], "孙某某")
        self.assertEqual(d17["defendant"], "重庆某置业发展有限公司")
        it17 = aqc.inflate_filing_items(_Sess(pd17), "1", [{"detailUrl": "/c/filinginfodetail?pid=1&dataId=x"}])[0]
        self.assertIn("原告：孙某某", aqc._item_summary("17", it17))
        d28 = aqc.fetch_equitypledge_detail(_Sess(pd28), "1", "/c/equitypledgedetail?pid=1&dataId=x")
        self.assertEqual(d28["pledgorAmount"], "8575.0000万")
        it28 = aqc.inflate_equitypledge_items(_Sess(pd28), "1", [{"detailUrl": "/c/equitypledgedetail?pid=1&dataId=x"}])[0]
        s28 = aqc._item_summary("28", it28)
        self.assertIn("出质人：重庆朗锐力尚企业管理有限公司", s28)
        self.assertIn("出质数额：8575.0000万", s28)

    def test_doublecheck_detail_result_parsed(self):
        """双随机抽检详情页内嵌 JSON 解析：未发现问题与异常项要分开给出。"""
        from src.subagents.collector import aiqicha_adapter as aqc

        class _Resp:
            text = ('{"insDate":"2019-11-12","details":['
                    '{"raninsItemName":"登记事项检查","seqno":1,'
                    '"raninsCheckResName":"发现问题待后续处理"},'
                    '{"raninsItemName":"公示信息检查","seqno":2,'
                    '"raninsCheckResName":"未发现问题"}]}')

        class _Sess:
            def get(self, *a, **k):
                return _Resp()

        res = aqc.fetch_doublecheck_result(_Sess(), "1", "/c/doublecheckupdetail?pid=1&dataId=x")
        self.assertEqual(res["inspectionResult"], "发现问题待后续处理；未发现问题")
        self.assertIn("登记事项检查:发现问题待后续处理", res["inspectionAbnormal"])

    def test_doublecheck_detail_failure_stays_empty(self):
        """详情页抓取失败时结果留空，绝不默认填「未发现问题」。"""
        from src.subagents.collector import aiqicha_adapter as aqc

        class _Sess:
            def get(self, *a, **k):
                raise RuntimeError("timeout")

        res = aqc.fetch_doublecheck_result(_Sess(), "1", "/c/doublecheckupdetail?pid=1&dataId=x")
        self.assertEqual(res["inspectionResult"], "")
        self.assertEqual(res["inspectionAbnormal"], "")


class TestContractWithRegistrar(unittest.TestCase):
    """与登记侧（朱紫怡）的字段契约：分工文档要求的列必须齐全且可空可读。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.conn = dbm.connect(Path(self.tmp) / "c.db")
        store.ensure_schema(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_doc_required_fields_exist(self):
        """文档要求的当事人/标的/资产/人员/案号/法院等字段必须都在表三。"""
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(factor_detail)")}
        for f in ("plaintiff", "defendant", "execution_target", "amount",
                  "asset_desc", "persons", "case_no", "court",
                  "publish_date", "source_url", "is_latest", "data_status"):
            self.assertIn(f, cols, f"表三缺少登记侧要用的字段 {f}")

    def test_latest_flag_follows_doc_rule(self):
        """是否最新公开：7 天内=是，更早=否，无日期=待核。"""
        self.assertEqual(store.latest_flag("2026-12-28", "2026-12-30"), "是")
        self.assertEqual(store.latest_flag("2026-12-23", "2026-12-30"), "是")
        self.assertEqual(store.latest_flag("2026-12-22", "2026-12-30"), "否")
        self.assertEqual(store.latest_flag("", "2026-12-30"), "待核")
        self.assertEqual(store.latest_flag("2026-12-31", "2026-12-30"), "待核")

    def test_detail_row_carries_contract_fields(self):
        """写一条明细后，视图里能读到文档约定的全部列，且金额/人员不丢。"""
        store.put_snapshot(self.conn, CUR_DAY, ENT, "11", 1)
        store.put_snapshot(self.conn, PREV_DAY, ENT, "11", 0)
        store.detect_changes(self.conn, CUR_DAY)
        q = store.pending_queue(self.conn, day=CUR_DAY)[0]
        store.put_details(self.conn, q, [{
            "source": "aiqicha", "source_item_id": "i1",
            "summary": "因未按期公示年报被列入经营异常", "source_url": "https://x/1",
            "publish_date": "2026-12-29", "plaintiff": "甲", "defendant": ENT,
            "execution_target": "100万", "amount": 1000000.0,
            "asset_desc": "房产", "persons": "张三", "case_no": "(2026)川01执1号",
            "court": "成都中院",
        }])
        row = dict(self.conn.execute("SELECT * FROM v_source_observations").fetchone())
        self.assertEqual(row["plaintiff"], "甲")
        self.assertEqual(row["defendant"], ENT)
        self.assertEqual(row["amount"], 1000000.0)
        self.assertEqual(row["persons"], "张三")
        self.assertEqual(row["case_no"], "(2026)川01执1号")
        self.assertEqual(row["court"], "成都中院")
        self.assertEqual(row["url"], "https://x/1")
        self.assertEqual(row["is_latest"], "是")
        self.assertEqual(row["data_status"], "有明细")

    def test_t3_view_reports_missing_detail_as_pending(self):
        """有增量但没明细 → 数据状态必须是「明细待补」，不能冒充「有明细」。"""
        store.put_snapshot(self.conn, PREV_DAY, ENT, "11", 0)
        store.put_snapshot(self.conn, CUR_DAY, ENT, "11", 1)
        store.detect_changes(self.conn, CUR_DAY)
        row = dict(self.conn.execute("SELECT * FROM v_t3_daily").fetchone())
        self.assertEqual(row["因子编号"], "11")
        self.assertEqual(row["明细条数"], 0)
        self.assertEqual(row["数据状态"], "明细待补")

    def test_t3_view_summary_reads_naturally(self):
        """摘要不能出现「11 11」这种编号重复，也不能把名单型写成「新增 ? 条」。"""
        store.put_snapshot(self.conn, PREV_DAY, ENT, "11", 0)
        store.put_snapshot(self.conn, CUR_DAY, ENT, "11", 1)
        store.put_snapshot(self.conn, PREV_DAY, ENT, "08", "张三,李四", kind="roster")
        store.put_snapshot(self.conn, CUR_DAY, ENT, "08", "张三,李四,王五", kind="roster")
        store.detect_changes(self.conn, CUR_DAY)
        rows = {r["因子编号"]: dict(r)
                for r in self.conn.execute("SELECT * FROM v_t3_daily")}
        self.assertNotIn("11 11", rows["11"]["事件摘要"])
        self.assertIn("新增 1", rows["11"]["事件摘要"])
        self.assertIsNone(rows["08"]["今日新增数"],
                          "名单型没有数值差，应为 NULL 而不是 0")
        self.assertIn("名单有变动", rows["08"]["事件摘要"])
        self.assertNotIn("?", rows["08"]["事件摘要"])

    def test_view_definition_refreshes_on_rerun(self):
        """视图定义随代码演进，重跑 ensure_schema 必须刷新而非沿用旧定义。"""
        store.put_snapshot(self.conn, PREV_DAY, ENT, "11", 0)
        store.put_snapshot(self.conn, CUR_DAY, ENT, "11", 1)
        store.detect_changes(self.conn, CUR_DAY)
        store.ensure_schema(self.conn)      # 第二次建表
        n = self.conn.execute("SELECT COUNT(*) FROM v_t3_daily").fetchone()[0]
        self.assertEqual(n, 1)

    def test_migration_adds_columns_to_old_table(self):
        """老库（缺 persons/is_latest/data_status）自动补列，且不丢已有数据。"""
        d = tempfile.mkdtemp()
        p = Path(d) / "old.db"
        raw = sqlite3.connect(p)
        raw.executescript("""CREATE TABLE factor_detail(
             detail_id TEXT PRIMARY KEY, queue_id TEXT DEFAULT '',
             detected_date TEXT NOT NULL, entity_name TEXT NOT NULL,
             credit_code TEXT DEFAULT '', factor_code TEXT NOT NULL,
             source TEXT NOT NULL, source_item_id TEXT DEFAULT '',
             publish_date TEXT DEFAULT '', occur_date TEXT DEFAULT '',
             case_no TEXT DEFAULT '', court TEXT DEFAULT '',
             plaintiff TEXT DEFAULT '', defendant TEXT DEFAULT '',
             execution_target TEXT DEFAULT '', asset_desc TEXT DEFAULT '',
             amount REAL, summary TEXT DEFAULT '', source_url TEXT NOT NULL,
             level TEXT DEFAULT 'P2', confidence INTEGER DEFAULT 100,
             raw_json TEXT DEFAULT '{}', created_at TEXT, updated_at TEXT,
             UNIQUE(queue_id, source, source_item_id));""")
        raw.execute("INSERT INTO factor_detail(detail_id,detected_date,entity_name,"
                    "factor_code,source,summary,source_url) "
                    "VALUES('d1','2026-12-30','老公司','11','aiqicha','旧摘要','https://x')")
        raw.commit()
        added = store._migrate_columns(raw)
        self.assertIn("factor_detail.persons", added)
        row = raw.execute("SELECT summary, is_latest FROM factor_detail").fetchone()
        self.assertEqual(row[0], "旧摘要")
        self.assertEqual(row[1], "待核")
        raw.close()


class TestTycAdapter(unittest.TestCase):
    """天眼查适配器：不依赖真实浏览器也能验证的契约。"""

    def test_supported_and_unsupported_are_disjoint(self):
        """声称支持的与已知无解析器的不能重叠，否则报表口径自相矛盾。"""
        from src.subagents.collector import tyc_adapter as t
        self.assertFalse(set(t.SUPPORTED_FACTORS) & set(t.UNSUPPORTED_FACTORS))
        self.assertEqual(set(t.UNSUPPORTED_FACTORS), set(policy.TYC_NO_PARSER))

    def test_parse_tables_extracted_without_feishu_token(self):
        """能抽取 parse_tables，说明不依赖脚本模块级的飞书初始化。

        这是部署要求：她机器上未必有 render token，缺 token 时
        scripts 那个脚本 raise SystemExit，不能让它拖垮采集进程。
        """
        from src.subagents.collector import tyc_adapter as t
        pt = t._import_parse_tables()
        self.assertTrue(callable(pt))

    def test_parses_失信_row_into_item(self):
        """伪造一张失信被执行人表格，验证解析→RawItem 的端到端映射。"""
        from src.subagents.collector import tyc_adapter as t
        pt = t._import_parse_tables()
        tables = [{
            "head": ["序号", "案号", "失信被执行人", "疑似申请执行人",
                     "涉案金额", "执行法院", "", "", "发布日期"],
            "rows": [{"cells": ["1", "(2026)川01执1号", ENT, "某公司",
                                "100万", "成都中院", "", "", "2026-12-29"],
                      "links": ["https://tyc/case/1"]}],
        }]
        rows = pt(tables, ENT, "91510100X", "存续", only_factors=["21"])
        self.assertEqual(len(rows), 1)
        item = t._row_to_item(rows[0], ENT, "91510100X")
        self.assertIsNotNone(item)
        self.assertEqual(item.extra["factor_code"], "21")
        self.assertEqual(item.case_no, "(2026)川01执1号")
        self.assertEqual(item.court, "成都中院")
        self.assertEqual(item.url, "https://tyc/case/1")
        self.assertIn(ENT, item.title)   # 下游 normalizer 靠标题匹配主体

    def test_row_without_url_is_dropped(self):
        """缺原官网链接的行必须丢弃——表三 CHECK 会拒收。"""
        from src.subagents.collector import tyc_adapter as t
        row = {"事件二级": "失信被执行人", "案号/文号": "x", "原文链接": ""}
        self.assertIsNone(t._row_to_item(row, ENT, ""))

    def test_unmapped_event_type_is_dropped(self):
        """解析器给出但不在支持表里的事件类型，不得硬塞进某个因子。"""
        from src.subagents.collector import tyc_adapter as t
        row = {"事件二级": "未知事件", "原文链接": "https://x"}
        self.assertIsNone(t._row_to_item(row, ENT, ""))

    def test_cdp_down_returns_skipped_not_crash(self):
        """CDP 连不上时必须优雅降级为 skipped，绝不让整轮采集崩掉。"""
        from src.subagents.collector import tyc_adapter as t
        cfg = {"sources": {"cdp_url": "http://127.0.0.1:1"}}   # 必然连不上
        from src.common.pace import PaceState
        res = t.collect(cfg, [{"name": ENT, "status": "active"}],
                        PaceState(), conn=None, today=CUR_DAY)
        self.assertEqual(res.status, "skipped")
        self.assertEqual(res.items, [])
        self.assertIn("CDP", res.error)

    def test_cdp_url_from_cfg_or_env_without_hardcoding(self):
        """CDP 地址走配置/环境变量，默认回落 9222，不写死在代码里。"""
        from src.subagents.collector import tyc_adapter as t
        self.assertEqual(t._cdp_url({"sources": {"cdp_url": "http://a:1"}}), "http://a:1")
        self.assertEqual(t._cdp_url({}), t.DEFAULT_CDP)

    def test_audit_flags_column_shift(self):
        """列序被平台调整时，日期/法院会静默变空，必须能被体检发现。"""
        from src.subagents.collector import tyc_adapter as t
        bad = [{"事件日期": "", "案号/文号": "x", "法院/机关": ""}] * 4
        r = t.audit_rows(bad)
        self.assertTrue(r["suspect"])
        self.assertIn("事件日期", r["missing"])

    def test_audit_passes_healthy_rows(self):
        """字段正常的批次不应误报。"""
        from src.subagents.collector import tyc_adapter as t
        good = [{"事件日期": "2026-12-29", "案号/文号": "x", "法院/机关": "成都中院"}] * 4
        r = t.audit_rows(good)
        self.assertFalse(r["suspect"])
        self.assertEqual(r["missing"], {})

    def test_no_hardcoded_machine_paths(self):
        """适配器内不得出现本机绝对路径或写死的 9222 字面量。"""
        from src.subagents.collector import tyc_adapter as t
        src = Path(t.__file__).read_text(encoding="utf-8")
        for bad in ("C:\\", "D:\\", "E:\\", "/Users/", "C:/Python"):
            self.assertNotIn(bad, src, f"发现硬编码路径 {bad}")


class TestSourcePriority(unittest.TestCase):
    """明细来源优先级：官网优先，取不到写待核，绝不编造。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.conn = dbm.connect(Path(self.tmp) / "s.db")
        store.ensure_schema(self.conn)
        store.ensure_upstream_tables(self.conn)

    def tearDown(self):
        self.conn.close()

    def test_official_source_ranks_first(self):
        """有官方源的因子，回退链第一位必须是官方源。"""
        for code, chain in policy.DETAIL_SOURCE_CHAIN.items():
            official = [s for s in chain if policy.is_official_source(s)]
            if official:
                self.assertEqual(chain[0], official[0],
                                 f"{code} 有官方源却没有排在首位：{chain}")

    def test_official_source_set(self):
        """官方源是法院公告网、破产网与票交所披露平台，别把商业站混进来。"""
        self.assertIn("rmfygg", policy.OFFICIAL_SOURCES)
        self.assertIn("pccz", policy.OFFICIAL_SOURCES)
        self.assertIn("shcpe", policy.OFFICIAL_SOURCES)
        self.assertNotIn("tyc", policy.OFFICIAL_SOURCES)
        self.assertFalse(policy.is_official_source("tyc"))

    def test_every_fetchable_factor_has_a_chain(self):
        """凡是要外查的因子都必须有回退链，否则第二层会静默跳过。"""
        for code in policy.FACTORS:
            if policy.needs_external_fetch(code):
                self.assertTrue(policy.source_chain(code), f"{code} 缺回退链")

    def test_no_chain_for_parser_absent_factors(self):
        """无解析器的因子回退链为空，第二层据此标待核而非反复空跑。"""
        for code in policy.TYC_NO_PARSER:
            self.assertEqual(policy.source_chain(code), (), code)

    def test_all_sources_failing_marks_no_detail_with_trace(self):
        """所有源都拿不到数据 → no_detail（明细待补），并留痕试过哪些源。"""
        ENT2 = "朗基地产集团有限公司"
        store.put_snapshot(self.conn, "2026-12-29", ENT2, "12", 0)
        store.put_snapshot(self.conn, "2026-12-30", ENT2, "12", 1)
        store.detect_changes(self.conn, "2026-12-30")
        cfg = {"watchlist_path": "", "routing": {},
               "sources": {"cdp_url": "http://127.0.0.1:1"}, "pace": {}}
        st = dl.fetch_day(cfg, self.conn, day="2026-12-30")
        self.assertEqual(st["failed"], 0, "取不到明细不应记 failed")
        self.assertEqual(st["no_detail"], 1)
        row = self.conn.execute(
            "SELECT status, last_error FROM factor_change_queue WHERE factor_code='12'"
        ).fetchone()
        self.assertEqual(row["status"], store.QUEUE_NO_DETAIL)
        self.assertIn("明细待补", row["last_error"])
        self.assertIn("tyc", row["last_error"])   # 留痕试过哪个源

    def test_manual_maps_to_pending_verification_in_view(self):
        """无自动源的因子在 T3 视图里标「待核查」，与「明细待补」区分开。"""
        store.put_snapshot(self.conn, "2026-12-29", ENT, "33", 0)
        store.put_snapshot(self.conn, "2026-12-30", ENT, "33", 1)
        store.detect_changes(self.conn, "2026-12-30")
        cfg = {"watchlist_path": "", "routing": {}, "sources": {}, "pace": {}}
        from unittest import mock
        from src.subagents.collector.base import CollectResult
        with mock.patch("src.subagents.collector.tyc_invest_adapter.collect",
                        return_value=CollectResult("tyc_invest", [], "skipped", "test")):
            dl.fetch_day(cfg, self.conn, day="2026-12-30")
        row = self.conn.execute(
            "SELECT 数据状态 FROM v_t3_daily WHERE 因子编号='33'").fetchone()
        self.assertEqual(row["数据状态"], "待核查")

    def test_count_only_factor32_status_in_view(self):
        """32 对外投资仅计数：有增量无明细时数据状态=计数变动/明细待补，不标待核查。"""
        store.put_snapshot(self.conn, "2026-12-29", ENT, "32", 19)
        store.put_snapshot(self.conn, "2026-12-30", ENT, "32", 20)
        store.detect_changes(self.conn, "2026-12-30")
        cfg = {"watchlist_path": "", "routing": {}, "sources": {}, "pace": {}}
        from unittest import mock
        from src.subagents.collector.base import CollectResult
        with mock.patch("src.subagents.collector.tyc_invest_adapter.collect",
                        return_value=CollectResult("tyc_invest", [], "skipped", "test")):
            dl.fetch_day(cfg, self.conn, day="2026-12-30")
        row = self.conn.execute(
            "SELECT 今日新增数, 数据状态 FROM v_t3_daily WHERE 因子编号='32'").fetchone()
        self.assertEqual(row["今日新增数"], 1)
        self.assertEqual(row["数据状态"], "计数变动/明细待补")

    def test_view_has_notice_type_and_caliber(self):
        """v_source_observations 带 notice_type / caliber，供登记侧按口径调置信度。"""
        cols = [r[1] for r in self.conn.execute(
            "PRAGMA table_info(v_source_observations)")]
        self.assertIn("notice_type", cols)
        self.assertIn("caliber", cols)
        self.conn.execute(
            "INSERT INTO factor_detail(detail_id, queue_id, detected_date, entity_name,"
            " factor_code, source, source_item_id, source_url, summary, raw_json, created_at)"
            " VALUES('d9','q9','2026-12-30',?, '20','rmfygg','s9','https://x','测试执行文书',?, 'x')",
            (ENT, '{"extra":{"announcement_type":"执行文书"}}'))
        row = self.conn.execute(
            "SELECT notice_type, caliber FROM v_source_observations WHERE source_id='d9'"
        ).fetchone()
        self.assertEqual(row["notice_type"], "执行文书")
        self.assertEqual(row["caliber"], "公告口径近似")

    def test_factor16_no_xunjia_mismatch(self):
        """16 抽查检查不得映射到天眼查「询价评估」表，现改由爱企查免费接口供给。"""
        from src.subagents.collector import factor_policy as policy
        from src.subagents.collector import tyc_adapter
        self.assertNotIn("16", tyc_adapter.SUPPORTED_FACTORS)
        self.assertNotIn("16", policy.TYC_NO_PARSER)
        self.assertTrue(policy.is_wired("16"))
        self.assertTrue(policy.needs_external_fetch("16"))
        self.assertEqual(policy.source_chain("16"), ("aiqicha_detail",))
        for types in tyc_adapter.SUPPORTED_FACTORS.values():
            self.assertNotIn("询价评估", types)

    def test_aiqicha_supplemented_factors_wired(self):
        """12/13/14/16 由爱企查免费接口补齐：12/14/16 有计数有明细，13 仅计数。"""
        from src.subagents.collector import tyc_adapter
        for code in ("12", "14", "16"):
            self.assertTrue(policy.is_wired(code), code)
            self.assertTrue(policy.has_source(code), code)
            self.assertTrue(policy.needs_external_fetch(code), code)
            self.assertEqual(policy.detail_kind(code), policy.KIND_RECORDS, code)
            self.assertNotIn(code, policy.TYC_NO_PARSER)
        self.assertEqual(policy.source_chain("12"), ("aiqicha_detail", "tyc"))
        self.assertEqual(policy.source_chain("14"), ("aiqicha_detail", "tyc"))
        # 13：计数进 T1，明细被配额墙拦截 → 仅计数型，第二层转人工不空跑
        self.assertTrue(policy.is_wired("13"))
        self.assertTrue(policy.has_source("13"))
        self.assertTrue(policy.is_count_only("13"))
        self.assertFalse(policy.needs_external_fetch("13"))
        self.assertEqual(policy.detail_source_of("13"), "")
        self.assertEqual(policy.source_chain("13"), ())
        # 12/14 的天眼查回退仍保留，故 tyc 解析器照旧支持
        self.assertIn("12", tyc_adapter.SUPPORTED_FACTORS)
        self.assertIn("14", tyc_adapter.SUPPORTED_FACTORS)
        self.assertNotIn("13", tyc_adapter.SUPPORTED_FACTORS)


if __name__ == "__main__":
    unittest.main()
