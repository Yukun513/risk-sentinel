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
| pccz 破产重整案件信息网 | 公开案件库 `gkajlb`（全称优先 + 核心简称兜底） | `26 破产申请`（破产审查案件）/ `27 破产受理重整清算`（破产案件） | 仅核对「被申请人」字段防债权人误判；兼容有限公司↔股份组织形式变更旧名（荃森实测）；独立间隔 4s、日配额 200（`pace` 可配 override） |
| rmfygg 人民法院公告网 | 逐企业搜索（searchContent） | `17 立案信息` / `18 开庭公告` / `19 裁判文书` / `20 被执行人` / `25 司法拍卖` / 破产组 `26/27` | 每页 15 条；剔除公示催告、送达公告等非 35 因子类型；`20` 由执行文书/执行公告映射，口径为近似 |
| aiqicha 爱企查 | 搜索 + `/detail/basicAllDataAjax` + `/details/*Ajax`（requests + cookie + `aqc_ssr` 签名） | `01–09` 工商快照 diff、`10` 经营状态、`11` 经营异常、`24` 股权冻结、`28` 股权出质明细新增、`17` 立案与 `18` 开庭免费明细新增；另把 `32` 对外投资存量写入 T1 | 首扫只建基线不产事件；工商变更明细列表免费额度为 0，改用当前值/名单快照 diff；防蜜罐（必带 `aqc_ssr` 头并核对 `unifiedCode`）；同名企业优先按 `credit_code` 选 `regNo` 匹配 |

**35 因子当前覆盖分层（2026-12-29 更新）**

| 分层 | 因子编号 | 说明 |
|---|---|---|
| A. 已实测采到并写入生产飞书（7 个） | 11、17、18、19、24、28、32 | 爱企查 11/24/28 明细+计数（首扫建基线，之后新增明细产事件）；32 仅总数；17/18/19 来自 rmfygg（17/18 另已接入爱企查免费明细增量补强） |
| B. 基线已建，今后发生变化即可自动采到（9 个） | 01、02、03、04、05、06、07、08、10 | 爱企查当前工商字段/名单与 `openStatus` 快照 diff，31/31 基线齐；历史变更次数免费接口不可得，T1 这几列只能从 0 往后累计增量 |
| C. 代码与在线召回已验证、首次写 T1 待确认历史基线（2 个） | 26、27 | pccz 已迁移公开案件库实测召回（全称+简称兜底+被申请人组织形式变体匹配），另有 rmfygg 破产组；因 T1 已有天眼查破产基数，修复后首轮历史召回默认先核对再写 T1 |
| D. 半可用 / 有口径或召回局限（3 个） | 09、20、25 | 09 疑似实控人脱敏（`李*`、比例脱敏）仅近似；20 执行文书公告近似被执行人；25 rmfygg 拍卖本轮 0 条 |
| E. 三源暂未覆盖（14 个，T1 保留原值） | 12、13、14、15、16、21、22、23、29、30、31、33、34、35 | 现有非零值（13/14/15/21/22/23/30）均为早期天眼查导入，本流水线不会清空 |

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
src/subagents/normalizer/    主体匹配、事件分类（events.py）、35 因子定义（factors.py）、幂等键
src/subagents/rules/         分级规则兜底
src/subagents/notifier/      飞书写入（feishu.py：T2/T3/T6/T7；t1.py：T1 35 因子列与汇总列）
src/common/                  配置、SQLite、限频、时间
scripts/                     run_daily.bat + common_cfg.py（主流水线）；其余 5 个为旧商业计数/CDP 脚本
tests/                       单测（共 69 项，含 factors/T1/aiqicha 工商快照/pccz 案件库回归）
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
- **本地快照读写**：aiqicha 读写 `aqc_snapshot` / `aqc_biz_snapshot` / `aqc_factor_base` / `aqc_factor_items` 做跨运行基线与 delta 比对（幂等键含变动前后值与递增序号，`collect` 结束自行 `commit`）；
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
- `accumulate`（默认）：非存量因子把本地 `events` 中**尚未计入 T1** 的新事件数加到 T1 现有格子上，已计入的 `norm_key` 落 `t1_applied` 表，重跑绝不重复加数；同一企业同一因子同一案号（兼容全/半角括号与空格差异）即使被多源同时抓到也只累加 1 次（被去重记录同样落 `t1_applied` 防下轮补加）；**首次 T1 同步会把基线前历史事件记为基线种子不重复累加**（`run --feishu` 以本轮采集开始时间 `started_at` 为界 `baseline_cutoff`，本轮新采到的事件照常累加；单独跑 `sync-t1` 不传 cutoff 则当前本地事件全部视为基线历史）。如需把积压历史也算入，加 `--seed-existing`。
- 存量因子（`11 经营异常` / `24 股权冻结` / `28 股权出质` / `32 对外投资`）取 `aqc_factor_base.stock_total`（爱企查接口当前总数），默认 `stock_policy=max`（`max(T1现有值, 平台当前总数)`），防止把天眼查历史口径下的较大存量刷成 0；设 `overwrite` 则以平台当前总数覆盖。
- 未被本轮成功源覆盖的因子列一律不动；`异常因子数` / `异常总条数` / `当前最高风险` / `最近重大事件`（格式 `短名N；短名N` 前 3 项）按合并后的 35 列重算。

