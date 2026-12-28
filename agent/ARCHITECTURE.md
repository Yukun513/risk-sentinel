# 架构（ARCHITECTURE）

## 一、运行环境

- Windows 11 本机；Python 3.14（`python -X utf8` 运行，中文写 UTF-8 文件、终端只打 ASCII）
- 依赖：stdlib（urllib/sqlite3/json）+ playwright（Playwright 内置 Chromium）
- lark-cli（npm）经 **node 直调** `node_modules/@larksuite/cli/scripts/run.js`（不走 .cmd shim）——统一收敛在 `src/lark_cli.py`
- 通知身份：飞书自建应用「风控哨兵」，lark-cli profile `sentinel`，只走 bot 身份；user 身份仅 bootstrap 与 doc 覆写用（user token 靠每日任务滚动续期）

## 二、数据流总览

```
飞书 Base「合作主体风险监测台账」
  T1 企业总表（企业清单唯一人工维护入口，只读）
    │ 每任务启动 watchlist.sync（bot→user 身份兜底）
    ▼
SQLite D:\risk-sentinel\data\sentinel.db
  companies(31) / signals / runs / scan_state
    ▼
采集层 collectors\（见 BUSINESS_LOGIC 二）
  pccz.py  rmfygg.py  aiqicha.py  creditchina.py(搁置)
    │ 命中 → signal_engine.ingest（防重播四层 + evidence 快照 + 模板渲染）
    ├─ P0 → notifier.send_text 即时推群
    ├─ 轮末 → base_write.run() 三表事件流回写
    ▼
每日 18:00 daily_digest.py
  固定文档 overwrite + 云文件夹备份 + 三色交互卡片
    ▼
周五 17:00 weekly_report.py（聚合 signals 表）
每日 08:30 heartbeat.py（静默正常，异常告警）
```

### 回写目标（两张表，`base_write.py` + `base_schema.py`）

> 2026-12-28 台账外部改版：**T2a 异常明细表被删除**，T2 由「因子计数快照」改为「事件流」。
> 原 T2a 的明细职责并入 T2 明细行；原 T2 的因子计数列已不存在（因子计数现由 T1 承载）。

| 表 | config 键 | 表 ID | 写入语义 |
|---|---|---|---|
| T2 异常总表 | `summary_table_id` | `tblbaSUefWWasPmB` | **只追加明细行**（备注=`哨兵自动写入｜来源：…`），不动外部采集侧写的「汇总行」（备注=汇总行）。一行一事件：企业/一级/二级/严重度/摘要/案号/法院/金额/事件日期/链接/建议动作/对我方影响/身份四列。只写有因子映射的实质事件（`risk_change` 计数差值不写） |
| T3 每日新增异常 | `daily_table_id` | `tbllN2u9z1rrzUaC` | 当日增量行（日期/企业名称/事件一级/事件二级/严重度/事件摘要/原文链接/备注）；按 (日期, 企业, 一级, 二级, 摘要) 幂等判重 |

幂等：T2 明细行按 (企业, 二级, 摘要) 与 (企业, 二级, 案号) 双键；T3 按 5 元组。先拉全表建键集，只写差量。

台账口径对齐（`base_schema`）：事件二级用去编号短名（`20 被执行人` → `被执行人`）；
事件一级有 4 处覆盖（行政处罚→信用、股权冻结→司法执行、股权出质→担保抵押、欠薪劳动争议→税务）；
严重度按二级重标（`TABLE_SEVERITY`，被执行/终本=台账标 P1、股权冻结标 P0）；
T3 无「信用」选项，写 T3 时降级为「其他」。

只读表（程序不写）：T4 数据源表（35 因子）、T5 基础信息、T6 查询与核验记录、T8 我方关联信息。

## 三、代码目录

```
src/
├─ lark_cli.py         lark-cli 唯一调用层（node 直调 run.js + bot→user 兜底 + --json 去重）
├─ bootstrap.py        SQLite schema（companies/signals/runs/scan_state）+ get_conn + 增量迁移
├─ config.json         真实配置（gitignore）；config.example.json 为模板
├─ base_schema.py      新台账因子映射唯一原件（L01–L35 / SIGNAL_TO_FACTOR / 事件一级覆盖 / 短名解析 / 台账口径文案）
├─ pace.py             节奏纪律唯一原件（间隔/日配额/连续无效停手/滚动选取）
├─ notifier.py         通知层：node 直调 lark-cli；send_text/send_group/mget_content/log
├─ watchlist.py        T1 企业总表 ↔ SQLite companies 同步
├─ signal_engine.py    SEVERITY/TEMPLATES/render_card/extract_case_no/ingest（防重播核心）
├─ base_write.py       两表事件流回写（T2 追加明细行 / T3 每日新增；幂等差量，支持 --dry-run）
├─ daily_digest.py     每日三色卡 + 固定文档覆写 + 云备份
├─ weekly_report.py    周五周报生成推送
├─ heartbeat.py        心跳自检（静默正常/异常告警，含连续掉线天数计算）
├─ run_task.py         统一任务入口（sync/pccz/rmfygg/aiqicha/daily/heartbeat/weekly/catchup）
├─ register_tasks.py   schtasks 注册（幂等 /f 覆盖；--remove 全删）
├─ probe_cc_flow.py    creditchina 探测脚本（v5，独立运行，非生产链路）
└─ collectors/
   ├─ pccz.py          破产网（requests 直连，按企业 cbt 搜索）
   ├─ rmfygg.py        法院公告网（requests 直连，逐企业 searchContent）
   ├─ aiqicha.py       爱企查（requests+cookie，总量 delta 比对 + 变更明细 selfIntelData）
   └─ creditchina.py   信用中国（Playwright，搁置中，--discover 探测模式）
```

