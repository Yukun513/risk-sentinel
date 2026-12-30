# -*- coding: utf-8 -*-
"""rmfygg 公告类型采样：诊断 20 被执行人 / 25 司法拍卖 为何零产出。

只读，不落库。抽若干主体，拉取其全部公告，统计 noticeType 分布，
并单独标出未命中主体过滤、未进 NOTICE_GROUP 的类型，区分三种成因：
  1. 公告频次低：执行类/拍卖类公告压根没出现；
  2. 映射有漏：出现了，但 NOTICE_GROUP 里没有对应键；
  3. 主体过滤误杀：类型在映射表内，但正文/当事人串不含企业全名被跳过。

用法：
    python -X utf8 scripts/probe_rmfygg_types.py --limit 8
    python -X utf8 scripts/probe_rmfygg_types.py --entities 朗基地产集团有限公司,上海协信小镇建设发展有限公司
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.subagents.collector import rmfygg_adapter as rmf  # noqa: E402
from src.subagents.verifier import routing as rt  # noqa: E402
from src.common.runtime import load_config  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="rmfygg 公告类型采样（只读）")
    ap.add_argument("--config", default=None)
    ap.add_argument("--limit", type=int, default=8, help="采样主体数")
    ap.add_argument("--entities", default="", help="指定主体，逗号分隔")
    args = ap.parse_args()

    cfg = load_config(args.config)
    ents = json.loads(Path(cfg["watchlist_path"]).read_text(encoding="utf-8"))
    active = [e for e in ents if (e.get("status") or "active") == "active"]
    wanted = [s.strip() for s in (args.entities or "").replace("，", ",").split(",") if s.strip()]
    if wanted:
        active = [e for e in active if e.get("name") in wanted]
    else:
        active = active[: max(1, args.limit)]

    all_types: dict[str, int] = {}
    mapped_types: dict[str, int] = {}
    unmapped_types: dict[str, int] = {}
    filtered_by_party: dict[str, int] = {}
    per_entity: list[dict] = []
    total_notices = 0

    for ent in active:
        name = ent["name"]
        try:
            raw = rmf.search_company(name)
        except Exception as e:  # noqa: BLE001
            per_entity.append({"name": name, "error": str(e)[:120]})
            print(f"  [ERR] {name}: {str(e)[:100]}")
            continue

        n = len(raw)
        total_notices += n
        ents_types: dict[str, int] = {}
        hit_monitored: dict[str, int] = {}
        for it in raw:
            nt = it.get("noticeType") or "(空)"
            ents_types[nt] = ents_types.get(nt, 0) + 1
            all_types[nt] = all_types.get(nt, 0) + 1
            group = rmf.NOTICE_GROUP.get(nt)
            if group:
                mapped_types[nt] = mapped_types.get(nt, 0) + 1
                party = it.get("tosendPeople") or ""
                content = it.get("noticeContent") or ""
                if name not in party and name not in content:
                    filtered_by_party[nt] = filtered_by_party.get(nt, 0) + 1
                else:
                    hit_monitored[nt] = hit_monitored.get(nt, 0) + 1
            else:
                unmapped_types[nt] = unmapped_types.get(nt, 0) + 1

        per_entity.append({"name": name, "notices": n,
                           "types": ents_types, "monitored_hits": hit_monitored})
        print(f"  {name[:24]:<26} 公告 {n:>3} 条  监控命中 {sum(hit_monitored.values()):>2}  "
              f"类型={ents_types}")

    print("\n" + "=" * 70)
    print(f"采样主体 {len(active)} 家，共拉取公告 {total_notices} 条")
    print("\n【全部公告类型分布】")
    for t, c in sorted(all_types.items(), key=lambda x: -x[1]):
        tag = "已映射" if rmf.NOTICE_GROUP.get(t) else "未映射"
        print(f"  {c:>4}  {t:<26} {tag}")

    print("\n【关键结论】")
    for t in ("执行文书", "执行公告", "裁判文书（执行）", "拍卖公告", "变卖公告"):
        c = all_types.get(t, 0)
        f = filtered_by_party.get(t, 0)
        in_map = "在映射表" if rmf.NOTICE_GROUP.get(t) else "不在映射表"
        print(f"  {t:<14} 出现 {c:>3} 条（{in_map}），其中因不含企业全名被过滤 {f} 条")

    print("\n【未映射类型（可考虑纳入）】")
    for t, c in sorted(unmapped_types.items(), key=lambda x: -x[1]):
        print(f"  {c:>4}  {t}")

    print("\nRESULT_JSON=" + json.dumps({
        "entities": len(active), "total_notices": total_notices,
        "all_types": all_types, "mapped": mapped_types,
        "unmapped": unmapped_types, "filtered_by_party": filtered_by_party,
        "per_entity": per_entity,
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