## 7. 测试与全量实测结果（2026-12-29）

- 单测：**69 项全部通过**（覆盖 35 因子映射、爱企查 `aqc_ssr` 签名与防蜜罐信用代码校验、同名按信用代码选主体、01–09/10 快照 diff、11/24/28 及 17/18 立案开庭新增明细 diff、T1 同案号跨源去重与防覆盖/防重复累加/`baseline_cutoff` 基线种子、pccz 公开案件库当事人角色与组织形式变体匹配、T2/T3 旧短名规范化、`--feishu` 默认同步 T1 接线）。
- 全量 31 家真跑 `run --feishu`（run_id `run-20261229-100718-009449`，耗时约 32 分钟）：
  - `pccz`：`status=ok`，items=0（站点可达但全名检索召回为 0）；
  - `rmfygg`：`status=ok`，抓回 78 条（本地累计 57 新 + 21 历史未同步），全部以标准二级名写入 T2（`created=78`）；
  - `aiqicha`：初跑 30/31 成功（「陕西大江置业有限公司」因存在同名已注销公司被信用代码校验拦截，改按 `credit_code` 匹配后已补采成功），现 **31/31 家工商基线齐**；存量实测 11 非零 2 家、24 非零 7 家、28 非零 9 家、32 非零 22 家；
  - **T1 真写**：本轮更新 15 行并复核回读一致；`baseline_cutoff` 确保 21 条历史旧公告不重复加到天眼查基数、57 条新事件正常累加（`t1_applied` 共 79 条含哨兵），存量列 `max` 策略保住天眼查较高原值；T6 写入 3 条查询留痕。

## 8. 已知缺口

1. ~~`pccz` 全称召回失效~~（2026-12-29 已修复）：原公告库 `gglb` 只索引标题导致召回失效，已迁移至公开案件库 `gkajlb`（结构化返回被申请人/申请人/经办法院/类型/日期），全称优先 + 简称兜底 + 被申请人组织形式变体匹配，在线实测召回成都中电 2 条（26/27 各 1）与荃森 3 条旧名案件，自动剔除同名前缀不同主体（成都中电线缆）。
2. **商业明细与官网路由层未建（对照方案 1）**：当前三源为并列独立全量查询；旧天眼查脚本 `collect_commercial.py` 只抓页面风险计数正则，**没有**抓天眼查 `/sifa`、`/jingxian` 明细表，主流水线亦无天眼查适配器；缺「商业源计数 diff → 按因子标签路由官网 → 被拦进人机协同队列并落 T2『明细待补』」的调度层与队列表；zxgk / gsxt / 信用中国 / 税务局官网适配器均未开发。
3. **aiqicha 免费权限限制**：司法明细与工商变更历史明细列表不可见（仅见变更总次数），故 01–09 历史变更次数无法回填 T1；`09 实控人` 姓名脱敏（如 `李*`、`**%`）只能近似比对；`32 对外投资` 仅取总数。12/13/14/15/16/21/22/23/29/30/31/33/34/35 等 D 类因子暂未被三源在线覆盖，T1 对应列保留原值不清空。
4. **本地源库缺失**：`data/source/{bankruptcy.db, ali_assets.db}` 不存在，`bankruptcy` / `auction` 两个 db 型适配器默认不启用（`orchestrator.DEFAULT_SOURCES` 只含在线三源）。
5. **T7 未建**：`config.runtime.json` 的 `tables.t7` 为空，`send_report` 会跳过写 T7，不抛错。
6. **`scripts/` 统一从 `config/runtime.json` 读配置**（公共模块 `scripts/common_cfg.py`）：
   - `run_daily.bat` 走主流水线 `cli run --feishu`，可用 `RISK_PYTHON` / `RISK_CONFIG` 覆盖解释器与配置路径；
   - 一次性建表/改表/旧表迁移脚本已于 2026-12-29 清理出库（git 历史可追溯）；
   - 旧商业脚本 `collect_commercial.py` / `collect_tyc_basic.py` / `daily_diff.py` / `update_t5_basic.py` 依赖 `data/coverage_raw.json` 与 CDP（`127.0.0.1:9222`），只抓商业源计数和基础信息，与新 `RawItem` 流水线分开使用；`collect_aiqicha_details.py` 为早期 CDP 明细试验脚本，现主链路已由 `aiqicha_adapter.py` 纯 `requests` 取代。
7. **计划任务残留**：如曾注册 `Sentinel*` 计划任务，需手动核查：`schtasks /query /fo LIST | findstr Sentinel`。

## 9. 下一步（按优先级）

1. 验证天眼查账号对 `/sifa`、`/jingxian` 明细表的访问权限，接入天眼查明细适配器（优先补 12–23、29 等商业明细可直接覆盖的因子）；
2. 实现「商业源快照计数 diff → 按因子标签路由对应官网 → 查到落 T2 / 被拦进人机协同队列并落 T2『明细待补』」调度层；
3. 补齐债券违约（33）、商票逾期（34）、评级下调/实控人风险（35）专项来源与规则完善。
