# 合作主体风险监测 Agent

按《合作主体工商与司法风险监测 Agent PRD v1.2》实现的监测流水线。当前已接通**在线采集三源**（破产重整案件信息网 / 人民法院公告网 / 爱企查）+ 天眼查明细（CDP 9222）+ 票交所月频名单，事件二级统一对齐 T1 企业总表的 **35 个风险因子**；`--feishu` 写入 **T2 异常总表（事件明细）+ T1 企业总表（35 个因子列与汇总列）+ T6 查询留痕**；另有一套纯采集的**三层分层框架**（快照 → 变动索引 → 明细），只落本地 SQLite，飞书写表统一由登记侧（registrar）负责。

> 代码基线：朱紫怡 `cashcan-capital/risk-monitor` 的 `main`，当前 `c70a003`（2026-12-31，已合并 MR !3 / !7 / !9 / !10）。
> 在线采集器移植自哨兵已验证实现，改造为 `RawItem` 契约下的纯适配器；**采集代码只负责采集，写飞书表一律交朱紫怡侧 registrar 子 Agent**。

飞书台账：https://vzyjg03bu3.feishu.cn/base/AqycbtJf6aTxe1sWVDLcKIh8nVe

---

## 1. 现在能做什么

**采集（多源在线 + 月频官方名单 + 分层采集框架）**

| 源 | 方式 | 产出 | 说明 |
|---|---|---|---|
| pccz 破产重整案件信息网 | 公开案件库 `gkajlb`（全称优先 + 核心简称兜底） | `26 破产申请`（破产审查案件）/ `27 破产受理重整清算`（破产案件） | 仅核对「被申请人」字段防债权人误判；兼容有限公司↔股份组织形式变更旧名（荃森实测）；独立间隔 4s、日配额 200（`pace` 可配 override） |
| rmfygg 人民法院公告网 | 逐企业搜索（searchContent） | `17 立案信息` / `18 开庭公告` / `19 裁判文书` / `20 被执行人` / `25 司法拍卖` / 破产组 `26/27` | 每页 15 条；剔除公示催告、送达公告等非 35 因子类型；`20` 由执行文书/执行公告映射，口径为近似 |
| aiqicha 爱企查 | 搜索 + `/detail/basicAllDataAjax` + `/details/*Ajax` + 免费 `/detail/`、`/c/` 接口（requests + cookie + `aqc_ssr` 签名） | `01–09` 工商快照 diff、`10` 经营状态、`11` 经营异常、`24` 股权冻结、`28` 股权出质、`12` 严重违法失信、`14` 欠税公告、`16` 抽查检查、`13` 行政处罚（仅计数）、`17` 立案与 `18` 开庭免费明细新增、`32` 对外投资存量；`17/18/28` 详情页补抓原告被告/案由摘要/出质明细 | 首扫只建基线不产事件；工商变更明细免费额度为 0，改用当前值/名单快照 diff；防蜜罐（必带 `aqc_ssr` 头并核对 `unifiedCode`）；同名企业优先按 `credit_code` 选 `regNo`；**Cookie 三级回退且每级须含非空 `BDUSS`**（CDP 9222 → `chrome-profiles/aiqicha` → 环境变量 `AIQICHA_COOKIE` / `config/secrets.json`；失效用 `scripts/refresh_aiqicha_cookie.py` 扫码刷新）；已加固：整轮缓冲原子写库（`_BufferedConn`）、稳定事件 ID（`stable_source_id`，不再用递增序号）、`total=0` 空响应保护、16 空摘要自愈、单轮新增 20 条上限顺延、GET 重试与节拍、错误信息截断、`isLogin=false` 登录态失效提示 |
| tyc 天眼查明细（CDP 过渡通道） | Playwright 连接已登录 Chrome（`sources.cdp_url` / `RISK_CDP_URL`，默认 `127.0.0.1:9222`），复用 `collect_tyc_details_all.parse_tables` | `21` 失信被执行人、`22` 限制高消费、`23` 终本案件明细（`tyc_adapter`）；`32` 对外投资明细 `/sinvest`（`tyc_invest_adapter`）；`12/14` 作爱企查回退 | 仅补第一层拿不到明细的因子；CDP 不可用返回 `skipped` 不崩整轮；复用浏览器登录态，不硬编码 profile 路径 |
| shcpe 上海票据交易所 | 月频下载《信用信息未披露名单》PDF（zip 壳，PyMuPDF 解析） | `34 商票逾期（信用信息未披露）` | 官方整份名单落 `shcpe_list_raw`，按统一社会信用代码精确匹配写 `shcpe_entity_hit`；幂等，只写本地 SQLite；每月 12 日跑（每月 10 日后通常发布新一期） |
| pipeline 三层分层采集（`src/subagents/collector/pipeline.py`） | 第一层 `snapshot_layer` 全量存量快照 → 第二层 `detail_layer` 按队列定向下钻 | 本地表一 `factor_snapshot` / 表二 `factor_change_queue` / 表三 `factor_detail`（`factor_store`） | **只写 SQLite，不写飞书**；`no_source`/`failed`/`baseline` 严格区分，无源写 NULL 绝不写 0；表三强制带原官网链接；飞书登记走 `scripts/register_layered.py`，由 runtime 配置 `layered_registration` 开关切换（默认关闭，维持旧链路） |

