# 数据字典（DATA_DICTIONARY）

## 一、SQLite（D:\risk-sentinel\data\sentinel.db，WAL 模式）

### companies（监控清单快照，T1 企业总表为唯一人工维护入口）

| 列 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | 本地自增 |
| name | TEXT UNIQUE | 企业完整登记名（采集匹配键，必须全称） |
| credit_code | TEXT | 18 位统一社会信用代码（可空；跨系统匹配最可靠锚点） |
| tag | TEXT | T1「主体类别」：朗基系 / 合作方 / 子公司 / 关联项目主体 / 其他 |
| relation | TEXT | T1「与我方关系」：自有托管 / 合作 / 债权 / 担保 / 其他（2026-12-28 迁移新增） |
| open_status | TEXT | T1「当前存续状态」：存续 / 在业 / 注销 / 吊销 等（2026-12-28 迁移新增） |
| is_core | INTEGER | 1=核心（月度抽检+未来 MCP 兜底范围） |
| status | TEXT | active / paused / removed（T1 无状态列，同步一律 active；T1 删除的标 removed，不物理删） |
| base_record_id | TEXT UNIQUE | T1 record_id（差量同步键） |
| synced_at / notes | TEXT | 同步时间 / 备注（程序不解析） |

> 迁移机制：`bootstrap._migrate(conn)` 用 `pragma_table_info` 检查后 `ALTER TABLE ADD COLUMN`，`_MIGRATIONS` 列表为 `[("companies","relation","TEXT"), ("companies","open_status","TEXT")]`。

### signals（归一化信号，核心产出）

| 列 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | |
| norm_key | TEXT UNIQUE | `{企业名}\|{信号类型}\|{公告ID/文号}`（防重播核心） |
| company_name | TEXT | 冗余企业名 |
| signal_type | TEXT | 见下方枚举 |
| severity | TEXT | P0/P1/P2（SEVERITY 映射） |
| case_no | TEXT | 提取案号（正则 `[（(]\d{4}[)）][一-龥\d]{1,25}?号`），无案号时=公告 ID |
| court / amount | TEXT | 法院 / 金额（查询层上线后有值） |
| detail | TEXT(JSON) | 字段包：渠道原始字段 + title/url；卡片模板渲染来源 |
| sources | TEXT(JSON数组) | 命中渠道列表，跨源同事件追加（双源印证） |
| evidence_path | TEXT | 原始响应快照路径（data\evidence\） |
| first_seen / last_seen | TEXT | 首见/最近见时间 |
| confirmed | INTEGER | 爱企查确认过=1 |
| pushed | INTEGER | 已推送=1（防重复推送） |
| push_level | TEXT | instant / evening / weekly |

**signal_type 枚举**：bankruptcy / court_meeting / investor_recruit / executed / shixin / zhongben / limit_high / equity_freeze / tax_violation / owe_tax / penalty_large / penalty / litigation / **judgment** / change_record / business_abnormal / status_change / risk_change

> `judgment`（2026-12-28 新增）：rmfygg 裁判文书公告，P2，映射 L19。
> `detail.backfill`（bool，2026-12-28 新增）：`true` 表示首次回填的历史变更（aiqicha `selfIntelData`），
> `base_write.signals_since` 会排除这类信号，不进 T2/T3（DECISIONS #18）。

### runs（每次采集运行流水，心跳与补跑依据）

| 列 | 说明 |
|---|---|
| channel | pccz / rmfygg / zxgk / creditchina / gsxt / aiqicha |
| started_at / ended_at | 起止时间（补跑窗口计算用） |
| status | ok / partial（部分成功，已抓数据保留）/ failed / skipped |
| companies_ok / companies_empty / companies_error | 有效页数 / 无效页数 / 错误数 |
| new_signals | 本轮新增信号数 |
| note | 窗口或备注 |

### scan_state（企业×渠道滚动台账，pace 与回写依据）

| 列 | 说明 |
|---|---|
| (company_id, channel) | PK |
| last_ok_date | 上次有效查询日期（滚动批"最久未查优先"） |
| last_result | ok / empty（empty=被拦/失败，绝不据此写无风险） |

## 二、飞书多维表格「合作主体风险监测台账」（token 见 config，不入库）

Base token：`config.json → base_token`（`AqycbtJf6aTxe1sWVDLcKIh8nVe`）。2026-12-28 外部改版后**共 7 张表**（T2a 被删除）：

