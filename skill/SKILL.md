# 风控哨兵（risk-sentinel）操作手册

> 24h 监控企业风险信号（涉诉/被执行/破产），P0 即时推送 + 每日 P1 汇总 + 周五周报。
> 纯 Python 无人值守，不依赖 Claude 会话；本 skill 供任何 agent 接手维护。
> 代码资产：`D:\risk-sentinel\`（本手册只写运维口径，勿在此重复实现）。

## 系统状态（2026-12-24 建成）

- **渠道已上线**：破产网（pccz，轮询）+ 法院公告网（rmfygg，日批逐企业搜）
- **渠道未上线**（Phase 3 待开发）：执行网 zxgk / 信用中国 creditchina / 公示系统 gsxt / 爱企查 aiqicha（确认层）
- 监控清单：飞书 Base「哨兵清单」，31 家朗基系测试批次（来源：信号池 Base 集团归属=朗基地产集团）

## 关键约定

| 项 | 值 |
|---|---|
| Base | `QGlQbZzw6aIseTsS21CcFNxMn7d` 表 `tblDgdSFEoY8U3Q0`（哨兵清单，8 个信号列+6 个维护列） |
| 群 | 「风控哨兵」`oc_01a590af30eff5a50cffca8dc90126dc`（P0 即时+周报） |
| bot | lark-cli profile `sentinel`（App `cli_aba6206564f95cbd`），只走 bot 身份 |
| DB | `D:\risk-sentinel\data\sentinel.db`（companies/signals/runs/scan_state 四表） |
| 调度 | schtasks：SentinelPccz0930/1330/1730、SentinelRmfygg1030、SentinelStartupCatchUp(onlogon) |
| 用户 open_id（哨兵应用下） | `ou_3585cee87a77252457b43126759eb204`（灯泡应用下的 ou_7ab5... 不通用！） |

## 频率与渠道口径

| 渠道 | 频率 | 端点 | 字段 |
|---|---|---|---|
| pccz 破产网 | 每日 3 次 09:30/13:30/17:30 | POST `/pcajxxw/pcgg/gglb`（lx=0, start/end=当日, pageNum；**翻页硬上限 50 页，必须按天分窗**） | 标题(案号+当事人+案件)、ajlx（破产审查案件=申请未受理最早信号）、ggxq id |
| rmfygg 法院公告网 | 每日 10:30 逐企业 | POST noticeinfo portlet 端点，`searchContent=企业名`，每页硬上限 15 | noticeContent/tosendPeople/noticeCode/court/publishDate/noticeType |

分级：P0=破产文书/清算公告（即时推）；P2=起诉状副本/开庭传票/送达公告（进周报）。
rmfygg 的 noticeType 服务端过滤参数无效，只能 searchContent 关键词+本地按 tosendPeople/noticeContent 匹配。

## 铁律（继承 brf-skill 教训，不可违反）

1. **空数据 ≠ 无风险**：查到 0 条是合法结果；被拦截/失败记「未查成」，绝不生成任何"无风险"结论
2. **绝不自动登录**任何站点（爱企查失效→告警请人扫码）
3. **绝不自动降级**换数据源（需人的显式授权）
4. 多行文本推送必须 `--text -` + stdin（argv 直传换行会拆坏参数，P0 曾因此推送失败）
5. 每次命中信号必须存 evidence 快照（`data\evidence\`），推送带证据路径

## 日常操作

- **加/删监控企业**：只在 Base「哨兵清单」里改（企业名称=全称；标签 自有托管/合作方/拟投；核心 勾选；状态 active/paused/removed）。下次任务启动自动同步，本地无需操作
- **手动跑某渠道**：`python -X utf8 D:\risk-sentinel\src\run_task.py pccz|rmfygg [--limit N]`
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
| 计划任务没跑 | `schtasks /query /tn SentinelPccz0930 /v`；上次结果码非 0 看日志 |

## 待办（下一步开发顺序）

1. Phase 3 查询层：zxgk.py + creditchina.py（Playwright headless，日批 ≤40 家滚动，验证码超时即失败记未查成）→ 回写 Base 被执行/失信/限高/终本/行政处罚/欠税列
2. Phase 4：信号引擎 Base 八列回写（collector 每轮结束后 update 企业行信号列：有风险/无风险/未查成）+ EveningPush（18:00 汇总当日 P1）
3. Phase 5 收尾：heartbeat/weekly 注册进 schtasks（08:30 / 周五17:00）+ gsxt 月度 + aiqicha 确认层
4. 企查查 MCP 核心企业周度兜底（可选，清单核心=2 家时成本忽略不计）
