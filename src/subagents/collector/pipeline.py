# -*- coding: utf-8 -*-
"""采集侧统一入口：跑完「第一层快照 → 第二层明细」，只写本地 SQLite。

职责边界（严格遵守项目约定）：
- 本入口只负责把数据落到 SQLite 的三张表（factor_snapshot / factor_change_queue
  / factor_detail），**不写任何飞书表**；
- 飞书 T1/T2/T3/T6 由合作方的 registrar 子 Agent 读取本库后写入；
- 因此这里产出的数据必须是「可直接读、字段自解释」的，不要依赖本进程内状态。

跨机器可移植性（生产运行在合作方机器上）：
- 数据库路径、主体清单路径全部来自配置文件，代码内无任何绝对路径；
- 数据库文件及其父目录不存在时自动创建；
- 上游 aqc_* 表不存在时自动补建最小结构并降级，不中断整轮采集。

典型用法：
    python -m src.subagents.collector.pipeline            # 全流程
    python -m src.subagents.collector.pipeline --layer 1  # 只跑第一层
    python -m src.subagents.collector.pipeline --dry-run  # 只统计不落库
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.common import db as dbm  # noqa: E402
from src.common.runtime import ConfigError, load_config  # noqa: E402
from src.common.timeutil import now_cst  # noqa: E402
from src.subagents.collector import detail_layer  # noqa: E402
from src.subagents.collector import factor_store as store  # noqa: E402
from src.subagents.collector import snapshot_layer  # noqa: E402


def run_pipeline(cfg: dict, day: str = "", layer: str = "all",
                 limit: int = 200, dry_run: bool = False,
                 conn=None) -> dict:
    """执行采集全流程，返回各阶段统计。

    layer: "1"=仅快照 / "2"=仅明细 / "all"=两层顺序执行。
    第一层跑完才有表二索引，因此 layer="2" 通常需要当天已跑过第一层。
    """
    day = day or now_cst().strftime("%Y-%m-%d")
    own_conn = conn is None
    conn = conn or dbm.connect(cfg["db_path"])
    out: dict = {"day": day, "layer": layer, "db_path": cfg["db_path"]}
    try:
        # 建表先做一遍，保证任意子层单独运行也不会因缺表失败
        created = store.ensure_upstream_tables(conn)
        store.ensure_schema(conn)
        out["upstream_created"] = created

        if layer in ("1", "all"):
            out["layer1"] = snapshot_layer.collect_day(cfg, conn, day=day, dry_run=dry_run)

        if layer in ("2", "all"):
            if dry_run:
                out["layer2"] = detail_layer.fetch_day(
                    cfg, conn, day=day, limit=limit, dry_run=True)
            else:
                # 第一层已就地生成标量/名单型明细（状态已是 fetched），
                # 第二层只需处理仍需回源抓取的 records/signal 型索引。
                store.detect_changes(conn, day)
                out["layer2"] = detail_layer.fetch_day(
                    cfg, conn, day=day, limit=limit)

        out["summary"] = store.summary(conn, day)
        return out
    finally:
        if own_conn:
            conn.close()


def _print_human(out: dict) -> None:
    """打印人可读摘要，避免必须看 JSON 才能判断成败。"""
    print(f"日期      : {out['day']}")
    print(f"数据库    : {out['db_path']}")
    if out.get("upstream_created"):
        print(f"自动建表  : {', '.join(out['upstream_created'])}")

    l1 = out.get("layer1")
    if l1:
        print("\n[第一层 存量快照 → 表一]")
        print(f"  主体 {l1['entities']} 个 / 取到值 {l1['ok']} 项 / "
              f"源字段为空 {l1.get('empty_source', 0)} 项 / "
              f"第二层专属 {l1.get('l2_only', 0)} 项 / "
              f"无自动源 {l1['no_source']} 项 / 通道待接入 {l1.get('pending_wiring', 0)} 项 / "
              f"取数失败 {l1['failed']} 项")
        print(f"  写入 {l1['written']} 行"
              + ("（首轮基线，不产生变动）" if l1["baseline"] else ""))
        if l1["self_details"]:
            print(f"  就地生成表三明细 {l1['self_details']} 条（标量/名单型）")
        if l1.get("l2_only"):
            print("  说明：第二层专属 = 已接入但第一层无计数接口，值由第二层明细回填。")
        if l1.get("pending_wiring"):
            print("  说明：待接入项属「通道已具备但尚未接入」，不计入失败。")

    l2 = out.get("layer2")
    if l2:
        print("\n[第二层 按变动索引抓明细 → 表三]")
        print(f"  待处理索引 {l2['queued']} 条")
        print(f"  抓到明细 {l2['fetched']} 项 / 回源无条目 {l2['no_detail']} 项 / "
              f"失败 {l2['failed']} 项 / 转人工 {l2['skipped_no_source']} 项")
        print(f"  新增明细行 {l2['details']} 条")

    s = out.get("summary") or {}
    if s:
        print("\n[落库结果]")
        print(f"  表一 factor_snapshot      {s['snapshot_rows']} 行"
              f"（ok {s['snapshot_ok']} / baseline {s.get('snapshot_baseline', 0)} / "
              f"failed {s['snapshot_failed']} / no_source {s['snapshot_no_source']} / "
              f"empty_source {s.get('snapshot_empty', 0)}）")
        print(f"  表二 factor_change_queue  {s['queue_rows']} 行"
              f"（待处理 {s['queue_pending']}）")
        print(f"  表三 factor_detail        {s['detail_rows']} 行")


def main() -> int:
    import argparse

    ap = argparse.ArgumentParser(
        description="采集侧统一入口：35 因子快照 + 变动明细，仅写本地 SQLite")
    ap.add_argument("--config", default=None, help="配置文件路径，默认 config/runtime.json")
    ap.add_argument("--day", default="", help="运行日期 YYYY-MM-DD，默认今天")
    ap.add_argument("--layer", choices=("1", "2", "all"), default="all",
                    help="1=只跑第一层快照，2=只跑第二层明细，all=两层都跑")
    ap.add_argument("--limit", type=int, default=200, help="第二层单次最多处理索引数")
    ap.add_argument("--dry-run", action="store_true", help="只统计不落库")
    ap.add_argument("--json", action="store_true", help="输出 JSON 而非人读摘要")
    args = ap.parse_args()

    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        print(f"配置错误：{e}", file=sys.stderr)
        print("提示：可复制 config/config.example.json 为 config/runtime.json 后按需修改。",
              file=sys.stderr)
        return 2

    out = run_pipeline(cfg, day=args.day, layer=args.layer,
                       limit=args.limit, dry_run=args.dry_run)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        _print_human(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
