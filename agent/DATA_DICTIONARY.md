# 数据字典（DATA_DICTIONARY）

## 一、SQLite（D:\risk-sentinel\data\sentinel.db，WAL 模式）

### companies（监控清单快照，Base 为唯一人工维护入口）

| 列 | 类型 | 说明 |
|---|---|---|
| id | INTEGER PK | 本地自增 |
| name | TEXT UNIQUE | 企业完整登记名（采集匹配键，必须全称） |
| credit_code | TEXT | 18 位统一社会信用代码（可空；跨系统匹配最可靠锚点） |
| tag | TEXT | 单选：自有托管 / 合作方 / 拟投 |
| is_core | INTEGER | 1=核心（月度抽检+未来 MCP 兜底范围） |
| status | TEXT | active / paused / removed（removed 本地保留不物理删） |
| base_record_id | TEXT UNIQUE | 飞书 record_id（差量同步键） |
| synced_at / notes | TEXT | 同步时间 / 备注（程序不解析） |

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

**signal_type 枚举**：bankruptcy / court_meeting / investor_recruit / executed / shixin / zhongben / limit_high / equity_freeze / tax_violation / owe_tax / penalty_large / penalty / litigation / change_record / business_abnormal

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

## 二、飞书 Base「哨兵清单」（token 见 config，不入库）

### 维护列（人工）

| 字段 | 类型 | 取值 |
|---|---|---|
| 企业名称 | 文本 | 完整登记名（**字段名与 watchlist.FIELDS 逐字对应，勿改名**） |
| 信用代码 | 文本 | |
| 标签 | 单选 | 自有托管 / 合作方 / 拟投 |
| 核心 | 复选框 | |
| 状态 | 单选 | active / paused / removed |
| 备注 | 文本 | 程序不解析 |

### 信号列（系统回写，base_write.py）

八列全部**单选：有风险 / 无风险 / 未查成**，留空=尚未纳入扫描：

破产 ｜ 失信 ｜ 限高 ｜ 终本 ｜ 行政处罚 ｜ 欠税/税收违法 ｜ 经营异常 ｜ 被执行

- 回写规则：有效扫描+命中→有风险；有效扫描+未命中→无风险；失败/被拦→未查成
- 渠道→列映射见 base_write.CHANNEL_COVERS；轮询型渠道查不到公告不写无风险
- 涉诉公告故意不设列（量大会打花面板，归周报）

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
- select 字段值是 `[名称]` 单元素列表，取 `v[0]`
- `--json @file` / `--file` 只收 cwd 相对路径；多行长文本用 node 直调 argv 传参（.cmd shim 会拆坏换行）
