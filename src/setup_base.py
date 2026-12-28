# -*- coding: utf-8 -*-
"""风控哨兵·飞书多维表格一键幂等升级脚本（v2 三表结构）。

功能：
  1. 无损升级表 1「哨兵清单」：
     - 补齐画像列（信用代码 / 存续状态 / 爱企查自身风险 / 爱企查链接）
     - 补齐 9 列三态风险信号列（原 8 列 + 股权冻结，单选：有风险/无风险/未查成）
     - 补齐汇总列（最高风险等级 / 累计预警数 / 最近有效扫描）
     - 将「状态」列无损迁移为中文（监控中 / 暂停 / 移除，默认值「监控中」），
       保证之后只需在「企业名称」列新增一行即可自动进入监控
  2. 新建（或补齐）表 2「风险事件明细」（14 列，关联表 1）
  3. 新建（或补齐）表 3「待核查与渠道运维」（8 列，关联表 1）
  4. 将新生成的 events_table_id / ops_table_id 回写到本地 config.json

用法：
  python -X utf8 src/setup_base.py --dry-run   # 先预览将要执行的改动（不改 Base）
  python -X utf8 src/setup_base.py             # 正式执行升级
  python -X utf8 src/setup_base.py --config D:\\risk-sentinel\\config.json
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

DEFAULT_CONFIG_PATHS = [
    Path(os.environ["SENTINEL_CONFIG"]) if os.environ.get("SENTINEL_CONFIG") else None,
    Path(r"D:\risk-sentinel\config.json"),
    Path(__file__).resolve().parent.parent / "config.json",
]

# ---------- 公共单选选项定义 ----------

RISK_TRI_OPTIONS = [
    {"name": "有风险", "hue": "Red", "lightness": "Light"},
    {"name": "无风险", "hue": "Green", "lightness": "Light"},
    {"name": "未查成", "hue": "Yellow", "lightness": "Light"},
]

STATUS_CN_OPTIONS = [
    {"name": "监控中", "hue": "Green", "lightness": "Light"},
    {"name": "暂停", "hue": "Yellow", "lightness": "Light"},
    {"name": "移除", "hue": "Gray", "lightness": "Light"},
]

STATUS_MIGRATION_UNION_OPTIONS = STATUS_CN_OPTIONS + [
    {"name": "active", "hue": "Blue", "lightness": "Lighter"},
    {"name": "paused", "hue": "Orange", "lightness": "Lighter"},
    {"name": "removed", "hue": "Gray", "lightness": "Lighter"},
]

STATUS_OLD_TO_CN = {
    "active": "监控中",
    "paused": "暂停",
    "removed": "移除",
    "": "监控中",
}

RISK_COLUMNS_9 = [
    "破产",
    "被执行",
    "失信",
    "限高",
    "终本",
    "行政处罚",
    "欠税/税收违法",
    "经营异常",
    "股权冻结",
]

# ---------- 表 1「哨兵清单」期望补齐字段 ----------

TABLE1_EXTRA_FIELDS = [
    {"name": "信用代码", "type": "text", "description": "18位统一社会信用代码（系统自动补全，人工已填不覆盖）"},
    {
        "name": "存续状态",
        "type": "select",
        "multiple": False,
        "options": [
            {"name": "存续/在业", "hue": "Green", "lightness": "Light"},
            {"name": "注销", "hue": "Red", "lightness": "Light"},
            {"name": "吊销", "hue": "Red", "lightness": "Light"},
            {"name": "迁出/异常", "hue": "Orange", "lightness": "Light"},
            {"name": "未查成", "hue": "Gray", "lightness": "Light"},
        ],
    },
    {
        "name": "爱企查自身风险",
        "type": "number",
        "style": {"type": "plain", "precision": 0, "percentage": False, "thousands_separator": False},
        "description": "爱企查雷达最新 selfRiskTotal",
    },
    {
        "name": "爱企查链接",
        "type": "text",
        "style": {"type": "url"},
        "description": "爱企查企业详情直达链接",
    },
    *[
        {
            "name": col,
            "type": "select",
            "multiple": False,
            "options": RISK_TRI_OPTIONS,
            "description": "三态信号：有风险/无风险/未查成（留空=尚未扫描，空数据≠无风险）",
        }
        for col in RISK_COLUMNS_9
    ],
    {
        "name": "最高风险等级",
        "type": "select",
        "multiple": False,
        "options": [
            {"name": "P0", "hue": "Red", "lightness": "Light"},
            {"name": "P1", "hue": "Orange", "lightness": "Light"},
            {"name": "P2", "hue": "Yellow", "lightness": "Light"},
            {"name": "暂无", "hue": "Green", "lightness": "Light"},
        ],
    },
    {
        "name": "累计预警数",
        "type": "number",
        "style": {"type": "plain", "precision": 0, "percentage": False, "thousands_separator": False},
    },
    {
        "name": "最近有效扫描",
        "type": "datetime",
        "style": {"format": "yyyy/MM/dd HH:mm"},
    },
]


def build_table2_fields(watchlist_table_id: str) -> list[dict]:
    """表 2「风险事件明细」完整字段定义（首项为主字段）。"""
    return [
        {"name": "事件标题", "type": "text", "description": "如 [P0·破产程序] 企业名 - 案号"},
        {"name": "关联企业", "type": "link", "link_table": watchlist_table_id, "bidirectional": False},
        {
            "name": "预警等级",
            "type": "select",
            "multiple": False,
            "options": [
                {"name": "P0", "hue": "Red", "lightness": "Light"},
                {"name": "P1", "hue": "Orange", "lightness": "Light"},
                {"name": "P2", "hue": "Yellow", "lightness": "Light"},
            ],
        },
        {
            "name": "信号类型",
            "type": "select",
            "multiple": False,
            "options": [
                {"name": "破产程序", "hue": "Red", "lightness": "Light"},
                {"name": "债权人会议", "hue": "Red", "lightness": "Light"},
                {"name": "招募投资人", "hue": "Carmine", "lightness": "Light"},
                {"name": "失信", "hue": "Red", "lightness": "Light"},
                {"name": "终本", "hue": "Red", "lightness": "Light"},
                {"name": "股权冻结", "hue": "Red", "lightness": "Light"},
                {"name": "存续状态变更", "hue": "Red", "lightness": "Light"},
                {"name": "被执行", "hue": "Orange", "lightness": "Light"},
                {"name": "限高", "hue": "Orange", "lightness": "Light"},
                {"name": "大额行政处罚", "hue": "Orange", "lightness": "Light"},
                {"name": "风险总量变动", "hue": "Orange", "lightness": "Light"},
                {"name": "涉诉公告", "hue": "Yellow", "lightness": "Light"},
                {"name": "行政处罚", "hue": "Yellow", "lightness": "Light"},
                {"name": "欠税/税收违法", "hue": "Orange", "lightness": "Light"},
                {"name": "经营异常", "hue": "Yellow", "lightness": "Light"},
                {"name": "股权出质", "hue": "Blue", "lightness": "Lighter"},
            ],
        },
        {"name": "案号/文号", "type": "text", "description": "标准化案号，用于按案件串链"},
        {"name": "涉及金额", "type": "text", "description": "保留原始单位文本"},
        {"name": "关键摘要", "type": "text", "description": "决定性字段与官方原文节选"},
        {"name": "行动提示", "type": "text", "description": "处置建议"},
        {
            "name": "数据来源",
            "type": "select",
            "multiple": True,
            "options": [
                {"name": "破产网(pccz)", "hue": "Blue", "lightness": "Lighter"},
                {"name": "法院公告网(rmfygg)", "hue": "Wathet", "lightness": "Lighter"},
                {"name": "爱企查", "hue": "Purple", "lightness": "Lighter"},
                {"name": "执行网(zxgk)", "hue": "Red", "lightness": "Lighter"},
                {"name": "信用中国", "hue": "Orange", "lightness": "Lighter"},
            ],
        },
        {"name": "原文链接", "type": "text", "style": {"type": "url"}},
        {"name": "首见时间", "type": "datetime", "style": {"format": "yyyy/MM/dd HH:mm"}},
        {
            "name": "处理状态",
            "type": "select",
            "multiple": False,
            "default_value": ["待核实"],
            "options": [
                {"name": "待核实", "hue": "Orange", "lightness": "Light"},
                {"name": "跟进中", "hue": "Blue", "lightness": "Light"},
                {"name": "已闭环", "hue": "Green", "lightness": "Light"},
                {"name": "误报忽略", "hue": "Gray", "lightness": "Light"},
            ],
        },
        {"name": "处置备注", "type": "text", "description": "人工维护，程序不覆盖"},
        {"name": "信号指纹", "type": "text", "description": "系统内部 norm_key，视图中可隐藏"},
    ]


def build_table3_fields(watchlist_table_id: str) -> list[dict]:
    """表 3「待核查与渠道运维」完整字段定义（首项为主字段）。"""
    return [
        {"name": "任务摘要", "type": "text"},
        {
            "name": "任务类型",
            "type": "select",
            "multiple": False,
            "options": [
                {"name": "异动待核查", "hue": "Orange", "lightness": "Light"},
                {"name": "凭据续期", "hue": "Red", "lightness": "Light"},
                {"name": "采集异常", "hue": "Yellow", "lightness": "Light"},
            ],
        },
        {"name": "关联企业", "type": "link", "link_table": watchlist_table_id, "bidirectional": False},
        {
            "name": "涉及渠道",
            "type": "select",
            "multiple": False,
            "options": [
                {"name": "爱企查", "hue": "Purple", "lightness": "Lighter"},
                {"name": "执行网(zxgk)", "hue": "Red", "lightness": "Lighter"},
                {"name": "信用中国", "hue": "Orange", "lightness": "Lighter"},
                {"name": "破产网", "hue": "Blue", "lightness": "Lighter"},
                {"name": "法院公告网", "hue": "Wathet", "lightness": "Lighter"},
            ],
        },
        {"name": "快速核查链接", "type": "text", "style": {"type": "url"}},
        {
            "name": "当前状态",
            "type": "select",
            "multiple": False,
            "default_value": ["待处理"],
            "options": [
                {"name": "待处理", "hue": "Red", "lightness": "Light"},
                {"name": "处理中", "hue": "Blue", "lightness": "Light"},
                {"name": "已完成", "hue": "Green", "lightness": "Light"},
                {"name": "已自动补查", "hue": "Gray", "lightness": "Light"},
            ],
        },
        {
            "name": "创建时间",
            "type": "datetime",
            "style": {"format": "yyyy/MM/dd HH:mm"},
            "default_value": {"$slot": "record_created_time"},
        },
        {"name": "处理说明", "type": "text"},
    ]


# ---------- lark-cli 调用封装（node 直调 + bot→user 兜底） ----------


class LarkRunner:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.profile = cfg.get("bot_profile") or "sentinel"
        self.base_cmd = self._resolve_cmd(cfg.get("lark_cli", ""))

    @staticmethod
    def _resolve_cmd(lark_cli_path: str) -> list[str]:
        """优先 node 直调 run.js，彻底规避 Windows .cmd shim 破坏 JSON/引号参数。"""
        if lark_cli_path:
            p = Path(lark_cli_path)
            run_js = p.parent / "node_modules" / "@larksuite" / "cli" / "scripts" / "run.js"
            if run_js.exists():
                return ["node", str(run_js)]
            return [lark_cli_path]
        return ["lark-cli"]

    def call(self, args: list[str], as_identity: str = "bot", cwd: Path | None = None) -> dict:
        cmd = [*self.base_cmd, *args, "--as", as_identity, "--profile", self.profile]
        if "--json" not in args:  # 写操作已用 --json 传 payload，勿再追加
            cmd.append("--json")
        r = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            cwd=str(cwd) if cwd else None,
        )
        out = (r.stdout or "").strip()
        if not out:
            return {"ok": False, "error": {"message": (r.stderr or "empty output")[:500]}}
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            return {"ok": False, "error": {"message": f"non-JSON stdout: {out[:400]}"}}

    def call_fallback(self, args: list[str], cwd: Path | None = None) -> dict:
        """先 bot 身份；遇到 scope/权限未发版错误自动切 user 身份重试。"""
        r = self.call(args, "bot", cwd=cwd)
        if r.get("ok"):
            return r
        err = json.dumps(r.get("error", {}), ensure_ascii=False)
        if any(k in err for k in ("scope", "99991672", "99991661", "99991668", "permission", "Forbidden")):
            return self.call(args, "user", cwd=cwd)
        return r


# ---------- 辅助解析 ----------


def resolve_config_path(cli_path: str | None) -> Path:
    if cli_path:
        return Path(cli_path)
    for p in DEFAULT_CONFIG_PATHS:
        if p and p.exists():
            return p
    raise FileNotFoundError("找不到 config.json，请通过 --config 指定路径")


def extract_items(resp: dict, *keys: str) -> list[dict]:
    data = resp.get("data")
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in (*keys, "items", "tables", "fields", "list"):
            v = data.get(k)
            if isinstance(v, list):
                return v
    return []


def extract_table_id(resp: dict) -> str | None:
    data = resp.get("data") or {}
    if isinstance(data, dict):
        if data.get("table_id"):
            return data["table_id"]
        if data.get("id"):
            return data["id"]
        tbl = data.get("table")
        if isinstance(tbl, dict):
            return tbl.get("table_id") or tbl.get("id")
    return None


def list_tables(lark: LarkRunner, base_token: str) -> dict[str, dict]:
    r = lark.call_fallback(["base", "+table-list", "--base-token", base_token])
    if not r.get("ok"):
        raise RuntimeError(f"+table-list failed: {json.dumps(r, ensure_ascii=False)[:400]}")
    result = {}
    for item in extract_items(r, "tables"):
        name = item.get("name") or item.get("table_name") or ""
        tid = item.get("table_id") or item.get("id") or ""
        if name:
            result[name] = {"id": tid, "raw": item}
    return result


def list_fields(lark: LarkRunner, base_token: str, table_id: str) -> dict[str, dict]:
    r = lark.call_fallback(["base", "+field-list", "--base-token", base_token, "--table-id", table_id])
    if not r.get("ok"):
        raise RuntimeError(f"+field-list({table_id}) failed: {json.dumps(r, ensure_ascii=False)[:400]}")
    result = {}
    for item in extract_items(r, "fields"):
        name = item.get("name") or item.get("field_name") or ""
        fid = item.get("field_id") or item.get("id") or ""
        if name:
            result[name] = {"id": fid, "raw": item}
    return result


def fetch_all_records(lark: LarkRunner, base_token: str, table_id: str) -> list[dict]:
    records, offset = [], 0
    while True:
        r = lark.call_fallback([
            "base", "+record-list",
            "--base-token", base_token,
            "--table-id", table_id,
            "--limit", "200",
            "--offset", str(offset),
        ])
        if not r.get("ok"):
            raise RuntimeError(f"+record-list failed: {json.dumps(r, ensure_ascii=False)[:400]}")
        d = r.get("data", {})
        rows = d.get("data") if isinstance(d.get("data"), list) else None
        if rows is None:
            records.extend(d.get("items") or d.get("records") or [])
        else:
            names = d.get("fields") or []
            rids = d.get("record_id_list") or []
            for i, arr in enumerate(rows):
                records.append({
                    "record_id": rids[i] if i < len(rids) else None,
                    "fields": dict(zip(names, arr)),
                })
        if not d.get("has_more"):
            break
        offset += 200
    return records


def batch_update_status(lark: LarkRunner, base_token: str, table_id: str,
                        field_name: str, updates: dict[str, str]) -> None:
    if not updates:
        return
    rids = list(updates.keys())
    with tempfile.TemporaryDirectory() as tmp:
        tmpdir = Path(tmp)
        for i in range(0, len(rids), 50):
            chunk = rids[i:i + 50]
            payload = {"update_records": {rid: {field_name: [updates[rid]]} for rid in chunk}}
            pf = tmpdir / "upd.json"
            pf.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            r = lark.call_fallback(
                [
                    "base", "+record-batch-update",
                    "--base-token", base_token,
                    "--table-id", table_id,
                    "--json", f"@{pf.name}",
                ],
                cwd=tmpdir,
            )
            if not r.get("ok"):
                raise RuntimeError(f"+record-batch-update failed: {json.dumps(r, ensure_ascii=False)[:400]}")
            time.sleep(0.5)


def ensure_fields(lark: LarkRunner, base_token: str, table_id: str,
                  existing: dict[str, dict], desired: list[dict],
                  label: str, dry_run: bool) -> list[str]:
    missing = [f for f in desired if f["name"] not in existing]
    if not missing:
        print(f"  [OK] {label}: 所有目标字段均已存在，无需新增")
        return []
    names = [f["name"] for f in missing]
    print(f"  [ADD] {label}: 将新增 {len(missing)} 列 -> {', '.join(names)}")
    if dry_run:
        return names
    r = lark.call_fallback([
        "base", "+field-create",
        "--base-token", base_token,
        "--table-id", table_id,
        "--json", json.dumps(missing, ensure_ascii=False),
    ])
    if not r.get("ok"):
        raise RuntimeError(f"+field-create({label}) failed: {json.dumps(r, ensure_ascii=False)[:500]}")
    print(f"  [DONE] {label}: 新增完成")
    return names


def migrate_status_to_chinese(lark: LarkRunner, base_token: str, table_id: str,
                              existing_fields: dict[str, dict], dry_run: bool) -> None:
    """无损将表 1「状态」列从 active/paused/removed 迁移为中文 监控中/暂停/移除 + 默认值「监控中」。"""
    status_name = "状态" if "状态" in existing_fields else ("监控状态" if "监控状态" in existing_fields else None)
    if not status_name:
        print("  [ADD] 表 1 缺少「状态」列，将直接创建中文版（默认=监控中）")
        if not dry_run:
            spec = {
                "name": "状态",
                "type": "select",
                "multiple": False,
                "default_value": ["监控中"],
                "options": STATUS_CN_OPTIONS,
            }
            r = lark.call_fallback([
                "base", "+field-create",
                "--base-token", base_token,
                "--table-id", table_id,
                "--json", json.dumps(spec, ensure_ascii=False),
            ])
            if not r.get("ok"):
                raise RuntimeError(f"create 状态 failed: {json.dumps(r, ensure_ascii=False)[:400]}")
        return

    field_info = existing_fields[status_name]
    fid = field_info["id"]
    raw = field_info["raw"]
    cur_opts = [o.get("name") for o in (raw.get("options") or []) if isinstance(o, dict)]
    cur_default = raw.get("default_value")
    target_opt_names = [o["name"] for o in STATUS_CN_OPTIONS]

    if set(cur_opts) == set(target_opt_names) and cur_default == ["监控中"]:
        print(f"  [OK] 「{status_name}」列已是中文选项且默认=监控中，跳过迁移")
        return

    print(f"  [MIGRATE] 「{status_name}」列将执行三步无损中文化迁移（当前选项: {cur_opts} -> {target_opt_names}，默认=监控中）")
    if dry_run:
        return

    # 第 1 步：并集选项（保留旧值不丢失）+ 设置默认值
    union_spec = {
        "name": status_name,
        "type": "select",
        "multiple": False,
        "default_value": ["监控中"],
        "options": STATUS_MIGRATION_UNION_OPTIONS,
    }
    r1 = lark.call_fallback([
        "base", "+field-update",
        "--base-token", base_token,
        "--table-id", table_id,
        "--field-id", fid,
        "--json", json.dumps(union_spec, ensure_ascii=False),
        "--yes",
    ])
    if not r1.get("ok"):
        raise RuntimeError(f"status step1 union failed: {json.dumps(r1, ensure_ascii=False)[:400]}")
    time.sleep(1.0)

    # 第 2 步：把现有记录中的 active/paused/removed/留空 批量改写为中文
    records = fetch_all_records(lark, base_token, table_id)
    to_update: dict[str, str] = {}
    for rec in records:
        rid = rec.get("record_id")
        if not rid:
            continue
        val = rec.get("fields", {}).get(status_name)
        if isinstance(val, list):
            val = val[0] if val else ""
        s = str(val or "").strip()
        if s in STATUS_OLD_TO_CN:
            to_update[rid] = STATUS_OLD_TO_CN[s]
    if to_update:
        print(f"  [MIGRATE] 批量回写 {len(to_update)} 条已有记录的状态为中文...")
        batch_update_status(lark, base_token, table_id, status_name, to_update)
        time.sleep(1.0)

    # 第 3 步：收口为纯中文选项
    final_spec = {
        "name": status_name,
        "type": "select",
        "multiple": False,
        "default_value": ["监控中"],
        "options": STATUS_CN_OPTIONS,
    }
    r3 = lark.call_fallback([
        "base", "+field-update",
        "--base-token", base_token,
        "--table-id", table_id,
        "--field-id", fid,
        "--json", json.dumps(final_spec, ensure_ascii=False),
        "--yes",
    ])
    if not r3.get("ok"):
        raise RuntimeError(f"status step3 finalize failed: {json.dumps(r3, ensure_ascii=False)[:400]}")
    print(f"  [DONE] 「{status_name}」列无损中文化迁移完成")


def ensure_table(lark: LarkRunner, base_token: str, tables: dict[str, dict],
                 table_name: str, fields: list[dict], dry_run: bool) -> str | None:
    if table_name in tables:
        tid = tables[table_name]["id"]
        print(f"\n[表已存在] {table_name} ({tid})，检查字段完整性...")
        existing = list_fields(lark, base_token, tid)
        ensure_fields(lark, base_token, tid, existing, fields, table_name, dry_run)
        return tid

    print(f"\n[新建表] {table_name}（共 {len(fields)} 列）")
    if dry_run:
        print(f"  [DRY-RUN] 字段: {', '.join(f['name'] for f in fields)}")
        return None

    r = lark.call_fallback([
        "base", "+table-create",
        "--base-token", base_token,
        "--name", table_name,
        "--fields", json.dumps(fields, ensure_ascii=False),
    ])
    if not r.get("ok"):
        raise RuntimeError(f"+table-create({table_name}) failed: {json.dumps(r, ensure_ascii=False)[:500]}")
    tid = extract_table_id(r)
    if not tid:
        time.sleep(1.0)
        refreshed = list_tables(lark, base_token)
        tid = refreshed.get(table_name, {}).get("id")
    print(f"  [DONE] {table_name} 创建成功 -> table_id={tid}")
    return tid


def main() -> None:
    parser = argparse.ArgumentParser(description="风控哨兵飞书多维表格 v2 一键幂等升级")
    parser.add_argument("--config", help="config.json 路径")
    parser.add_argument("--dry-run", action="store_true", help="仅预览计划变更，不实际写入飞书")
    args = parser.parse_args()

    cfg_path = resolve_config_path(args.config)
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    base_token = cfg.get("base_token")
    watchlist_tid = cfg.get("base_table_id")
    if not base_token or not watchlist_tid:
        raise RuntimeError("config.json 缺少 base_token 或 base_table_id")

    mode = "DRY-RUN 预览" if args.dry_run else "正式执行"
    print(f"=== 风控哨兵多维表格升级 ({mode}) ===")
    print(f"config: {cfg_path}")
    print(f"base_token: {base_token} | 表1 table_id: {watchlist_tid}")

    lark = LarkRunner(cfg)
    tables = list_tables(lark, base_token)
    tbl_summary = ", ".join(f"{k}({v['id']})" for k, v in tables.items())
    print(f"当前 Base 已有数据表: {tbl_summary}")

    # 1. 升级表 1「哨兵清单」
    print(f"\n[升级表 1] 哨兵清单 ({watchlist_tid})")
    t1_fields = list_fields(lark, base_token, watchlist_tid)
    print(f"  现有字段 ({len(t1_fields)}): {', '.join(t1_fields.keys())}")
    ensure_fields(lark, base_token, watchlist_tid, t1_fields, TABLE1_EXTRA_FIELDS, "哨兵清单", args.dry_run)
    migrate_status_to_chinese(lark, base_token, watchlist_tid, t1_fields, args.dry_run)

    # 2. 创建/补齐表 2「风险事件明细」
    t2_id = ensure_table(lark, base_token, tables, "风险事件明细",
                         build_table2_fields(watchlist_tid), args.dry_run)

    # 3. 创建/补齐表 3「待核查与渠道运维」
    t3_id = ensure_table(lark, base_token, tables, "待核查与渠道运维",
                         build_table3_fields(watchlist_tid), args.dry_run)

    # 4. 回写 table_id 到本地 config.json
    if not args.dry_run:
        changed = False
        if t2_id and cfg.get("events_table_id") != t2_id:
            cfg["events_table_id"] = t2_id
            changed = True
        if t3_id and cfg.get("ops_table_id") != t3_id:
            cfg["ops_table_id"] = t3_id
            changed = True
        if changed:
            cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"\n[DONE] 已回写 events_table_id={t2_id}, ops_table_id={t3_id} 到 {cfg_path}")

    print("\n=== 全部完成 ===")
    if args.dry_run:
        print("以上为预览结果，未对飞书多维表做任何修改。确认无误后去掉 --dry-run 再运行即可。")


if __name__ == "__main__":
    main()
