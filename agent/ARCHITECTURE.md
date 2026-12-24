# 架构（ARCHITECTURE）

## 一、运行环境

- Windows 11 本机；Python 3.14（`python -X utf8` 运行，中文写 UTF-8 文件、终端只打 ASCII）
- 依赖：stdlib（urllib/sqlite3/json）+ playwright（Playwright 内置 Chromium）
- lark-cli（npm）经 **node 直调** `node_modules/@larksuite/cli/scripts/run.js`（不走 .cmd shim）
- 通知身份：飞书自建应用「风控哨兵」，lark-cli profile `sentinel`，只走 bot 身份；user 身份仅 bootstrap 与 doc 覆写用（user token 靠每日任务滚动续期）

## 二、数据流总览

```
飞书 Base「哨兵清单」(人工唯一维护入口)
    │ 每任务启动 lark-cli 同步（bot→user 身份兜底）
    ▼
SQLite D:\risk-sentinel\data\sentinel.db
  companies(31) / signals / runs / scan_state
    ▼
采集层 collectors\（见 BUSINESS_LOGIC 二）
  pccz.py(轮询)  rmfygg.py(日批)  creditchina.py(开发中)  aiqicha.py(待开发)
    │ 命中 → signal_engine.ingest（防重播四层 + evidence 快照 + 模板渲染）
    ├─ P0 → notifier.send_text 即时推群
    ├─ 轮末 → base_write.run(channel) 回写 Base 信号列
    ▼
每日 18:00 daily_digest.py
  固定文档 overwrite + 云文件夹备份 + 三色交互卡片
    ▼
周五 17:00 weekly_report.py（聚合 signals 表）
每日 08:30 heartbeat.py（静默正常，异常告警）
```

## 三、代码目录

```
src/
├─ bootstrap.py        SQLite schema（companies/signals/runs/scan_state）+ get_conn
├─ config.json         真实配置（gitignore）；config.example.json 为模板
├─ pace.py             节奏纪律唯一原件（间隔/日配额/连续无效停手/滚动选取）
├─ notifier.py         通知层：node 直调 lark-cli；send_text/send_group/mget_content/log
├─ watchlist.py        Base↔SQLite 清单同步（位置数组嵌套解析 + bot→user 兜底）
├─ signal_engine.py    SEVERITY/TEMPLATES/render_card/extract_case_no/ingest（防重播核心）
├─ base_write.py       Base 八列回写（有风险/无风险/未查成；渠道→列映射）
├─ daily_digest.py     每日三色卡 + 固定文档覆写 + 云备份
├─ weekly_report.py    周五周报生成推送
├─ heartbeat.py        心跳自检（静默正常/异常告警，含连续掉线天数计算）
├─ run_task.py         统一任务入口（sync/pccz/rmfygg/daily/heartbeat/weekly/catchup）
├─ register_tasks.py   schtasks 注册（幂等 /f 覆盖；--remove 全删）
└─ collectors/
   ├─ pccz.py          破产网（requests 直连，按天分窗绕 50 页上限）
   ├─ rmfygg.py        法院公告网（requests 直连，逐企业 searchContent）
   ├─ creditchina.py   信用中国（Playwright，开发中，--discover 探测模式）
   └─ aiqicha.py       爱企查（待开发）
```

## 四、调度表（schtasks，register_tasks.py 幂等注册）

| 任务名 | 计划 | 入参 |
|---|---|---|
| SentinelPccz0930/1330/1730 | 每日三次 | pccz |
| SentinelRmfygg1030 | 每日 10:30 | rmfygg |
| SentinelDailyDigest | 每日 18:00 | daily |
| SentinelHeartbeat0830 | 每日 08:30 | heartbeat |
| SentinelWeeklyFri1700 | 每周五 17:00 | weekly |
| SentinelStartupCatchUp | 开机登录触发 | catchup（各渠道超时效先补跑） |

## 五、外部端点备忘（2026-12-24 实测）

### pccz 破产网（纯 requests）
- 列表：`POST https://pccz.court.gov.cn/pcajxxw/pcgg/gglb`，form：`lx=0&wslx=0&ajlx=&start=YYYY-MM-DD&end=YYYY-MM-DD&pageNum=N`
- 返回 HTML 片段；条目正则 `title=...` + `class="ajlx"` + `class="date"`；详情 `pcgg/ggxq?id=公告ID`
- 偶发 404 为瞬时，每页重试 3 次退避 10s；**pageNum>50 服务端拒绝**→按天分窗

### rmfygg 法院公告网（纯 requests）
- 列表：`POST https://rmfygg.court.gov.cn/web/rmfyportal/noticeinfo?p_p_id=noticelist_WAR_rmfyportal...&p_p_resource_id=initNoticeList...`（query 串固定）
- body：`_noticelist_WAR_rmfynoticeListportlet_searchContent={企业名}` + `aoData`（DataTable 数组 JSON，iDisplayLength 硬上限 15）
- 返回 JSON：`data[]{noticeContent, tosendPeople, noticeCode, court, publishDate, noticeType, uuid}`
- 详情链接：`noticedetail?t={uuid}&paramStr={uuid}`；noticeType 过滤参数服务端无效

### 已知拦截
- creditchina：加速乐 WAF（curl 403；MCP 真浏览器因本机代理卡挑战页；Playwright 须 `--no-proxy-server`）
- zxgk/gsxt：412+瑞数系动态防护（放弃直连，见 DECISIONS.md #3）

## 六、测试与验收方式

- 各模块 `python -m py_compile` 通过
- pace：实库冒烟（配额/落账/滚动选取）
- 防重播：四场景测试套（同 ID/跨源同案号/新案号/异类型）在 signal_engine 上跑通
- 采集器：真实渠道批跑，runs 表 status=ok、信号落库、evidence 存档
- 推送：notifier mget_content 回读校验
- 无人值守：连续 3 天 schtasks 自动运行、心跳无告警（待观察，2026-12-24 起算）
