# 已知问题与待办（KNOWN_ISSUES）

## 悬而未决

| # | 问题 | 影响 | 缓解/待办 |
|---|---|---|---|
| K1 | bot 缺 base/docx v2 粒度 scope（base:record:* 等 11 项，用户未发版） | Base 读写走 user 身份兜底；user token 依赖每日任务滚动续期，长期不跑会过期 | 发版后自动走 bot；heartbeat 兜底告警 |
| K2 | Playwright Chromium 下载中（150MB 官方 CDN 慢） | creditchina 采集阻塞 | 后台任务进行中 |
| K3 | creditchina 加速乐过墙未实测 | Playwright+禁代理方案未验证 | --discover 模式有头肉眼跟一轮 |
| K4 | aiqicha 需人工扫码 | 未接入 | cookie 长效；失效靠心跳告警提醒重扫 |
| K5 | MCP chrome-devtools 浏览器访问政务站卡挑战页 | 探测工作流受阻 | 疑似本机代理出境；Playwright 用 --no-proxy-server 绕开；MCP 调试政务站不可依赖 |
| K6 | 每日详情文档折叠需手动（markdown 导入无法预设折叠） | 观感问题 | 用户可在飞书 UI 折叠标题并记忆状态；如需默认折叠改用 XML 块 API（优先级低） |
| K7 | 群无「云空间」功能（产品边界） | 备份文件夹无法物理放进群目录 | 已用置顶+聊天内文档卡片+文档尾部链接兜底 |
| K8 | pccz 偶发 404/连接失败（瞬时） | 单轮 partial | 每页重试 3 次退避；partial 计入健康 |
| K9 | 涉诉信号无金额字段（rmfygg 公告正文才有，未解析） | P2 卡片缺金额 | P2 进周报不影响即时判断；如需可从 noticeContent 正则补提 |

## 设计上接受的取舍（非问题）

- 执行网/公示系统直连已砍：被执行/限高/终本金额由爱企查商业转述补齐，卡片标注来源（DECISIONS #2）
- 裁判文书网不直抓：早期涉诉由 rmfygg 送达/开庭公告承接，上网滞后 1-4 周是上游特性
- P2 涉诉不回写 Base 列：量大会打花状态面板，归周报（DATA_DICTIONARY 二）
- rmfygg noticeType 服务端过滤无效：只能逐企业 searchContent，31 家/日成本可控

## 观察项

- 无人值守观察期 3 天（2026-12-24 18:00 起算）：schtasks 是否按时触发、心跳是否静默、日报是否准点
- user 身份 token 滚动续期是否稳定（每日 docx 覆写任务即是续期动作）
- 朗基系 P2 涉诉量是否长期偏高（首日 48 条），若刷屏考虑加"同一案件只报首条+新节点"的合并策略
