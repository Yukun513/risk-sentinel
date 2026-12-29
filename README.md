# 合作主体风险监测 Agent

按《合作主体工商与司法风险监测 Agent PRD v1.2》实现的监测流水线。当前已接通**在线采集三源**（破产重整案件信息网 / 人民法院公告网 / 爱企查），事件写入飞书台账 T2 异常总表与 T6 数据源表。

> 代码基线：朱紫怡 `cashcan-capital/risk-monitor`（2026-12-28 覆盖导入）。
> 在线采集器移植自哨兵已验证实现，改造为 `RawItem` 契约下的纯适配器。

飞书台账：https://vzyjg03bu3.feishu.cn/base/AqycbtJf6aTxe1sWVDLcKIh8nVe

---

## 1. 现在能做什么

**采集（三源在线）**

| 源 | 方式 | 产出 | 说明 |
|---|---|---|---|
| pccz 破产重整案件信息网 | 逐企业按名称搜索（cbt） | 破产类公告 | 每页 10 条，翻页 ≤5；标题须含企业名 |
| rmfygg 人民法院公告网 | 逐企业搜索（searchContent） | 破产/诉讼类公告 | 每页 15 条，按公告类型过滤噪声 |
| aiqicha 爱企查 | 搜索页 SSR 取总量（requests + 登录 cookie） | 存续状态变更 / 风险总量变动 | 明细需 VIP，只做总量 delta |

**处理与落库**

- 主体匹配：按 T1 名称/别名子串匹配，取最长命中，短名（<4 字）不参与，避免误判；
- 事件分类：一级对齐台账 8 个选项（破产/股权变更/司法执行/主体资格/税务/信用/担保抵押/其他）；
- 判级：按事件二级归类 P0–P3，不按采集源；
- 幂等：`norm_key = 主体|来源|源ID`，SQLite 主键约束，重复跑不产生第二行；
- 证据：每个事件落 `data/evidence/<hash>.json`（标题、链接、案号、法院、原始 detail）；
- 写台账：T2 明细行 + T6 查询留痕，写入前先过字段白名单。

**限频纪律**（`src/common/pace.py`）

- 查询间隔默认 20s，连续 2 家无效页即停手（判定站点异常/被拦）；
- 日配额上限默认 60 次查询，超限顺延次日；
- **空结果 ≠ 无风险**：零结果只记「采集 0 条」，不推断无风险。

## 2. 运行

```bash
# 单元测试
C:/Python314/python -X utf8 -m unittest discover -s tests -v

# 干跑（默认三源，只跑前 2 家主体便于联调）
C:/Python314/python -X utf8 -m src.main_agent.cli run --mode dry-run --limit-entities 2 --show 10

# 只跑单个源
C:/Python314/python -X utf8 -m src.main_agent.cli run --sources rmfygg --limit-entities 1

# 真跑并写飞书 T2 + T6（T2 是主通道）
C:/Python314/python -X utf8 -m src.main_agent.cli run --feishu

# 改写到 T3 每日新增表（仅留痕用）
C:/Python314/python -X utf8 -m src.main_agent.cli run --feishu --table t3

# 发送摘要消息（T7 未配置时自动跳过，不阻断）
C:/Python314/python -X utf8 -m src.main_agent.cli run --report

# 本地统计
C:/Python314/python -X utf8 -m src.main_agent.cli stats
```

> 生产解释器为 `C:\Python314\python`（已装 requests / playwright）。bash 默认 python 无 requests，测试务必用完整路径。

## 3. 目录

```
config/runtime.json          运行时配置（路径、源、限频、飞书表 ID）——gitignore
config/config.example.json   配置样例（脱敏）
data/entities.json           T1 主体清单（31 家，含信用代码/主体类别/与我方关系）
data/risk_monitor.db         本地事件库 + aqc_snapshot 快照（gitignore）
data/evidence/               事件证据文件（gitignore）
src/main_agent/              主 Agent：编排、run 记录、统计
src/main_agent/cli.py        命令行入口
src/subagents/collector/     采集适配器
  base.py                      RawItem / CollectResult 契约
  pccz_adapter.py              破产重整案件信息网（在线）
  rmfygg_adapter.py            人民法院公告网（在线）
  aiqicha_adapter.py           爱企查（在线，含快照 delta）
  bankruptcy_adapter.py        破产爬虫库（本地只读）
  auction_adapter.py           拍卖爬虫库（本地只读）
src/subagents/normalizer/    主体匹配、事件分类、幂等键
src/subagents/rules/         分级规则兜底
src/subagents/notifier/      飞书写入（T2/T3/T6/T7）
src/common/                  配置、SQLite、限频、时间
tests/                       单测（test_mvp 8 + test_porting 18 + test_integration_fixes 14 + test_scripts_config 5 = 45 项）
```

## 4. 适配器契约

两类适配器签名不同，由 `orchestrator.ADAPTERS` 的 `kind` 区分：

```python
# db 型：只读本地爬虫库
collect(db_path: str, since_days: int) -> CollectResult

# live 型：在线采集，可读写本地快照
collect(cfg, entities, pace, conn=None, today="") -> CollectResult
```

