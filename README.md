# 合作主体风险监测 Agent

按《合作主体工商与司法风险监测 Agent PRD v1.2》实现的监测流水线。当前已接通**在线采集三源**（破产重整案件信息网 / 人民法院公告网 / 爱企查），事件二级统一对齐 T1 企业总表的 **35 个风险因子**；`--feishu` 写入 **T2 异常总表（事件明细）+ T1 企业总表（35 个因子列与汇总列）+ T6 查询留痕**。

> 代码基线：朱紫怡 `cashcan-capital/risk-monitor`（2026-12-28 覆盖导入）。
> 在线采集器移植自哨兵已验证实现，改造为 `RawItem` 契约下的纯适配器。

飞书台账：https://vzyjg03bu3.feishu.cn/base/AqycbtJf6aTxe1sWVDLcKIh8nVe

---

## 1. 现在能做什么

**采集（三源在线）**

| 源 | 方式 | 产出 | 说明 |
|---|---|---|---|
| pccz 破产重整案件信息网 | 逐企业按名称搜索（cbt） | `26 破产申请` / `27 破产受理重整清算` | 每页 10 条，翻页 ≤5；标题须含企业名；节点严重度 P0/P1 保留，细节点名存 `detail.sub_type` |
| rmfygg 人民法院公告网 | 逐企业搜索（searchContent） | `17 立案信息` / `18 开庭公告` / `19 裁判文书` / `20 被执行人` / `25 司法拍卖` / 破产组 `26/27` | 每页 15 条；剔除公示催告、送达公告等非 35 因子类型 |
| aiqicha 爱企查 | 搜索 + `/detail/basicAllDataAjax` + `/details/*Ajax`（requests + cookie + `aqc_ssr` 签名） | `01–09` 工商快照 diff、`10` 经营状态、`11` 经营异常、`24` 股权冻结、`28` 股权出质明细新增；另把 `32` 对外投资存量写入 T1 | 首扫只建基线不产事件；工商变更明细列表免费额度为 0，改用当前值/名单快照 diff；防蜜罐假数据（必带 `aqc_ssr` 头并核对 `unifiedCode`） |

**处理与落库**

- 主体匹配：按 T1 名称/别名子串匹配，取最长命中，短名（<4 字）不参与，避免误判；
- 事件分类：一级对齐台账 8 个选项（破产/股权变更/司法执行/主体资格/税务/信用/担保抵押/其他）；二级统一为 T1 列名格式（`01 企业名称变更` … `35 评级下调/实控人风险`），映射字典在 `src/subagents/normalizer/factors.py`；
- 判级：按具体事项节点与因子定级 P0–P3（如破产受理/清算 P0、重整草案 P1、裁判文书 P2）；无法归入 35 因子的信号（如爱企查无法归因的风险总数变动）不写入 T2 污染口径；
- 幂等：`norm_key = 主体|来源|源ID`，SQLite 主键约束，重复跑不产生第二行；
- 证据：每个事件落 `data/evidence/<hash>.json`（标题、链接、案号、法院、原始 detail）；
- 写台账：T2 明细行 + T1 35 因子列/汇总列 + T6 查询留痕，写入前先过字段白名单。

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

# 真跑并写飞书 T2 明细 + T1 35因子列/汇总 + T6 留痕（日常定时任务 run_daily.bat 走这条）
C:/Python314/python -X utf8 -m src.main_agent.cli run --feishu

# --feishu 但暂不更新 T1 / 指定 T1 策略
C:/Python314/python -X utf8 -m src.main_agent.cli run --feishu --no-t1
C:/Python314/python -X utf8 -m src.main_agent.cli run --feishu --t1-mode accumulate --t1-stock-policy max

# 不采集、只用本地库更新 T1（先只读 dry-run 预览，确认后再去 --dry-run 真写）
C:/Python314/python -X utf8 -m src.main_agent.cli sync-t1 --dry-run
C:/Python314/python -X utf8 -m src.main_agent.cli sync-t1

# 改写到 T3 每日新增表（仅留痕用，仍会同时更新 T1 与 T6）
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
tests/                       单测（共 59 项，含 factors/T1/aiqicha 工商快照回归）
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
| T1 企业总表 | 55 | `01 企业名称变更`…`35 评级下调/实控人风险`（35 个数字列）+ 异常因子数 / 异常总条数 / 当前最高风险 / 最近重大事件 / 近期重大事项变化 / 是否需行动 |
| T2 异常总表 | 23 | 事件ID(自动) / 企业名称 / 事件一级 / 事件二级 / 事件摘要 / 严重度 / 案号·文号 / 法院·机关 / 备注 |
| T3 每日新增 | 14 | 日期 / 企业名称 / 事件一级(7 选项) / 事件二级 / 事件摘要 / 严重度 / 原文链接 |
| T6 数据源 | 15 | 记录ID(自动) / 查询时间 / 数据源 / 企业名称 / 值·摘要 / 查询结果 / 结论来源 |

