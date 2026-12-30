# 合作主体风险监测 Agent

按《合作主体工商与司法风险监测 Agent PRD v1.2》实现的监测流水线。当前已接通**在线采集三源**（破产重整案件信息网 / 人民法院公告网 / 爱企查），事件二级统一对齐 T1 企业总表的 **35 个风险因子**；`--feishu` 写入 **T2 异常总表（事件明细）+ T1 企业总表（35 个因子列与汇总列）+ T6 查询留痕**。

> 代码基线：朱紫怡 `cashcan-capital/risk-monitor`（`6fdad9c`，2026-12-29）。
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
| E. 三源暂未覆盖（13 个，T1 保留原值） | 12、13、14、15、16、21、22、23、29、30、31、33、35 | 现有非零值（13/14/15/21/22/23/30）均为早期天眼查导入，本流水线不会清空 |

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

# 多源核验（主源 + 交叉源 + 触发式补采）
C:/Python314/python -X utf8 -m src.main_agent.cli route
C:/Python314/python -X utf8 -m src.main_agent.cli verify --status pending
C:/Python314/python -X utf8 -m src.main_agent.cli verify --supplement
C:/Python314/python -X utf8 scripts/verify_daily.py --sources tyc
C:/Python314/python -X utf8 scripts/run_supplement.py --dry-run
C:/Python314/python -X utf8 scripts/run_supplement.py

# 分时段槽位与人工回灌
C:/Python314/python -X utf8 scripts/run_slot.py diff-card --dry-run
powershell -ExecutionPolicy Bypass -File scripts/register_scheduled_tasks.ps1
C:/Python314/python -X utf8 scripts/ingest_manual.py --dry-run
```

> 生产解释器为 `C:\Python314\python`（已装 requests / playwright）。bash 默认 python 无 requests，测试务必用完整路径。

## 3. 主 Agent 生产流程（采集 → 登记 → 产出）

代码边界按三个 Agent 收敛：

| 角色 | 代码 | 职责 |
|---|---|---|
| 主 Agent | `src/main_agent/orchestrator.py` | 调度采集 → 调用登记子 Agent → 调用产出子 Agent；负责 run_id、统计、异常隔离 |
| 登记子 Agent | `src/subagents/registrar/` | 对事件做研判（摘要/对我方影响/建议动作，规则 + 可选 LLM），写 SQLite + 飞书 T1/T2/T3/T6 |
| 产出子 Agent | `src/subagents/output/` | 读 T3 发每日卡片；生成/发布周报并发送群链接 |

```bash
# 主 Agent 生产日流程：采集 → 登记（研判+填表）→ 每日卡片
C:/Python314/python -X utf8 -m src.main_agent.cli daily --sources pccz,rmfygg,aiqicha
C:/Python314/python -X utf8 -m src.main_agent.cli daily --dry-run --limit-entities 1
C:/Python314/python -X utf8 -m src.main_agent.cli daily --no-card      # 只登记不发卡

# 产出子 Agent 单独发卡 / 周报
C:/Python314/python -X utf8 -m src.main_agent.cli card --dry-run
C:/Python314/python -X utf8 -m src.main_agent.cli weekly --publish --send
```

- 登记子 Agent 的 `register_events` 会：研判并补 `detail.analysis` → 幂等写 SQLite → 同步 T2 新事件 → 重写 T3 当日汇总（每公司一行，无新增一行“今日无任何公司新增”）→ 更新 T1 35 因子列 → 写 T6；单步失败记录 errors，不阻断其他步骤。
- 产出子 Agent 的 `send_daily_card` 读取 T3 当日记录，发送到 `feishu.report_chat_id`（风控哨兵群），卡片底部附 `feishu.base_url` 台账链接；周报委托 `weekly_report` 子 Agent 生成 Markdown/图表/飞书文档/群消息。
- P0 会议要求已落到数据层：`config/factor_weights.json` 提供 35 因子初始权重（权重 0=剔除），T1 新增「加权风险得分」；T2/T3 新增「原告/申请人」「被告/被申请人」「执行标的」「置信度」；周报改为总分结构，移除「下周行动计划」模块，逐家明细标注待核查项。
- 定时脚本仍保留 `run_slot.py` 的采集/兼容槽位；当数据源都由 Collector 适配器提供后，`RiskMonitorDaily` 可直接改调 `cli daily`。天眼查等尚未适配的源暂由 scripts 槽位采集，属于过渡态。

## 4. 目录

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

## 5. 适配器契约

两类适配器签名不同，由 `orchestrator.ADAPTERS` 的 `kind` 区分：

```python
# db 型：只读本地爬虫库
collect(db_path: str, since_days: int) -> CollectResult

