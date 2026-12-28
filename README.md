# risk-sentinel 风控哨兵

企业风险 24 小时事件流监控系统：对自有托管 / 合作方 / 拟投企业监控涉诉、被执行、破产风险，
P0 风险即时推送 + 每日三色卡片 + 每周五周报。纯 Python 无人值守（Windows schtasks），零 AI 运行成本。

## 🤖 AI Agent 接手入口

**[`agent/README.md`](agent/README.md) —— 记忆交接中枢，从这里开始。**

九份文档覆盖：业务逻辑（防重播四层/分级口径）、架构、数据字典、决策记录、已知问题、当前状态。
接手提示词：

```
读取 agent/ 下全部文档，理解风控哨兵项目。
业务口径改动前必读 BUSINESS_LOGIC.md 的「防重播四层」「分级口径」「台账三表回写口径」——拍板过的设计，勿自行变更。
铁律：空数据≠无风险；T2 计数只单调上调、不回写 0；绝不自动登录；绝不自动降级；多行推送 node 直调；推送必须回读校验。
```

## 目录

```
agent/    记忆交接中枢（AI Agent 共享记忆，见上）
skill/    运维手册副本（本体装在 ~/.claude/skills/risk-sentinel/）
src/      全部代码（collectors/ 采集器、signal_engine 信号引擎、base_write 三表回写、daily_digest 日报…）
config.example.json  运行配置模板（真实 config.json 已 gitignore，不入库）
```

## 当前状态

见 [`agent/CURRENT_STATUS.md`](agent/CURRENT_STATUS.md)。摘要（2026-12-28）：
破产网 + 法院公告网 + 爱企查三渠道已上线运行（31 家朗基系测试清单）；数据源为飞书多维表格「合作主体风险监测台账」——
T1 企业总表为清单唯一入口，信号回写 T2 异常总表 / T2a 异常明细 / T3 每日新增异常三表事件流；
信用中国（Playwright）搁置、执行网走分级接入待人工登录（DECISIONS #12）、公示系统已砍（DECISIONS #2）。

## 相关项目

- `endangered-signal`（濒危企业信号监测）：存量/变量侧，企查查数据体系，与本项目增量/事件流侧互补