**35 因子当前覆盖分层（2026-12-31 更新，按来源列示，同一因子可被多源覆盖）**

| 分层 | 因子编号 | 说明 |
|---|---|---|
| A. 爱企查在线已接（主源） | 01、02、03、04、05、06、07、08、10 | 工商字段/名单/`openStatus` 快照 diff，31/31 基线齐；历史变更次数免费接口不可得，T1 这几列只能从 0 往后累计增量 |
| B. 爱企查免费接口已接（计数 + 明细） | 11、12、14、16、17、18、24、28；`13` 仅计数；`32` 仅计数（明细走天眼查 `/sinvest`） | 12 严重违法失信、14 欠税公告、16 抽查检查（双随机结果抓详情页）、13 行政处罚 tabs 计数为 2026-12-30 新增；16 历史空摘要自动自愈；17/18 另接入免费明细增量补强并抓详情页 |
| C. 法院源在线已接 | 17、18、19、20（近似）、25、26、27 | 19/20/25 来自 rmfygg，26/27 来自 pccz 公开案件库（全称+简称兜底+被申请人组织形式变体匹配），rmfygg 破产组作补充 |
| D. 天眼查 CDP 明细（过渡） | 21、22、23（+ `32` 明细）；12/14 回退 | 依赖已登录 Chrome CDP 9222；仅解析器有表头分支的因子才接 |
| E. 官方月频名单 | 34 | 票交所《信用信息未披露名单》，官方月频 |
| F. 半可用 / 口径局限 | 09、20、25 | 09 疑似实控人脱敏（`李*`、比例脱敏）仅近似；20 执行文书公告近似被执行人；25 rmfygg 拍卖本轮 0 条 |
| G. 暂无自动源（T1 保留原值） | 15、29、30、31、33、35 | 现有非零值（13/14/15/21/22/23/30）均为早期天眼查导入，本流水线不会清空；15/29/30/31 天眼查有页面但 `parse_tables` 无解析分支，队列明细标「待补」 |

**处理与落库**