`备注` 列区分两类行：外部汇总行含「汇总行」字样，本系统明细行固定写 `哨兵自动写入｜来源：xxx`。

**T1 35 因子列更新口径（默认安全模式）**
- `accumulate`（默认）：非存量因子把本地 `events` 中**尚未计入 T1** 的新事件数加到 T1 现有格子上，已计入的 `norm_key` 落 `t1_applied` 表，重跑绝不重复加数；**首次 T1 同步会把本地已有的历史事件记为基线不重复累加**（避免与天眼查存量重复计算），仅此后新入库事件才累加（如需把当前积压也算入，加 `--seed-existing`）。
- 存量因子（`11 经营异常` / `24 股权冻结` / `28 股权出质` / `32 对外投资`）取 `aqc_factor_base.stock_total`（爱企查接口当前总数），默认 `stock_policy=max`（`max(T1现有值, 平台当前总数)`），防止把天眼查历史口径下的较大存量刷成 0；设 `overwrite` 则以平台当前总数覆盖。
- 未被本轮成功源覆盖的因子列一律不动；`异常因子数` / `异常总条数` / `当前最高风险` / `最近重大事件`（格式 `短名N；短名N` 前 3 项）按合并后的 35 列重算。

## 7. 测试结果（2026-12-29 更新）

- 单测：59 项全部通过（新增 35 因子映射、爱企查 `aqc_ssr` 签名与防蜜罐信用代码校验、01–09/10 快照 diff、11/24/28 新增明细 diff、T1 防覆盖/防重复累加/基线种子、`--feishu` 默认同步 T1 接线测试）；
- rmfygg 实测：朗基地产 21 条公告全命中，二级统一为 17–20/25/26/27 标准因子；
- pccz 实测：cbt 参数有效（已知破产企业命中 10 条），二级统一为 `26 破产申请` / `27 破产受理重整清算`；
- aiqicha 实测：登录态与签名有效（朗基地产 `basicAllData` 返回注册资本 66,666 万、实缴 66,666 万、2 名股东、4 名高管、对外投资 total=20、股权出质明细 1 条完整可见），首扫正确建本地基线（未真写生产飞书表）；
- T2 真写：单行写入 → 逐字段回读全部一致 → 测试行已删除（rev 147）；
- 幂等：首跑 21 条，复跑 `new=0, dup=21`。

## 8. 已知缺口

1. **本地源库缺失**：`data/source/{bankruptcy.db, ali_assets.db}` 不存在，两个 db 型适配器默认不启用（不影响三源在线采集）；`orchestrator.DEFAULT_SOURCES` 已只含在线三源。
2. **T7 未建**：`config.runtime.json` 的 `tables.t7` 为空，`send_report` 会跳过写 T7 并返回提示，不抛错。
3. **aiqicha 司法明细与部分权益明细仍受限**：免费账号查不到司法风险明细和工商变更记录明细列表（仅见变更总次数），`09 实控人` 疑似实控人姓名脱敏（如 `李*`）；21 失信被执行人 / 22 限高 / 23 终本 / 12–16 / 29–31 / 33–35 等因子暂未被三源在线覆盖，这些 T1 列会保留原值不被清空。
4. **`scripts/` 已统一从 `config/runtime.json` 读配置**（公共模块 `scripts/common_cfg.py`，支持 `--config` 或环境变量 `RISK_CONFIG`）：
   - 表 ID / Base token / `--as` 身份不再写死，全部取自 `feishu.tables` / `feishu.base_token` / `feishu.identity`；
   - CDP 地址取自 `sources.cdp_url`（默认 `http://127.0.0.1:9222`，可被 `--cdp` 或 `RISK_CDP_URL` 覆盖）；
   - `run_daily.bat` 已改为按脚本所在目录定位仓库并运行新流水线（`cli run --feishu`），可用 `RISK_PYTHON` / `RISK_CONFIG` 覆盖解释器与配置路径；
   - 一次性建表/改表/旧表迁移脚本（`rebuild_base*.py`、`apply_v*_changes.py`、`register_coverage.py`）已于 2026-12-29 清理出库，避免误改/误删线上表；如需追溯可从 git 历史查看；
   - 日常采集/比对旧脚本（`collect_commercial.py`、`daily_diff.py`、`update_t5_basic.py` 等）仍依赖 `data/coverage_raw.json` 和 CDP 浏览器登录态，与新 `RawItem` 流水线分开使用。
5. **计划任务**：如曾注册 `Sentinel*` 计划任务，需手动核查残留：`schtasks /query /fo LIST | findstr Sentinel`。

## 9. 下一步

1. 补齐本地源库或正式废弃 db 型适配器；
2. LLM 研判：仅做抽取/摘要，失败标「未研判」；
3. 卡片推送：P0 即时 + 18:00 日报 + 周五周报；
4. 会话管理器：信用中国 / 执行网 / 裁判文书网 / gsxt / 中登网；
5. 规则完善：组合信号、静默期、T8/T9 快照回测。
