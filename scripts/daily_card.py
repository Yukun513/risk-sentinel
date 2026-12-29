# -*- coding: utf-8 -*-
"""每日风险卡片入口（兼容旧定时脚本）：委托产出子 Agent 发送卡片。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.common.runtime import load_config  # noqa: E402
from src.subagents.output import agent as output_agent  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=None)
    ap.add_argument("--day", default="")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    cfg = load_config(args.config)
    res = output_agent.send_daily_card(cfg, day=args.day or None, dry_run=args.dry_run)
    print(f"card sent: day={res.get('day')} companies={res.get('companies')} no_new={res.get('no_new')} "
          f"mode={res.get('mode')} message_id={res.get('message_id')} dry_run={res.get('dry_run', False)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