| 表 | config 键 | 表 ID | 角色 | 哨兵权限 |
|---|---|---|---|---|
| T1 企业总表 | `base_table_id` | `tblZqMYe4FZBCGG1` | 企业清单唯一数据源，31 家 / 55 字段 | 只读（watchlist 同步） |
| T2 异常总表 | `summary_table_id` | `tblbaSUefWWasPmB` | **事件流**，165 条 / 23 字段（外部汇总行 + 哨兵明细行） | 只追加明细行（幂等差量） |
| T3 每日新增异常 | `daily_table_id` | `tbllN2u9z1rrzUaC` | 当日增量事件流，14 字段 | 只增（幂等差量） |
| T4 数据源表 | `source_table_id` | `tbl1g8omAIStHf7Q` | 35 因子 → 官方源/备选源，运维参考 | 不写 |
| T5 基础信息 | `profile_table_id` | `tblDmR8yEGWCCSyf` | 工商画像 | 不写 |
| T6 查询与核验记录 | `verify_table_id` | `tbltlMVBPPW8oDSx` | 核验留痕，709 条 | 不写 |
| T8 我方关联信息 | `relation_table_id` | `tblNnSeOUlZAQshL` | 敞口 / 角色 | 不写 |

### T1 企业总表（只读身份列，字段名逐字对应 `watchlist.py` 常量）

| 字段 | 映射到 | 说明 |
|---|---|---|
| 企业名称 | companies.name | 完整登记名（采集匹配键） |
| 统一社会信用代码 | companies.credit_code | 18 位 |
| 主体类别 | companies.tag | 朗基系 / 合作方 / 子公司 / 关联项目主体 / 其他 |
| 与我方关系 | companies.relation | 自有托管 / 合作 / 债权 / 担保 / 其他 |
| 当前存续状态 | companies.open_status | 存续 / 在业 / 注销 / 吊销 |
| record_id | companies.base_record_id | 差量同步键 |

> T1 另有 50+ 因子列（`01 企业名称变更` … `35 评级下调/实控人风险`），哨兵不写；匹配时先按 record_id，未命中回退按企业名称（旧台账迁移导致 record_id 变化）。

### T2 异常总表（事件流，只追加明细行，`base_write.py`）

> **2026-12-28 外部改版**：T2 从「因子计数快照」（27 列）变为「事件流」（23 列），
> T2a 被删除。因子计数列（`20 被执行人` 等）已不在 T2，计数现由 T1 承载。

23 列：企业名称 / 事件一级(select) / 事件二级(text) / 严重度(select) / 处置状态(select) /
事件摘要(text) / 案号/文号 / 法院/机关 / 涉及金额(number) / 事件日期(datetime) / 原文链接(url) /
建议动作 / 对我方影响 / 变动前 / 变动后 / 统一社会信用代码 / 主体类别(select) / 与我方关系(select) /
当前存续状态 / 关联项目/资产包 / 责任跟进人(user) / 备注 / 事件ID(auto_number)

**两类行共存，靠「备注」区分**：

| 行类型 | 谁写 | 备注值 | 事件摘要形态 |
|---|---|---|---|
| 汇总行 | 外部采集侧（天眼查） | `汇总行` | 「欠税公告：2条（汇总，明细待补）」 |
| 外部明细行 | 外部采集侧 | `欠税公告明细（天眼查经营风险页）` | 「欠税公告-土地增值税 368,461,789.07元」 |
| **哨兵明细行** | **哨兵** | **`哨兵自动写入｜来源：rmfygg`** | **「起诉状副本及开庭传票｜（2026）津0319民初34663号」** |

哨兵写入字段：企业名称 / 事件一级 / 事件二级 / 严重度 / 处置状态(固定「待确认」) / 事件摘要 /
案号/文号 / 法院/机关 / 涉及金额 / 事件日期 / 原文链接 / 建议动作 / 对我方影响 /
变动前 / 变动后 / 统一社会信用代码 / 主体类别 / 与我方关系 / 当前存续状态 / 备注。

- 身份四列（统一社会信用代码/主体类别/与我方关系/当前存续状态）取自 SQLite `companies`（T1 同步值）；
- **只写有因子映射的实质事件**：`risk_change`（风险总量 ±N 的计数差值）无事件实体，只进 T3；
- 幂等：`(企业名称, 事件二级, 事件摘要)` 或 `(企业名称, 事件二级, 案号/文号)` 任一命中即跳过；
- 事件日期只写 `YYYY-MM-DD`（写字符串，飞书 datetime 自动落当天零点）；涉及金额为 null 时不写。

**口径对齐（`base_schema`，均以台账现网为准）**：

- 事件二级 = 因子名去编号：`20 被执行人` → `被执行人`；`change_record` 落 L01 时写「工商变更」不写「企业名称变更」
- 事件一级 4 处覆盖：L13 行政处罚→**信用**、L24 股权冻结→**司法执行**、L28 股权出质→**担保抵押**、L15 欠薪劳动争议→**税务**
- 严重度按二级重标（`base_write.TABLE_SEVERITY`）：司法拍卖/失信/股权冻结/被执行人/破产=P0，限高/终本/欠税/股权出质/行政处罚/抵押=P1，开庭/立案/裁判文书/欠薪=P2
- 建议动作 / 对我方影响按一级取现网文案（`ADVICE_BY_LEVEL`），不臆造按二级细分

