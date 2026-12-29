# -*- coding: utf-8 -*-
"""每日多源核验入口（scripts 采集链路用）。

- 读取 data/coverage_raw.json 中各商业源的因子计数；
- 与上一份 raw 快照对比，记录每源观测，变动自动建核验任务；
- 同一因子多源变化不一致（一方 +N、另一方 0/-N）→ cross_discrepancy 任务；
- 输出 data/verification_queue.json（待核验任务 + 按触发源聚合的补采清单）。

用法：
    python scripts/verify_daily.py --sources tyc
    python scripts/verify_daily.py --sources tyc,aiqicha_detail --cross-sources tyc,aiqicha_detail
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from common_cfg import settings  # noqa: E402
from src.common import db as dbm  # noqa: E402
from src.subagents.verifier import workflow  # noqa: E402

FACTOR_CODES = [f"{i:02d}" for i in range(1, 36)]
AQC_EP = {"11": "abnormalAjax", "24": "stockFreezeAjax", "28": "equityPledgeAjax"}


def _counts_for(rec: dict, source: str, code: str) -> int | None:
    if source in ("tyc", "qixin", "qcc"):
        c = ((rec.get(source) or {}).get("counts") or {}).get(f"L{code}")
        return int(c) if c is not None else None
    if source == "aiqicha_detail":
        ep = AQC_EP.get(code)
        if not ep:
            return None
        det = rec.get("aiqicha_details") or {}
        node = det.get(ep)
        if isinstance(node, dict) and node.get("total") is not None:
            try:
                return int(node["total"])
            except (TypeError, ValueError):
                return None
    return None


def raw_state(raw: dict, sources: list[str]) -> dict:
    out: dict[str, dict] = {}
    for name, rec in raw.items():
        per: dict[str, dict] = {}
        for src in sources:
            vals = {}
            for code in FACTOR_CODES:
                v = _counts_for(rec, src, code)
                if v is not None:
                    vals[code] = v
            if vals:
                per[src] = vals
        if per:
            out[name] = per
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--day", default=date.today().isoformat())
    ap.add_argument("--sources", default="tyc",
                    help="本轮实际刷新的计数源，逗号分隔：tyc/qixin/qcc/aiqicha_detail")
    ap.add_argument("--cross-sources", default="",
                    help="参与变化一致性对比的源，逗号分隔；默认仅当 sources>1 时取 sources")
    ap.add_argument("--no-save", action="store_true", help="不保存 raw 快照（联调用）")
    args = ap.parse_args()

    s = settings(args.config)
    raw_path = Path(s["raw_path"])
    snap_dir = Path(s["snap_dir"])
    snap_dir.mkdir(parents=True, exist_ok=True)
    sources = [x.strip() for x in args.sources.split(",") if x.strip()]
    cross_sources = [x.strip() for x in (args.cross_sources or "").split(",") if x.strip()]
    if not cross_sources and len(sources) > 1:
        cross_sources = list(sources)

    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    cur = raw_state(raw, sources)
    prev_files = sorted(p for p in snap_dir.glob("raw_*.json") if p.stem[4:] < args.day)
    prev = json.loads(prev_files[-1].read_text(encoding="utf-8")) if prev_files else {}

    conn = dbm.connect(s["db_path"])
    run_id = f"verify-{args.day}"
    changed = 0
    discrepancies = 0
    observations = 0
    try:
        for name, per in cur.items():
            prev_ent = prev.get(name) or {}
            for src, vals in per.items():
                prev_vals = prev_ent.get(src) or {}
                for code, val in vals.items():
                    pv = prev_vals.get(code)
                    r = workflow.record_observation(
                        conn, name, code, src, val, run_id=run_id, day=args.day,
                        meta={"kind": "coverage_count", "previous": pv},
                    )
                    observations += 1
                    if r["changed"]:
                        changed += 1
            # 多源变化一致性：仅比较本轮刷新且被指定为 cross 的源
            if len(cross_sources) >= 2:
                for code in FACTOR_CODES:
                    deltas: dict[str, float] = {}
                    for src in cross_sources:
                        vals = per.get(src) or {}
                        prev_vals = (prev_ent.get(src) or {})
                        if code in vals and code in prev_vals:
                            deltas[src] = float(vals[code]) - float(prev_vals[code])
                    tid = workflow.detect_change_discrepancy(
                        conn, name, code, deltas, run_id=run_id, day=args.day,
                    )
                    if tid:
                        discrepancies += 1
                        for src, d in deltas.items():
                            workflow.apply_check(
                                conn, tid, src, "cross", "confirmed" if d > 0 else "mismatch",
                                value=str(d), note=f"{args.day} 变化 {d:+.0f}",
                            )
        if not args.no_save:
            merged = copy.deepcopy(prev)
            for name, per in cur.items():
                ent = merged.setdefault(name, {})
                for src, vals in per.items():
                    ent[src] = vals
            (snap_dir / f"raw_{args.day}.json").write_text(
                json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
        queue = workflow.queue_snapshot(conn, args.day)
        qpath = ROOT / "data" / "verification_queue.json"
        qpath.parent.mkdir(parents=True, exist_ok=True)
        qpath.write_text(json.dumps(queue, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"verify {args.day}: sources={sources} entities={len(cur)} observations={observations} "
              f"changed={changed} discrepancies={discrepancies} "
              f"tasks={queue['counts']} supplement_sources={sorted(queue['supplement'])}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