- 主体匹配：按 T1 名称/别名子串匹配，取最长命中，短名（<4 字）不参与，避免误判；
- 事件分类：一级对齐台账 8 个选项（破产/股权变更/司法执行/主体资格/税务/信用/担保抵押/其他）；二级统一为 T1 列名格式（`01 企业名称变更` … `35 评级下调/实控人风险`），映射字典在 `src/subagents/normalizer/factors.py`；
- 判级：按具体事项节点与因子定级 P0–P3（如破产受理/清算 P0、重整草案 P1、裁判文书 P2）；无法归入 35 因子的信号（如爱企查无法归因的风险总数变动）不写入 T2 污染口径；
- 幂等：`norm_key = 主体|来源|源ID`，SQLite 主键约束，重复跑不产生第二行；爱企查事件源 ID 改为稳定哈希（`stable_source_id`，含主体/内容/日期），不再依赖运行轮次或递增序号；
- 原子性：爱企查适配器整轮写入走 `_BufferedConn`，成功结束才 flush + commit，中途异常不落半成品快照/事件；
- 证据：每个事件落 `data/evidence/<hash>.json`（标题、链接、案号、法院、原始 detail）；
- 写台账：T2 明细行 + T1 35 因子列/汇总列 + T6 查询留痕，写入前先过字段白名单；
- 分层采集：三层框架只写本地 SQLite（表一快照 / 表二变动索引 / 表三明细），飞书登记交 registrar / `register_layered.py`，采集侧不越界写表。

**限频纪律**（`src/common/pace.py`）

- 查询间隔默认 20s，连续 2 家无效页即停手（判定站点异常/被拦）；
- 日配额上限默认 60 次查询，超限顺延次日；
- 爱企查子请求节拍 `aiqicha_sub_interval_sec`（默认 3s），详情页补抓（16/17/18/28）同样按节拍 sleep；
- 单轮新增事件超过 20 条时只产前 20 条，其余顺延下轮并记 warnings，避免单轮写爆；
- **空结果 ≠ 无风险**：零结果只记「采集 0 条」，不推断无风险；但已有存量 `>0` 却返回 `total=0` 且空列表时判为无效响应，跳过本轮更新并告警，防止把存量清空。

## 2. 运行

```bash
# 单元测试
C:/Python314/python -X utf8 -m unittest discover -s tests -v

# 干跑（默认三源，只跑前 2 家主体便于联调）
C:/Python314/python -X utf8 -m src.main_agent.cli run --mode dry-run --limit-entities 2 --show 10

# 只跑单个源
C:/Python314/python -X utf8 -m src.main_agent.cli run --sources rmfygg --limit-entities 1

# 真跑并写飞书 T2 明细 + T1 35因子列/汇总 + T6 留痕（旧链路，槽位 aiqicha/pccz/rmfygg 内部走 cli daily）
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

# 爱企查 Cookie 扫码刷新（仅 Cookie 失效时人工执行；写入 gitignore 的 config/secrets.json）
C:/Python314/python -X utf8 scripts/refresh_aiqicha_cookie.py

# 三层分层采集（只写 SQLite：快照 → 变动索引 → 明细；不写飞书）
C:/Python314/python -X utf8 -m src.subagents.collector.pipeline --layer all
C:/Python314/python -X utf8 scripts/register_layered.py --day 2026-12-31 --dry-run

# 票交所《信用信息未披露名单》月频刷新（因子 34，幂等）
C:/Python314/python -X utf8 scripts/collect_shcpe.py

# 分时段槽位与人工回灌
C:/Python314/python -X utf8 scripts/run_slot.py diff-card --dry-run
powershell -ExecutionPolicy Bypass -File scripts/register_scheduled_tasks.ps1
C:/Python314/python -X utf8 scripts/ingest_manual.py --dry-run
```

> 生产解释器为 `C:\Python314\python`（已装 requests / playwright / PyMuPDF）。bash 默认 python 无 requests/playwright，测试务必用完整路径；跨机器用 `RISK_PYTHON` / `RISK_CONFIG` 覆盖解释器与配置路径。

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
- 定时任务由 `scripts/run_slot.py` 槽位驱动，`scripts/register_scheduled_tasks.ps1` 当前注册 **8 个任务**（7 个日频 + 1 个月频）：