> 已删除：`setup_base.py`（仅服务旧 Base「哨兵清单」的建列脚本，旧 Base 已删）、`probe_aq_requests.py`（引用不存在的 `collectors.aiqicha.new_ctx`，不可运行）。

## 四、调度表（schtasks，register_tasks.py 幂等注册）

| 任务名 | 计划 | 入参 |
|---|---|---|
| SentinelPccz0930 / 1330 / 1730 | 每日三次 | pccz |
| SentinelRmfygg1030 | 每日 10:30 | rmfygg |
| SentinelAiqicha1130 | 每日 11:30 | aiqicha（主批，300 家约 100 分钟） |
| SentinelAiqicha1500 | 每日 15:00 | aiqicha（当天未查补齐，上午跑完则 0 家跳过） |
| SentinelDailyDigest | 每日 18:00 | daily |
| SentinelHeartbeat0830 | 每日 08:30 | heartbeat |
| SentinelWeeklyFri1700 | 每周五 17:00 | weekly |
| SentinelStartupCatchUp | 开机登录触发 | catchup（各渠道超时效先补跑） |

## 五、外部端点备忘（2026-12-24 实测）

### pccz 破产网（纯 requests）
- 当前主线：**按企业名 cbt 搜索**（2026-12-24 傍晚重构，替代原按天分窗）
- 列表：`POST https://pccz.court.gov.cn/pcajxxw/pcgg/gglb`，form：`lx=0&wslx=0&ajlx=&start=YYYY-MM-DD&end=YYYY-MM-DD&pageNum=N`
- 返回 HTML 片段；条目正则 `title=...` + `class="ajlx"` + `class="date"`；详情 `pcgg/ggxq?id=公告ID`
- 偶发 404 为瞬时，每页重试 3 次退避 10s；**pageNum>50 服务端拒绝**（按天分窗时代遗留约束，翻页深时仍会触顶）

### rmfygg 法院公告网（纯 requests）
- 列表：`POST https://rmfygg.court.gov.cn/web/rmfyportal/noticeinfo?p_p_id=noticelist_WAR_rmfyportal...&p_p_resource_id=initNoticeList...`（query 串固定）
- body：`_noticelist_WAR_rmfynoticeListportlet_searchContent={企业名}` + `aoData`（DataTable 数组 JSON，iDisplayLength 硬上限 15）
- 返回 JSON：`data[]{noticeContent, tosendPeople, noticeCode, court, publishDate, noticeType, uuid}`
- 详情链接：`noticedetail?t={uuid}&paramStr={uuid}`；noticeType 过滤参数服务端无效
- 公告类型映射（2026-12-28 起）：`送达公告/开庭公告/破产文书 → litigation`、**`裁判文书 → judgment`（新增放开，L19）**

### aiqicha 爱企查（requests + cookie）
- 路线：requests + 浏览器 cookie 直调（`_rpc` 类接口），**绕过百度自动化检测**（stealth 路线实测无效）
- 口径一：**总量 delta 比对**（自身风险总量 / 关联风险总量变化）
- 口径二（2026-12-28 新增）：**变更明细** `GET /riskv2/riskBannerTotalajax?pid={pid}` → `data.selfIntelData[]`，逐条 `{changeDate, changeContent}`。**不受 limitForward 配额墙限制**（`selfRiskajax`/`unionRiskajax` 仍被拦 `remainCount:0,list:[]`）；需 `Referer: company_detail_{pid}`。每企业 1 次请求，31 家/天近零成本
- 变更内容 → 因子：`base_schema.factor_for_aiq_change`，实测 8 种取值 → L22/L20/L18(法院+开庭)/L23/L27/L06/L01，兜底 L01
- 回填隔离：`selfIntelData` 是**历史**明细，首次接入按企业判 `silent=True` + `detail.backfill=True`，`base_write.signals_since` 过滤 backfill，不写进共用台账（DECISIONS #18）
- 配额：渠道独立 300 家/日（`pace.channel_daily_max.aiqicha`），20s 间隔

### 已知拦截
- creditchina：加速乐 WAF（curl 403；MCP 真浏览器因本机代理卡挑战页；Playwright 须 `--no-proxy-server`）
- zxgk/gsxt：412+瑞数系动态防护（当前搁置，见 DECISIONS.md #12）

## 六、测试与验收方式

- 各模块 `python -m py_compile` 通过
- pace：实库冒烟（配额/落账/滚动选取）
- 防重播：四场景测试套（同 ID/跨源同案号/新案号/异类型）在 signal_engine 上跑通
- 采集器：真实渠道批跑，runs 表 status=ok、信号落库、evidence 存档
- 推送：notifier mget_content 回读校验
- 回写：`base_write.write_daily` 幂等复跑差量为 0；无信号日返回 `signals:0` 安全跳过
- 无人值守：连续 3 天 schtasks 自动运行、心跳无告警（待观察，2026-12-24 起算）
