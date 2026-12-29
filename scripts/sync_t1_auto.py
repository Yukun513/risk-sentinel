# -*- coding: utf-8 -*-
"""T1 主源收口同步（替代旧多源 max 版 sync_t1_auto.py，严格按 routing.primary 写 T1）。

原则：
1. 主源决定 T1 数字列，交叉源只做核验/T2 提示，绝不多源 max 混加；
2. routing.primary 为 tyc / tyc_basic 的因子：取 coverage_raw.json 中对应主源成功观测的 L{code} 当前在册计数
   直接覆盖（不取 max）；该主源未抓到该键或报错时该列保持 T1 原值不动，绝不用 0 或交叉源计数顶替；
3. routing.primary 为 aiqicha 的因子：01–10 累加爱企查基线后快照增量；11/24/28/32 存量只有主源为 aiqicha 时才写；
4. routing.primary 为 pccz 的事件流主源（26/27）：只累加发生日期为当日的 pccz 新案件（t1_applied 幂等 + 防历史倒灌）；
5. routing.primary 为 manual_other / manual_* 的因子（如 33–35）：不自动改 T1 数字列。

默认在 08:30 diff-card 槽位（凌晨各主源采集与补采完成后）运行；支持 --dry-run 预览。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

from common_cfg import settings  # noqa: E402
from src.common import db as dbm  # noqa: E402
from src.common.timeutil import now_cst  # noqa: E402
from src.subagents.notifier import t1 as t1_mod  # noqa: E402
from src.subagents.verifier import routing as rt  # noqa: E402


def collect_primary_counts(cfg: dict, raw: dict) -> dict[str, dict[str, int]]:
    """按 routing.primary 从本地主源观测提取当前在册计数 {企业名: {因子code: count}}。

    只提取成功且显式含对应键位的计数；带 error 或缺失键一律不收录（不拿 0 覆盖）。
    """
    routes = rt.merged_routes(cfg)
    out: dict[str, dict[str, int]] = {}
    for name, rec in (raw or {}).items():
        if not isinstance(rec, dict):
            continue
        ent_c: dict[str, int] = {}
        for code, r in routes.items():
            prim = r.get("primary") or []
            p0 = str(prim[0]) if prim else ""
            src_key = "tyc" if p0 == "tyc" else ("tyc_basic" if p0 == "tyc_basic" else "")
            if not src_key:
                continue
            src_rec = rec.get(src_key) or {}
            if not isinstance(src_rec, dict):
                continue
            counts = src_rec.get("counts") or {}
            if not isinstance(counts, dict):
                continue
            lid = f"L{code}"
            if lid not in counts or counts[lid] is None:
                continue
            try:
                val = int(counts[lid])
            except Exception:  # noqa: BLE001
                continue
            if val >= 0:
                ent_c[code] = val
        if ent_c:
            out[name] = ent_c
    return out


def run_sync(cfg_path: str | None = None, dry_run: bool = False) -> dict:
    s = settings(cfg_path)
    cfg = s["cfg"]
    raw_path: Path = s["raw_path"]
    raw = json.loads(raw_path.read_text(encoding="utf-8")) if raw_path.exists() else {}
    primary_counts = collect_primary_counts(cfg, raw)

    conn = dbm.connect(s["db_path"])
    try:
        day = now_cst().strftime("%Y-%m-%d")
        res = t1_mod.sync_t1(
            conn, cfg, mode="accumulate", sources=None, dry_run=dry_run,
            baseline_cutoff=f"{day} 00:00:00", respect_primary=True,
            primary_counts=primary_counts,
        )
        res["primary_entities_with_counts"] = len(primary_counts)
        res["routing_primary_note"] = "strict routing.primary; cross sources never max/accumulate into T1"
        return res
    finally:
        conn.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="按 routing.primary 主源口径收口 T1 数字列")
    ap.add_argument("--config", default=None)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    res = run_sync(cfg_path=args.config, dry_run=args.dry_run)
    print(f"[sync_t1_auto] planned={res.get('planned')} updated={res.get('updated')} "
          f"primary_entities={res.get('primary_entities_with_counts')} dry_run={args.dry_run}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