| 任务 | 时间 | 槽位 | 动作 |
|---|---|---|---|
| RiskMonitorSessionCheck | 00:15 | `session` | 检查各站点登录态/会话 |
| RiskMonitorAiqicha | 00:30 | `aiqicha` | `cli daily --sources aiqicha --no-card`（采集 → registrar 写表，凌晨不发卡） |
| RiskMonitorPccz | 01:15 | `pccz` | `cli daily --sources pccz --no-card` |
| RiskMonitorRmfygg | 01:40 | `rmfygg` | `cli daily --sources rmfygg --no-card` |
| RiskMonitorTycCounts | 02:10 | `tyc-counts` | 商业计数（需 CDP 已登录天眼查，失败不影响其他任务） |
| RiskMonitorRetry | 05:30 | `retry` | 触发式补采（tyc_detail/tyc_basic/aiqicha_detail/rmfygg/pccz） |
| RiskMonitorShcpe | 每月 12 日 06:00 | `shcpe` | 票交所月频名单（因子 34） |
| RiskMonitorDaily | 08:30 | `diff-card` | 08:30 唯一收口：旧链路 `daily_diff → verify → 补采 → T1 主源收口 → registrar 重建 T3 → 唯一每日卡片`；若 runtime 配 `layered_registration=true` 则改走 `pipeline → register_layered → sync_t1_auto → daily_card` |

- `run_slot.py` 另保留 `tyc-basic` / `tyc-details` / `qixin` / `pipeline` / `register-views` / `report` / `manual-reminder` 等兼容槽位；注册脚本会主动注销旧 13 任务方案残留的 `RiskMonitorTycBasic/TycDetails/Qixin/RunReport/ManualReminder`，防止继续绕过 registrar 直写 T2。天眼查等尚未迁入 Collector 的源暂走 scripts 槽位，属于过渡态。

## 4. 目录