两者都只产出 `RawItem`，**不判级、不写台账**——判级在 normalizer，落库在 orchestrator。

`RawItem` 字段：`source / source_id / title / occur_date / url / amount / case_no / court / raw_text / extra`

## 5. 设计约束

- **只读源库**：本地爬虫库以 `mode=ro` 打开，不写源库；
- **唯一写本地库的适配器**：aiqicha 需读写 `aqc_snapshot` 做跨运行 delta 比对（快照与事件同事务提交，幂等键含变动前后值）；
- **字段白名单**：飞书对多余字段报错、对缺失/改名列**静默不写**，故写前必须比对现网字段；
- **select 只喂合法选项**：T3 无「信用」一级选项，写 T3 时降级为「其他」（T2 保留「信用」）；
- **不覆盖外部行**：T2 里外部「汇总行」与本系统「明细行」共存，本系统只追加明细，不重算汇总；
- **失败可见**：源不可达/解析失败 → `status=failed` 并记 error，不静默跳过；
- **空结果不推断**：零结果只记数量，不写「无风险」。

## 6. 台账字段口径（2026-12-28 实测）

| 表 | 字段数 | 关键字段 |
|---|---|---|
| T2 异常总表 | 23 | 事件ID(自动) / 企业名称 / 事件一级 / 事件二级 / 事件摘要 / 严重度 / 案号·文号 / 法院·机关 / 备注 |
| T3 每日新增 | 14 | 日期 / 企业名称 / 事件一级(7 选项) / 事件二级 / 事件摘要 / 严重度 / 原文链接 |
| T6 数据源 | 15 | 记录ID(自动) / 查询时间 / 数据源 / 企业名称 / 值·摘要 / 查询结果 / 结论来源 |

`备注` 列区分两类行：外部汇总行含「汇总行」字样，本系统明细行固定写 `哨兵自动写入｜来源：xxx`。

## 7. 测试结果（2026-12-29 更新）

- 单测：45 项全部通过（含旧库自动迁移、T2 主体属性落库、T6 口径、多表同步、同日多次 delta 幂等、翻页限频与日配额持久化、scripts 去硬编码）；
- rmfygg 实测：朗基地产 21 条公告全命中，案号提取正常；
- pccz 实测：cbt 参数有效（已知破产企业命中 10 条），朗基两家确无破产公告；
- aiqicha 实测：登录态有效（`logged_in:1`），首扫建基线不产事件，改快照后正确检出 +3；
- T2 真写：单行写入 → 逐字段回读全部一致 → 测试行已删除（rev 147）；
- 幂等：首跑 21 条，复跑 `new=0, dup=21`。

## 8. 已知缺口

1. **本地源库缺失**：`data/source/{bankruptcy.db, ali_assets.db}` 不存在，两个 db 型适配器默认不启用（不影响三源在线采集）；`orchestrator.DEFAULT_SOURCES` 已只含在线三源。
2. **T7 未建**：`config.runtime.json` 的 `tables.t7` 为空，`send_report` 会跳过写 T7 并返回提示，不抛错。
3. **aiqicha 无明细**：免费账号查不到司法明细，只能做总量 delta；明细归因需人工登录核查。
4. **`scripts/` 已统一从 `config/runtime.json` 读配置**（公共模块 `scripts/common_cfg.py`，支持 `--config` 或环境变量 `RISK_CONFIG`）：
   - 表 ID / Base token / `--as` 身份不再写死，全部取自 `feishu.tables` / `feishu.base_token` / `feishu.identity`；
   - CDP 地址取自 `sources.cdp_url`（默认 `http://127.0.0.1:9222`，可被 `--cdp` 或 `RISK_CDP_URL` 覆盖）；
   - `run_daily.bat` 已改为按脚本所在目录定位仓库并运行新流水线（`cli run --feishu`），可用 `RISK_PYTHON` / `RISK_CONFIG` 覆盖解释器与配置路径；
   - 注意口径：`register_coverage.py` 面向旧版「35 标签总表 / 查询核验表」，需显式传 `--t1-id/--t3-id`（或配 `feishu.tables.legacy_t1/legacy_t3`）；`apply_v2/v3`、`rebuild_base*` 为一次性改表/重建脚本（会改表删表），重建脚本默认**不删旧 Base**，只有显式设置 `RISK_OLD_BASE_TOKEN` 才删，且生成后需人工核对并把小写键 `tables` 同步回 `runtime.json`；
   - 采集类旧脚本（`collect_commercial.py` 等）仍依赖 `data/coverage_raw.json` 和 CDP 浏览器登录态，与新 `RawItem` 流水线分开使用。
5. **计划任务**：如曾注册 `Sentinel*` 计划任务，需手动核查残留：`schtasks /query /fo LIST | findstr Sentinel`。

## 9. 下一步

1. 补齐本地源库或正式废弃 db 型适配器；
2. LLM 研判：仅做抽取/摘要，失败标「未研判」；
3. 卡片推送：P0 即时 + 18:00 日报 + 周五周报；
4. 会话管理器：信用中国 / 执行网 / 裁判文书网 / gsxt / 中登网；
5. 规则完善：组合信号、静默期、T8/T9 快照回测。
