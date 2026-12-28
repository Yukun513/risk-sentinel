# 风控哨兵（risk-sentinel）操作手册

> 24h 监控企业风险信号（涉诉/被执行/破产），P0 即时推送 + 每日 P1 汇总 + 周五周报。
> 纯 Python 无人值守，不依赖 Claude 会话；本 skill 供任何 agent 接手维护。
> 代码资产：`D:\risk-sentinel\`（本手册只写运维口径，勿在此重复实现）。

## 系统状态（2026-12-28 更新）

- **渠道已上线**：破产网 pccz（3 次/日）+ 法院公告网 rmfygg（日批逐企业）+ 爱企查 aiqicha（日批 300 家）
- **渠道未上线**：信用中国 creditchina（搁置）/ 执行网 zxgk（实测不可接入，DECISIONS #19）/ 公示系统 gsxt（砍）
- 监控清单：飞书多维表格「合作主体风险监测台账」T1 企业总表，31 家朗基系测试批次（T1 为唯一人工维护入口，本地只读快照）

## 关键约定

| 项 | 值 |
|---|---|
| 台账 Base | `AqycbtJf6aTxe1sWVDLcKIh8nVe`（合作主体风险监测台账，**7 张表**，**以 config.json 为准**） |
| T1 企业总表 | `tblZqMYe4FZBCGG1`（唯一数据源，只读） |
| T2 / T3 回写 | `tblbaSUefWWasPmB` / `tbllN2u9z1rrzUaC`（**T2a 已被外部删除**；T2 为事件流，哨兵只追加明细行） |
| 群 | 「风控哨兵」`oc_01a590af30eff5a50cffca8dc90126dc`（P0 即时+日报+周报） |
| bot | lark-cli profile `sentinel`（App `cli_aba6206564f95cbd`），只走 bot 身份 |
| DB | `D:\risk-sentinel\data\sentinel.db`（companies/signals/runs/scan_state 四表） |
| 调度 | schtasks 10 任务：Pccz0930/1330/1730、Rmfygg1030、Aiqicha1130/1500、DailyDigest18:00、Heartbeat0830、WeeklyFri1700、StartupCatchUp(onlogon) |
| 用户 open_id（哨兵应用下） | `ou_3585cee87a77252457b43126759eb204`（灯泡应用下的 ou_7ab5... 不通用！） |

## 频率与渠道口径

| 渠道 | 频率 | 端点 | 字段 |
|---|---|---|---|
| pccz 破产网 | 每日 3 次 09:30/13:30/17:30 | POST `/pcajxxw/pcgg/gglb`（lx=0；**现为按企业名 cbt 搜索**，原按天分窗方案因翻页硬上限 50 页触顶弃用） | 标题(案号+当事人+案件)、ajlx（破产审查案件=申请未受理最早信号）、ggxq id |
| rmfygg 法院公告网 | 每日 10:30 逐企业 | POST noticeinfo portlet 端点，`searchContent=企业名`，每页硬上限 15 | noticeContent/tosendPeople/noticeCode/court/publishDate/noticeType；**已含裁判文书类型**（judgment / L19） |
| aiqicha 爱企查 | 每日 11:30 主批 + 15:00 补齐 | requests+cookie 直调 `_rpc` 接口（stealth 路线无效）；变更明细 `/riskv2/riskBannerTotalajax?pid=` | 自身/关联风险总量（delta 比对）+ **selfIntelData 变更明细**（L18/L20/L22/L23/L27/L06/L01，不受 limitForward 配额墙限制）；更细司法明细仍受限 |

分级：P0=破产文书/清算公告（即时推）；P2=起诉状副本/开庭传票/送达公告/裁判文书（进周报）。
rmfygg 的 noticeType 服务端过滤参数无效，只能 searchContent 关键词+本地按 tosendPeople/noticeContent 匹配。

## 铁律（继承 brf-skill 教训，不可违反）

1. **空数据 ≠ 无风险**：查到 0 条是合法结果；被拦截/失败记「未查成」，绝不生成任何"无风险"结论；**不覆盖外部采集侧写入的汇总行**（DECISIONS #17 #20）
2. **绝不自动登录**任何站点（爱企查失效→告警请人扫码）
3. **绝不自动降级**换数据源（需人的显式授权）
4. **多行文本推送必须 node 直调** `run.js` argv（.cmd shim 拆坏换行，曾发生 ok:true 但只发出"-"的假阳性），且推送后**回读校验内容**
5. 每次命中信号必须存 evidence 快照（`data\evidence\`），推送带证据路径

## 日常操作

- **加/删监控企业**：只在台账 **T1 企业总表**里改（企业名称=全称；统一社会信用代码；主体类别；与我方关系；当前存续状态）。下次任务启动自动同步，本地无需操作
- **手动跑某渠道**：`python -X utf8 D:\risk-sentinel\src\run_task.py pccz|rmfygg|aiqicha [--limit N]`
- **手动回写台账**：`python -X utf8 D:\risk-sentinel\src\base_write.py`（幂等，只写当日新增信号的差量）
- **重注册计划任务**：`python -X utf8 D:\risk-sentinel\src\register_tasks.py`（幂等 /f 覆盖；--remove 全删）
- **看健康**：`python -X utf8 D:\risk-sentinel\src\heartbeat.py`（正常静默，异常才推群）；日志 `D:\risk-sentinel\logs\sentinel.log`
- **发周报（手动补发）**：`python -X utf8 D:\risk-sentinel\src\weekly_report.py`（幂等，不防重复——补发前看 weekly_last.md）

## 排障速查

| 症状 | 处置 |
|---|---|
| 群收不到推送但心跳静默 | 看 logs/sentinel.log 的 PUSH-FAIL；多半是 bot token 失效或 profile 问题，`lark-cli auth status --verify --profile sentinel` |
| rmfygg 大面积 err | 站点 WAF/限频；pace 连续 2 家失败自动停手，次日自动重试；勿调低 20s 间隔 |
| pccz status=failed | 首页拉不到=站点改版或被拦；先手动 `run_task.py pccz` 复现，再用 curl 对 `pcgg/gglb` 探端点是否变更 |
| sync failed | bot scope 未发版时自动落回 user 身份（user token 过期则需 `lark-cli auth login --profile sentinel --domain all` 重新授权） |
| 回写报 `800030201 not_found` | 台账列被外部改名/删除（T3 已发生过一次）；用 `base +field-list --base-token ... --table-id ...` 核对现网字段名，再改 `base_schema.FACTORS` / `base_write` 的列名 |
| 回写后 T2 计数被改小 | 不应发生（只单调上调）；检查是否有人手改了 `base_write._summary_row` 逻辑或跑了旧版本 |
| 计划任务没跑 | `schtasks /query /tn SentinelPccz0930 /v`；上次结果码非 0 看日志 |

## 待办（下一步开发顺序）

1. ~~zxgk C 方案~~ 已证伪（DECISIONS #19）：WAF 拦无头指纹+IP，Cookie 复用无效，无人值守下不可接入
2. creditchina：用户有空时配合读一次验证码跑 v5 探测（`probe_cc_flow.py`）
3. 观察期 3 天无人值守验收（心跳静默=健康）；周五首跑周报后校对格式
4. 企查查 MCP 核心企业周度兜底（可选，清单核心=2 家时成本忽略不计）
5. 与外部采集侧对齐 T6 查询与核验记录是否纳入哨兵留痕口径