```
config/runtime.json          运行时配置（路径、源、限频、飞书表 ID、routing 覆盖）——gitignore
config/secrets.json          敏感 Cookie（aiqicha_cookie）——gitignore，load_config 自动合并
config/config.example.json   配置样例（脱敏）
config/factor_weights.json   35 因子权重（权重 0=剔除），用于 T1 加权风险得分
data/entities.json           T1 主体清单（31 家，含信用代码/主体类别/与我方关系）
data/risk_monitor.db         本地事件库 + 快照表 + 三层因子表（gitignore）
data/evidence/               事件证据文件（gitignore）
docs/                        方案与口径文档（T3 数据映射、T4 数据源信息表、因子查询方式盘点、多源抓取方案）
src/main_agent/              主 Agent：编排、run 记录、统计
src/main_agent/cli.py        命令行入口（run/sync-t1/stats/weekly/verify/route/daily/card）
src/common/                  配置、SQLite、限频、时间、因子权重（weights.py）
src/subagents/collector/     采集适配器与分层采集框架
  base.py                      RawItem / CollectResult 契约
  pccz_adapter.py              破产重整案件信息网（在线；26/27）
  rmfygg_adapter.py            人民法院公告网（在线；17/18/19/20/25/破产组）
  aiqicha_adapter.py           爱企查（在线；01–10 快照 diff + 11/12/13/14/16/17/18/24/28/32）
  tyc_adapter.py               天眼查司法明细（CDP；21/22/23，12/14 回退）
  tyc_invest_adapter.py        天眼查对外投资明细（CDP；32 /sinvest）
  shcpe_adapter.py             票交所《信用信息未披露名单》（月频；34）
  pipeline.py                  三层采集统一入口（只写 SQLite）
  snapshot_layer.py            第一层：每日 35 因子存量快照
  detail_layer.py              第二层：按变动索引定向抓明细
  factor_policy.py             因子值形态/获取成本策略矩阵
  factor_store.py              表一/表二/表三存储与变更检测
  bankruptcy_adapter.py        破产爬虫库（本地只读，源库缺失默认禁用）
  auction_adapter.py           拍卖爬虫库（本地只读，源库缺失默认禁用）
src/subagents/normalizer/    主体匹配、事件分类（events.py）、35 因子定义（factors.py）、幂等键
src/subagents/rules/         分级规则兜底
src/subagents/notifier/      飞书写入（feishu.py：T2/T3/T6/T7；t1.py：T1 35 因子列与汇总列）
src/subagents/registrar/     登记子 Agent（研判/置信度/来源视图分层登记）
src/subagents/output/        产出子 Agent（每日卡片）
src/subagents/verifier/      多源核验路由与工作流
src/subagents/weekly_report/ 周报子 Agent（取数/图表/发布）
scripts/                     定时槽位（run_slot.py / register_scheduled_tasks.ps1）、采集脚本
                             （collect_aiqicha_factors.py / collect_shcpe.py / refresh_aiqicha_cookie.py /
                             collect_commercial.py / collect_tyc_details_all.py / collect_official_details.py）、
                             登记与收口（register_layered.py / register_daily_summary.py / sync_t1_auto.py /
                             verify_daily.py / run_supplement.py / daily_card.py）、
                             run_daily.bat（保持与 main 一致）/ run_sentinel_collectors.bat / run_weekly_report.bat
tests/                       单测（16 个模块，共 263 项）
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

三层分层采集（`pipeline.py`）是纯采集侧的独立契约：

```python
snapshot_layer.collect_day(cfg, conn, day=day, dry_run=False)      # 表一 factor_snapshot
detail_layer.fetch_day(cfg, conn, day=day, limit=200, dry_run=False)  # 表二 queue / 表三 detail
```

只写本地 SQLite，不判级、不写飞书；飞书登记由 `registrar` / `register_layered.py` 读取视图完成。

## 6. 设计约束

- **只读源库**：本地爬虫库以 `mode=ro` 打开，不写源库；
- **本地快照与分层表**：aiqicha 读写 `aqc_snapshot` / `aqc_biz_snapshot` / `aqc_factor_base` / `aqc_factor_items` / `aqc_intel_state` 做跨运行基线与 delta 比对；三层框架读写 `factor_snapshot` / `factor_change_queue` / `factor_detail`；
- **写入原子性**：aiqicha 适配器写入经 `_BufferedConn` 缓冲，整轮成功结束才 flush + `commit`，中途异常不提交半成品快照/事件；事件源 ID 用稳定哈希 `stable_source_id(prefix, name, payload, day)`，不依赖轮次/递增序号；
- **Cookie 与登录态**：三级回退（CDP 9222 → `chrome-profiles/aiqicha` → 静态 Cookie），每级都校验存在非空 `BDUSS`；静态 Cookie 放 `config/secrets.json`（gitignore）或环境变量 `AIQICHA_COOKIE`，不硬编码、不入库；本机 profile 仅在目录真实存在时使用，无 profile 的机器自动走 CDP/静态兜底；
- **跨机器可移植**：路径、CDP 地址（`RISK_CDP_URL`）、解释器（`RISK_PYTHON`）、配置（`RISK_CONFIG`）全部可覆盖，不硬编码本机环境；
- **采集边界**：采集器只产出 `RawItem` / 本地表，不判级、不写飞书；T1/T2/T3/T6 写入统一由 registrar 负责；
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


## 8. 测试与实测结果（2026-12-31 更新）

- 单测：**263 项全部通过**（16 个测试模块；2026-12-31 在当前 `main` `c70a003` 复跑），覆盖：35 因子映射与 T1 写回、爱企查 `aqc_ssr` 签名/防蜜罐/同名按信用代码选主体/01–18 快照 diff/详情补抓、三层快照与明细（`test_factor_layers.py`）、Agent 流程（`test_agents_flow.py`）、P0 会议要求（`test_p0_requirements.py`）、核验路由（`test_verifier_routing.py`）、票交所名单（`test_shcpe.py`）、周报（`test_weekly_report.py`）、脚本配置（`test_scripts_config.py`）及历次评审/合并回归。
- **MR !10 合并前专项验证**（`fix/aiqicha-adapter-hardening`，已合并入 `c70a003`）：除全量单测外，另用脚本验证 4 个场景——写入中途崩溃不提交半成品、重复采集幂等不产第二行、16 历史空摘要自愈、`total=0` 空响应保护不清空存量。
- 生产全量历史基线（2026-12-29 真跑 `run --feishu`，run_id `run-20261229-100718-009449`，耗时约 32 分钟）：
  - `pccz`：`status=ok`，items=0（站点可达但全名检索召回为 0）；
  - `rmfygg`：`status=ok`，抓回 78 条（本地累计 57 新 + 21 历史未同步），全部以标准二级名写入 T2（`created=78`）；
  - `aiqicha`：初跑 30/31 成功（「陕西大江置业有限公司」因存在同名已注销公司被信用代码校验拦截，改按 `credit_code` 匹配后已补采成功），现 **31/31 家工商基线齐**；存量实测 11 非零 2 家、24 非零 7 家、28 非零 9 家、32 非零 22 家；
  - **T1 真写**：本轮更新 15 行并复核回读一致；`baseline_cutoff` 确保 21 条历史旧公告不重复加到天眼查基数、57 条新事件正常累加（`t1_applied` 共 79 条含哨兵），存量列 `max` 策略保住天眼查较高原值；T6 写入 3 条查询留痕。（注：此为早期全量放开策略的实测记录；测试期写入的 57 条非白名单累加与 40 行 T2 记录已回滚清理，当前默认白名单仅 `01–10`，对 T1 的 17/18/19/20 等列 0 改动。）

## 9. 已知缺口

1. ~~`pccz` 全称召回失效~~（2026-12-29 已修复）：原公告库 `gglb` 只索引标题导致召回失效，已迁移至公开案件库 `gkajlb`（结构化返回被申请人/申请人/经办法院/类型/日期），全称优先 + 简称兜底 + 被申请人组织形式变体匹配，在线实测召回成都中电 2 条（26/27 各 1）与荃森 3 条旧名案件，自动剔除同名前缀不同主体（成都中电线缆）。
2. **三层链路尚未切流**：`pipeline` 与 `register_layered.py` 已具备，但 `config/runtime.json` 默认未开启 `layered_registration`，08:30 仍走旧 `diff-card` 链路；`snapshot_layer` 第一层目前只接了爱企查源，15、19–23、25–27、29–31、33–35 在表一标 `no_source`。切流前需核对 T1/T2/T3 口径与去重，避免新旧链路重复写表。
3. **采集侧待改（已定位、未动手）**：
   - `detail_layer.py` 的 `_fetch_aiqicha` 对 16/17/18/28 全量 inflate 且未传 `nap`，与适配器内的按需 + 节拍不一致，队列大时易触发风控；
   - `scripts/collect_aiqicha_factors.py` 的 `STOCK_EP` 仅含 11/24/28/17/18 五个端点，未覆盖 12/14/16/13，也未回写 `aiqicha_details`；
   - 爱企查适配器新行为（`_BufferedConn` 原子写库、`stable_source_id`、`total=0` 保护、16 自愈、20 条顺延、BDUSS 校验、GET 重试等）尚未沉淀进 `tests/`；另有 `_DC_DETAILS_RE` 非贪婪正则可改进、`searcher.close` 未 try/finally、静态 Cookie 未入 jar、UA 与 CDP 版本一致性、13 行政处罚 tabs 求和口径、16 两端点 `item_key` 前缀等待确认；
   - `pace` 按家次而非 HTTP 请求数计日配额。
4. **aiqicha 免费权限限制**：12/14/16/13 已接（13 仅 tabs 计数，明细被 `limitForward` 配额墙拦截）；17/18 免费明细与 17/18/28 详情已补抓；裁判文书等其余司法明细仍锁权限不可见；01–09 历史工商变更明细仍只见总次数，无法回填 T1；`09 实控人` 姓名脱敏（如 `李*`、`**%`）只能近似比对；`32 对外投资` 仅取总数（明细走天眼查 `/sinvest`）。15/29/30/31 天眼查有页面但 `parse_tables` 无解析分支（队列明细标待补），33/35 无自动源；T1 对应列保留原值不清空。34 商票逾期已接票交所官方月频《信用信息未披露名单》（`shcpe_adapter`）。
5. **商业明细与官网路由层未建**：天眼查 `tyc_adapter` / `tyc_invest_adapter` 已作为 CDP 过渡通道接入 21/22/23/32，但仍缺「商业源计数 diff → 按因子标签路由官网 → 被拦进人机协同队列并落 T2『明细待补』」的调度层与队列表；zxgk / gsxt / 信用中国 / 税务局官网适配器均未开发。
6. **本地源库缺失**：`data/source/{bankruptcy.db, ali_assets.db}` 不存在，`bankruptcy` / `auction` 两个 db 型适配器默认不启用（`orchestrator.DEFAULT_SOURCES` 只含在线三源）。
7. **T7 未建**：`config.runtime.json` 的 `tables.t7` 为空，`send_report` 会跳过写 T7，不抛错；`report_chat_id` 未配置时每日卡片按配置跳过发送。
8. **`scripts/` 统一从 `config/runtime.json` 读配置**（公共模块 `scripts/common_cfg.py`）：
   - 三源流水线走独立脚本 `run_sentinel_collectors.bat`（`cli run --feishu`，可用 `RISK_PYTHON` / `RISK_CONFIG` 覆盖解释器与配置路径）；**不改动 `scripts/run_daily.bat`**（保持与目标 `main` 完全一致）；
   - 一次性建表/改表/旧表迁移脚本已于 2026-12-29 清理出库（git 历史可追溯）；
   - 旧商业脚本 `collect_commercial.py` / `collect_tyc_basic.py` / `daily_diff.py` / `update_t5_basic.py` 依赖 `data/coverage_raw.json` 与 CDP（取自 `common_cfg` 的 `cdp_url`）；`collect_tyc_details_all.py`（天眼查 `/sifa` `/jingxian` 明细）与 `collect_official_details.py` 保留，Base token / 表 ID / CDP 地址从 `common_cfg` 读取，消除硬编码；
   - `daily_card.py`（每日卡片发「风控哨兵群」）与 `weekly_report/publisher.py`：`daily_card.py` 的 T3 表 ID 从配置读取并兼容 `lark-cli` 分页日志头 JSON 解析；`send_report`/`send_text` 配置了 `feishu.report_chat_id` 则用 `--chat-id` 发群，否则用 `--user-id` 发 `report_user_id`；周报模块保持朱紫怡实现，仅在图表底部图注补充 rmfygg 近似口径说明；
   - 文档待同步：`docs/因子查询方式盘点.md` 的 Cookie 优先级说明需补「静态 Cookie 须含非空 BDUSS」；`docs/T4_数据源信息表.xlsx` 与飞书 T4 表双边同步。
9. **计划任务残留**：如曾注册 `Sentinel*` 计划任务，需手动核查：`schtasks /query /fo LIST | findstr Sentinel`。

## 10. 下一步（按优先级）

1. 纯采集加固收尾：给 `detail_layer.py` 补节拍与按需 inflate；`collect_aiqicha_factors.py` 补齐 `12/14/16/13` 并回写详情；把 MR !10 的 4 类新增行为沉淀为 `tests/` 单测；
2. 在测试环境跑通三层链路（`pipeline --layer all` → `register_layered.py --dry-run` → 真写核对），确认 T1/T2/T3 去重口径后再打开 `layered_registration` 切流；
3. 补齐 15/29/30/31 的解析分支或替代源，评估 21/22/23 的 CDP 稳定性并逐步迁入纯 requests 通道；
4. 实现「商业源快照计数 diff → 按因子标签路由对应官网 → 查到落 T2 / 被拦进人机协同队列并落 T2『明细待补』」调度层；
5. 补齐债券违约（33）、评级下调/实控人风险（35）专项来源与规则完善；观察 34 商票逾期每月 12 日票交所月频任务的首期结果。