# live 型：在线采集，可读写本地快照
collect(cfg, entities, pace, conn=None, today="") -> CollectResult
```

两者都只产出 `RawItem`，**不判级、不写台账**——判级在 normalizer，落库在 orchestrator。

`RawItem` 字段：`source / source_id / title / occur_date / url / amount / case_no / court / raw_text / extra`

## 6. 设计约束

- **只读源库**：本地爬虫库以 `mode=ro` 打开，不写源库；
- **本地快照读写**：aiqicha 读写 `aqc_snapshot` / `aqc_biz_snapshot` / `aqc_factor_base` / `aqc_factor_items` 做跨运行基线与 delta 比对（幂等键含变动前后值与递增序号，`collect` 结束自行 `commit`）；
- **字段白名单**：飞书对多余字段报错、对缺失/改名列**静默不写**，故写前必须比对现网字段；
- **select 只喂合法选项**：T3 无「信用」一级选项，写 T3 时降级为「其他」（T2 保留「信用」）；
- **不覆盖外部行**：T2 里外部「汇总行」与本系统「明细行」共存，本系统只追加明细，不重算汇总；
- **失败可见**：源不可达/解析失败 → `status=failed` 并记 error，不静默跳过；
- **空结果不推断**：零结果只记数量，不写「无风险」。

## 7. 台账字段口径（2026-12-28 实测）

| 表 | 字段数 | 关键字段 |
|---|---|---|
| T1 企业总表 | 55 | `01 企业名称变更`…`35 评级下调/实控人风险`（35 个数字列）+ 异常因子数 / 异常总条数 / 当前最高风险 / 最近重大事件 / 近期重大事项变化 / 是否需行动 |
| T2 异常总表 | 23 | 事件ID(自动) / 企业名称 / 事件一级 / 事件二级 / 事件摘要 / 严重度 / 案号·文号 / 法院·机关 / 备注 |
| T3 每日新增 | 14 | 日期 / 企业名称 / 事件一级(7 选项) / 事件二级 / 事件摘要 / 严重度 / 原文链接 |
| T6 数据源 | 15 | 记录ID(自动) / 查询时间 / 数据源 / 企业名称 / 值·摘要 / 查询结果 / 结论来源 |

`备注` 列区分两类行：外部汇总行含「汇总行」字样，本系统明细行固定写 `哨兵自动写入｜来源：xxx`。`rmfygg` 事件在备注中附带近似口径说明（尤其「执行文书/执行公告→20 被执行人」非执行网全量明细），周报图注同样注明该口径。

**T1 / T2 写回分工与防重复口径（对齐 6fdad9c 评审意见）**
- **T2 事件二级沿用现网短名**（如 `开庭公告`、`被执行人`，不带 `18` 等数字前缀），与 `collect_tyc_details_all.py`、`collect_official_details.py` 的 `COVERED` 清理集合一致；`factor.name`（带编号前缀）仅用于 **T1 列名** 与本地事件归一。T2 写入前拉取现网 T2 建 `(企业名称, 事件二级短名, 案号/文号)` 索引，**同案号已存在（含天眼查明细行）则跳过建行并登记 `feishu_sync` 映射**，防止跨源重复写明细。
- **T1 35 列唯一口径源保护**：T1 现有非存量数字来自天眼查计数，`rmfygg` 公告事件与之重叠，**默认不累加**。
- `accumulate`（默认，白名单安全累加）：默认只对白名单 `DEFAULT_ACCUMULATE_CODES`（`01–10` 爱企查工商快照基线后 diff 增量，T1 无重叠历史基数）累加未计入的新事件，落 `t1_applied` 幂等；`当前最高风险` 也只跟随实际累加事件。其余非存量列（如 17/18/19/20/25/26/27）默认保持 T1 原值不动，确需放开时显式传 `--t1-accumulate-codes 17,18`（支持 `01-10` 区间写法）；同一企业同一因子同一案号（归一全/半角括号与空格）在允许累加的集合内跨源只计 1 次，被去重的 `norm_key` 同样落 `t1_applied` 防下轮补加；爱企查开庭/立案（17/18）免费明细已接入事件与 T2 明细，但因 T1 的 17/18 已有天眼查计数基数，默认不累加、明细总数写入 `aqc_factor_base.stock_total` 备查。`local_count` 模式则把本轮指定源覆盖的列整列重算为本地计数（显式替换口径）。
- **首次基线种子**：首次 T1 同步把基线前历史事件记为基线种子不累加（`run --feishu` 以本轮 `started_at` 为 `baseline_cutoff`），如需把积压历史也算入须显式 `--seed-existing`。
- 存量因子（`11 经营异常` / `24 股权冻结` / `28 股权出质` / `32 对外投资`）取 `aqc_factor_base.stock_total`，默认 `stock_policy=max`（取较大值而非相加，不会重复计数），`overwrite` 则以平台当前总数覆盖。
- 未被本轮成功源覆盖的因子列一律不动；`异常因子数` / `异常总条数` / `最近重大事件` 按合并后的 35 列重算。
- **T3 每日新增表**：默认由朱紫怡 `scripts/daily_diff.py` 维护（T3 最新字段 `新增日期`/`今日状态`、股东名清洗、按日删除重建与公司级汇总行）。流水线 `run --feishu` 默认写 T2+T1+T6，**不触碰 T3**；只有显式 `--table t3` 才走逐条事件写 T3。


## 8. 测试与全量实测结果（2026-12-29）

- 单测：**70 项全部通过**（覆盖 35 因子映射、爱企查 `aqc_ssr` 签名与防蜜罐信用代码校验、同名按信用代码选主体、01–09/10 快照 diff、11/24/28 及 17/18 立案开庭新增明细 diff、T1 同案号跨源去重与防覆盖/防重复累加/`baseline_cutoff` 基线种子、pccz 公开案件库当事人角色与组织形式变体匹配、T2/T3 旧短名规范化、`--feishu` 默认同步 T1 接线）。
- 全量 31 家真跑 `run --feishu`（run_id `run-20261229-100718-009449`，耗时约 32 分钟）：
  - `pccz`：`status=ok`，items=0（站点可达但全名检索召回为 0）；
  - `rmfygg`：`status=ok`，抓回 78 条（本地累计 57 新 + 21 历史未同步），全部以标准二级名写入 T2（`created=78`）；
  - `aiqicha`：初跑 30/31 成功（「陕西大江置业有限公司」因存在同名已注销公司被信用代码校验拦截，改按 `credit_code` 匹配后已补采成功），现 **31/31 家工商基线齐**；存量实测 11 非零 2 家、24 非零 7 家、28 非零 9 家、32 非零 22 家；
  - **T1 真写**：本轮更新 15 行并复核回读一致；`baseline_cutoff` 确保 21 条历史旧公告不重复加到天眼查基数、57 条新事件正常累加（`t1_applied` 共 79 条含哨兵），存量列 `max` 策略保住天眼查较高原值；T6 写入 3 条查询留痕。（注：此为早期全量放开策略的实测记录；测试期写入的 57 条非白名单累加与 40 行 T2 记录已回滚清理，当前默认白名单仅 `01–10`，对 T1 的 17/18/19/20 等列 0 改动。）

## 9. 已知缺口

1. ~~`pccz` 全称召回失效~~（2026-12-29 已修复）：原公告库 `gglb` 只索引标题导致召回失效，已迁移至公开案件库 `gkajlb`（结构化返回被申请人/申请人/经办法院/类型/日期），全称优先 + 简称兜底 + 被申请人组织形式变体匹配，在线实测召回成都中电 2 条（26/27 各 1）与荃森 3 条旧名案件，自动剔除同名前缀不同主体（成都中电线缆）。
2. **商业明细与官网路由层未建（对照方案 1）**：当前三源为并列独立全量查询；旧天眼查脚本 `collect_commercial.py` 只抓页面风险计数正则，**没有**抓天眼查 `/sifa`、`/jingxian` 明细表，主流水线亦无天眼查适配器；缺「商业源计数 diff → 按因子标签路由官网 → 被拦进人机协同队列并落 T2『明细待补』」的调度层与队列表；zxgk / gsxt / 信用中国 / 税务局官网适配器均未开发。
3. **aiqicha 免费权限限制**：17 立案（`filinginfoAjax`）与 18 开庭（`opennoticeAjax`）免费明细已接入（首扫建基线、后续 list_add 增量产事件），但裁判文书等其余司法明细列表仍锁权限不可见；01–09 历史工商变更明细仍只见变更总次数，无法回填 T1；`09 实控人` 姓名脱敏（如 `李*`、`**%`）只能近似比对；`32 对外投资` 仅取总数。12/13/14/15/16/21/22/23/29/30/31/33/35 等 D 类因子暂未被三源在线覆盖，T1 对应列保留原值不清空；34 商票逾期已接票交所官方月频《信用信息未披露名单》（`shcpe_adapter`）。
4. **本地源库缺失**：`data/source/{bankruptcy.db, ali_assets.db}` 不存在，`bankruptcy` / `auction` 两个 db 型适配器默认不启用（`orchestrator.DEFAULT_SOURCES` 只含在线三源）。
5. **T7 未建**：`config.runtime.json` 的 `tables.t7` 为空，`send_report` 会跳过写 T7，不抛错。
6. **`scripts/` 统一从 `config/runtime.json` 读配置**（公共模块 `scripts/common_cfg.py`）：
   - 三源流水线走独立脚本 `run_sentinel_collectors.bat`（`cli run --feishu`，可用 `RISK_PYTHON` / `RISK_CONFIG` 覆盖解释器与配置路径）；**MR 不改动 `scripts/run_daily.bat`**（保持与目标 `main` 完全一致），避免覆盖本机已扩展但未提交的「天眼查刷新 → 官方明细 → `daily_diff` T3 → T3 转 T2 行动树 → 每日卡片」6 步链路；
   - 一次性建表/改表/旧表迁移脚本已于 2026-12-29 清理出库（git 历史可追溯）；
   - 旧商业脚本 `collect_commercial.py` / `collect_tyc_basic.py` / `daily_diff.py` / `update_t5_basic.py` 依赖 `data/coverage_raw.json` 与 CDP（取自 `common_cfg` 的 `cdp_url`）：`collect_commercial.py` 抓商业源计数、`collect_tyc_basic.py` 抓基础信息与股东清洗、`daily_diff.py` 负责 T3 每日汇总；本 MR 完整保留 `6fdad9c` 的 `daily_diff.py` 汇总逻辑、`collect_tyc_details_all.py`（天眼查 `/sifa` `/jingxian` 明细抓 T2）与 `collect_official_details.py`（官方+爱企查明细写 T2），仅将其 Base token / 表 ID / CDP 地址改为从 `common_cfg`（`config/runtime.json`）读取，消除表 ID 硬编码。
   - `daily_card.py`（每日卡片发「风控哨兵群」）与 `weekly_report/publisher.py` 来自 `c6a4e3e`：`daily_card.py` 的 T3 表 ID 改为 `common_cfg.require_table(_S, 't3')` 读取并兼容 `lark-cli` 分页日志头 JSON 解析；`send_report`/`send_text` 发送目标合并为「配置 `feishu.report_chat_id` 则用 `--chat-id` 发群，否则用 `--user-id` 发 `report_user_id`」（避免把 `ou_...` 传给 `--chat-id`），`--as` 沿用 `feishu.identity`。
   - 周报模块 `src/subagents/weekly_report/` 与 `scripts/make_weekly_charts.py` 保持朱紫怡实现，仅在图表底部图注补充 rmfygg 近似口径说明。
7. **计划任务残留**：如曾注册 `Sentinel*` 计划任务，需手动核查：`schtasks /query /fo LIST | findstr Sentinel`。

## 10. 下一步（按优先级）

1. 验证天眼查账号对 `/sifa`、`/jingxian` 明细表的访问权限，接入天眼查明细适配器（优先补 12–23、29 等商业明细可直接覆盖的因子）；
2. 实现「商业源快照计数 diff → 按因子标签路由对应官网 → 查到落 T2 / 被拦进人机协同队列并落 T2『明细待补』」调度层；
3. 补齐债券违约（33）、评级下调/实控人风险（35）专项来源与规则完善（34 商票逾期已接票交所月频未披露名单）。