### T3 每日新增异常（只增，幂等键 5 元组）

> **现网结构已由外部侧重构**（原「异常因子 / 新增条数」列已删除）：14 列为
> 日期(datetime) / 企业名称 / 事件一级(select) / 事件二级(text) / 严重度 / 处置状态 /
> 事件摘要 / 原文链接 / 统一社会信用代码 / 变动前 / 变动后 / 建议动作 / 对我方影响 / 备注。

幂等键：`(日期, 企业名称, 事件一级, 事件二级, 事件摘要)`。
T3 的「事件一级」选项**没有「信用」**（只有 7 个选项），写 T3 时 L13 行政处罚降级为「其他」
（`T3_LEVEL_FALLBACK`）——不擅自给外部表新增选项。

### 因子映射（`base_schema.py`，三表列名唯一原件）

- `FACTORS[fid]` = `{name: T1 完整列名, t2: 旧 T2 计数短列名或 None（已失效，留作参考）, level: 事件一级}`
- `SIGNAL_TO_FACTOR`：bankruptcy→L27 / court_meeting→L27 / investor_recruit→L27 / litigation→L18 / executed→L20 / shixin→L21 / limit_high→L22 / zhongben→L23 / equity_freeze→L24 / penalty→L13 / penalty_large→L13 / tax_violation→L14 / owe_tax→L14 / business_abnormal→L11 / status_change→L10 / **judgment→L19** / change_record→L01 / risk_change→None
- `factor_for_signal(signal_type, detail)`：破产类按公告阶段细分——`ajlx + title` 含「申请」且不含「受理」→ **L26**，否则 L27
- `factor_short_name(fid)`：去编号短名（T2/T3 事件二级口径）
- `factor_event_level(fid)`：台账事件一级（含 `LEVEL_OVERRIDE` 4 处覆盖）
- `signal_labels(signal_type, detail)` → `(事件二级, 事件一级, 因子ID)`，无因子时因子ID 为空串
- `advice_for_level(level)` → `(建议动作, 对我方影响)`
- `AIQ_CHANGE_TO_FACTOR`（2026-12-28 新增，爱企查 `selfIntelData.changeContent` → 因子）：

  | changeContent | 因子 | signal_type |
  |---|---|---|
  | 新增 限制消费令 变更 | L22 | limit_high |
  | 新增 被执行人 | L20 | executed |
  | 新增 法院公告 / 新增 开庭公告 | L18 | litigation |
  | 新增 终本案件 变更 | L23 | zhongben |
  | 新增 破产重整 变更 | L27 | bankruptcy |
  | 新增 法定代表人 变更 | L06 | change_record |
  | 新增 其他工商信息 变更 / 未识别值 | L01 | change_record |

  实测 31 家共 75 条明细，分布：限制消费令 25 / 被执行人 13 / 法院公告 12 / 其他工商信息 10 / 开庭公告 9 / 终本案件 3 / 破产重整 2 / 法定代表人 1。
  `factor_for_aiq_change(change_content)` 返回 `(fid, signal_type)`，未知值兜底 `(L01, change_record)`。

## 三、飞书群与 bot

| 项 | 说明 |
|---|---|
| bot | 飞书自建应用「风控哨兵」，lark-cli profile `sentinel` |
| 群 | 「风控哨兵」群（chat_id 在 config）；接收 P0 即时卡、每日三色卡、周报、心跳告警 |
| 固定文档 | 「风控哨兵·每日详情」每日 18:00 覆写（daily_doc_id 在 config） |
| 备份文件夹 | 「哨兵日报备份」每日一份 哨兵日报-YYYYMMDD.docx（backup_folder_token 在 config） |
| open_id 注意 | **open_id 按应用隔离**：灯泡应用（claude-app）签发的 open_id 在哨兵应用下无效（99992361 open_id cross app） |

## 四、Base 字段同步解析注意

- lark-cli `base +record-list` 返回**位置数组嵌套**：记录在 `data.data`（数组），字段名在 `data.fields`（同名平铺列表），record_id 在 `data.record_id_list`——必须 zip 映射，不存在 items/records 键
- select 字段读回是**单元素列表**（写的时候写字符串，读的时候是 `["P1"]`）→ 判重/比较前必须用 `base_write._txt()` 或 `watchlist._val()` 归一，否则 `AttributeError: 'list' object has no attribute 'strip'`
- `--json @file` / `--file` 只收 **cwd 相对路径**（需临时目录 + `cwd=` 参数）；多行长文本用 node 直调 argv 传参（.cmd shim 会拆坏换行）
- 批量写接口：`+record-batch-create`（`{"create_records":[{列:值}]}`）/ `+record-batch-update`（`{"update_records":{rec_id:{列:值}}}`），每批 ≤50 条（BATCH=50，飞书上限 200 留余量）
- 删记录：`+record-delete --json '{"record_id_list":[...]}' --yes`（high-risk-write 需 --yes）
