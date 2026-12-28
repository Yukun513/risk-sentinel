# `agent/` —— 多 AI Agent 共享项目记忆与永久交接中枢

> 本文件夹是 `risk-sentinel` 仓库面向所有 AI Agent（Claude Code、WorkBuddy、DeepSeek Harness 等）的**唯一统一入口与共享记忆中枢**。
> 任何新 Agent 只需读取本文件夹，即可在不依赖旧对话历史和本地缓存的前提下，完整理解项目目标、业务逻辑、架构、当前状态与历史决策，并持续无缝开发。

---

## 一、项目背景速览

- **项目名称**：`risk-sentinel`（风控哨兵——企业风险 24 小时监控系统）
- **业务方向**：对自有托管 / 合作方 / 拟投企业做涉诉、被执行、破产等风险的**事件流监控**，P0 风险即时预警 + 每日三色卡片 + 每周五周报
- **与濒危系统（endangered-signal）的分工边界（最重要的一条业务约定）**：
  - 濒危系统 = **存量/变量**：定期全量查核，对比状态快照，报"哪里变了"（企查分、四标签、财产线索）
  - 风控哨兵 = **增量/事件流**：官方渠道冒出一条新公告就报一条，回答"刚刚发生了什么"
  - 两系统完全隔离：不共用企查查账号、不共用飞书 bot（本项目用独立「风控哨兵」自建应用）、不共用 Base
- **部署形态**：纯 Python 无人值守（Windows schtasks 调度），Claude Code 只做开发/排障/维护，日常运行零 AI 成本

## 二、目录结构与文件职责

| 路径 | 角色 | 更新规则 |
|---|---|---|
| `agent/README.md` | 唯一总入口、接手规范、安全红线、标准接手提示词 | 架构或协作规范变化时更新 |
| `agent/PROJECT_MEMORY.md` | 长期背景、目标用户、硬约束、演进史 | 低频更新（战略/约束变动时） |
| `agent/BUSINESS_LOGIC.md` | 信号源分层、增量/存量边界、分级口径、防重播四层、卡片与文档形态、字段模板 | 业务规则变化时同步更新 |
| `agent/ARCHITECTURE.md` | 代码目录、模块职责、数据流、调度表、运行与测试方式 | 代码架构变动时同步更新 |
| `agent/DATA_DICTIONARY.md` | SQLite 四表字段、台账 8 表结构与因子映射、信号类型枚举、severity 定义 | Schema 或口径变化时更新 |
| `agent/DECISIONS.md` | 关键决策记录（含被否掉的方案与理由） | 每次重大取舍后追加 |
| `agent/KNOWN_ISSUES.md` | 未解决问题、待办、被砍渠道的原因 | 持续更新 |
| `agent/CURRENT_STATUS.md` | 各模块实现状态与验证界限 | 每次交付后更新 |
| `skill/SKILL.md` | 运维手册副本（本体装在 `~/.claude/skills/risk-sentinel/`） | 与本体同步 |

## 三、公开/私有安全红线

- 本仓库**当前为私有**。`config.json`（含 Base token、open_id、群 ID）已被 `.gitignore` 排除，模板见 `config.example.json`。
- 若未来转 Public：沿用濒危项目红线——严禁在任何跟踪文件写入真实 API Key、飞书 Base Token、表 ID、`open_id`、群 ID、租户域名、企业台账内容；真实配置走 gitignore 的 `config.json`。
- 监控清单内容（31 家朗基系测试企业）**已不在本仓库落盘**：唯一源是飞书多维表格 T1 企业总表（`base_table_id`，token 见 gitignore 的 `config.json`）；本地 `data\sentinel.db` 中的 `companies` 为运行时快照。转 Public 前必须评估名单敏感性（数据库文件与 `data\` 下备份均不得入库）。

## 四、标准接手提示词

任何新 Agent 接手时，从这句开始：

```
读取 D:\risk-sentinel\agent\ 下全部文档，理解风控哨兵项目：
1. 先读 README.md（分工边界与安全红线）和 CURRENT_STATUS.md（现在做到哪了）
2. 业务口径改动前必读 BUSINESS_LOGIC.md 的「防重播四层」与「分级口径」——这些是拍板过的设计，不要自行变更
3. 铁律：空数据≠无风险；T2 计数只单调上调、绝不回写 0 或覆盖外部全量快照；绝不自动登录；绝不自动降级换数据源；多行推送走 node 直调；推送必须回读校验
4. 改动后更新 CURRENT_STATUS.md，重大取舍追加 DECISIONS.md
```

## 五、历史保护规则

- `agent/` 文档只允许追加与修订，不允许删除他人的决策记录（DECISIONS.md 尤其）。
- 推翻旧决策时：在 DECISIONS.md 追加新条目并注明"推翻 #N"，不修改原条目。
