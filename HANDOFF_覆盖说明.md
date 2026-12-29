# 覆盖交接说明（2026-12-28 18:00）

## 做了什么

用户决定放弃自研的 `risk-sentinel` 代码，整体覆盖为朱紫怡的 `cashcan-capital/risk-monitor`。

- **备份位置**：`D:\risk-sentinel-backup-20261228`（项目外，含 chrome-profiles 登录态 97M、sentinel.db、原 config.json、原 agent/ 文档、skill/、docs/、research/）
- **原代码**：按用户指示直接删除，仅存于备份 + git 历史（最后提交 `977f30b`）

## 当前项目结构（= 朱紫怡仓库）

```
src/common/          db.py runtime.py timeutil.py
src/main_agent/      cli.py orchestrator.py
src/subagents/       collector/(bankruptcy,auction,base) normalizer/events.py
                     rules/engine.py notifier/feishu.py
scripts/             collect_commercial, collect_tyc_basic, collect_aiqicha_details,
                     daily_diff, update_t5_basic, rebuild_base_v1/v2/v3,
                     apply_v2/v3_changes, register_coverage, run_daily.bat
config/              config.example.json（模板）
data/                entities.json（31 家朗基系）
tests/               test_mvp.py（8 个单测）
```

## 验证结果

- `python -m unittest discover -s tests`：**8 passed**
- `python -X utf8 -m src.main_agent.cli run --mode dry-run`：CLI 正常，31 家主体加载，两源报 `status=failed / db not found`（按设计失败可见，非静默）

## 已补的本地文件

`config/runtime.json`（被 gitignore，属本地文件），填入真实表 ID：
- base_token `AqycbtJf6aTxe1sWVDLcKIh8nVe`
- t1 `tblZqMYe4FZBCGG1` / t2 `tblbaSUefWWasPmB` / t3 `tbllN2u9z1rrzUaC`
- t4 `tbl1g8omAIStHf7Q` / t5 `tblDmR8yEGWCCSyf` / t6 `tbltlMVBPPW8oDSx`
- sources 改指向 `data/source/`（原写死 `e:/work_file/...`，本机 E 盘不存在）

## 待办（覆盖后必须处理）

1. **源数据库缺失**：`data/source/bankruptcy.db`（破产爬虫库）与 `data/source/ali_assets.db`（拍卖爬虫库）本机均无，她的代码原本指向 `E:\work_file\...`。需确认这两个库是否还在这台机器上，否则采集链路跑不出数据。
2. **scripts/ 依赖 data/coverage_raw.json**：`daily_diff.py`、`register_coverage.py`、`update_t5_basic.py` 都读它，该文件被 gitignore 且仓库里没有。商业源采集链路目前无法运行，需先跑 `collect_commercial.py`（依赖 CDP 9222 已登录 Chrome）。
3. **死代码**：`rebuild_base.py` / `rebuild_base_v2.py` / `rebuild_base_v3.py` / `apply_v2_changes.py` / `apply_v3_changes.py` 是一次性改表结构脚本；`register_coverage.py` 硬编码的 `tbl366VuoIaZaeNd` / `tbl2iJGytF63irTl` / `tblKibtEts0e8xOQ` 指向已不存在的旧 Base。
4. **原调度未清理**：本机 schtasks 里仍有 10 个 Sentinel* 任务（SentinelPccz0930、SentinelRmfygg1030、SentinelAiqicha1130、SentinelDailyDigest 等），指向已删除的 `src/run_task.py`，会每日报错。需确认是否 `schtasks /delete` 清除。
5. **README 声称的飞书 Base 与真实不同**：她 README 写 `https://your-tenant.feishu.cn/base/<BASE_TOKEN>` 且说 T1/T3/T6/T7，实际现网是 T1–T6 + 真实 tenant `vzyjg03bu3.feishu.cn`。
