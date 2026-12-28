# 合作主体风险监测 Agent（MVP）

按《合作主体工商与司法风险监测 Agent PRD v1.2》与《搭建方案 v1.1》实现的最小可用骨架。

当前完成 **D0–D2**：只读接入两个现有爬虫库 → 主体匹配 → 事件生成 → 幂等落 SQLite → **登记到飞书 Base** → 发送运行摘要。
尚未接 pccz/rmfygg/aiqicha 在线采集与会话管理器（执行网等五站）。

飞书台账（新建）：https://your-tenant.feishu.cn/base/<BASE_TOKEN>
- T1 监控主体：31 家种子（来自哨兵清单）
- T3 每日变动事件：已登记 11 条测试事件
- T6 采集日志：每次运行按渠道写一行
- T7 推送汇总：每次汇报写一行

---

## 1. 现在能做什么

- 读 **破产爬虫库** `bankruptcy.db`（726 条带标题公告）；
- 读 **拍卖爬虫库** `ali_assets.db`（6872 条拍卖标的）；
- 按 T1 主体清单（名称/别名）匹配公告与标的；
- 生成事件：类别、子类、级别（P0–P3 初版）、发生日期、金额、法院、来源链接、证据文件；
- 幂等键去重：同一公告/标的重复跑不会产生第二行；
- **登记**：未同步事件写入飞书 T3，写入后按幂等键回读校验；
- **汇报**：发送运行摘要到飞书（默认发给朱紫怡），并写 T7。

## 2. 运行

```powershell
cd e:\work_file\risk-monitor
python -m pytest tests -q
python -m src.main_agent.cli run --mode dry-run --show 10
python -m src.main_agent.cli stats

# 跑真实清单并登记+汇报
python -m src.main_agent.cli run --feishu --report

# 用测试主体（能命中真实数据）
python -m src.main_agent.cli --config tests/fixtures/runtime_test.json run --feishu --report
```

> 31 家朗基系主体在当前两个库里没有命中，所以真实清单跑出来是 `new=0`——这是正确结果，不是故障；测试样例用于证明匹配与事件链路可用。

## 3. 目录

```
config/runtime.json         运行时配置（路径、来源库、级别关键词）
data/entities.json          T1 种子（31 家，来自哨兵清单）
data/source/bankruptcy.db   破产爬虫库副本（只读）
data/risk_monitor.db        本地事件库（gitignore）
src/main_agent/             主 Agent：编排、run 记录、统计
src/subagents/collector/    破产/拍卖只读适配器
src/subagents/normalizer/   主体匹配、事件分类、幂等键
src/subagents/rules/        分级规则（MVP 兜底）
src/subagents/notifier/     飞书登记（T3/T6/T7）与汇报
src/common/                 配置、SQLite、时间、lark-cli 网关
tests/                      单测 + 测试主体 + 测试配置
```

## 4. 设计约束（已落实）

- **只读消费**：两个爬虫库均以 `mode=ro` 打开，不写源库；
- **不碰生产**：不调用破产/拍卖爬虫的采集与写表；
- **幂等**：`norm_key = 主体|来源|源ID`，SQLite 主键约束；
- **证据**：每个事件写 `data/evidence/<hash>.json`（标题、链接、日期、原始 detail）；
- **三态**：金额未知为 `NULL`，不填 0；
- **失败可见**：源库不存在/打不开 → `status=failed` 并记 error，不静默跳过。

## 5. 测试结果（2026-12-28）

- `pytest`：8 passed；
- 真实数据样例：破产 726 条 → 命中 6；拍卖 6872 条 → 命中 5；新增 11 条；
- 重复运行：`new=0, dup=11`（幂等生效）；
- 飞书登记：T3 11 条、T6 2 条、T7 2 条；按幂等键回读校验通过；
- 汇报消息：已发送到朱紫怡飞书（message_id 可查）。

## 6. 下一步（待你确认后继续）

1. ~~飞书接入：新建 Base T1/T3/T6/T7，写入 + 逐条回读~~（已完成）
2. pccz / rmfygg / aiqicha 在线采集（移植哨兵已验证的方法）；
3. 会话管理器：人工登录/Cookie 复用/挑战队列（执行网、信用中国、文书网、gsxt、中登网）；
4. 卡片：P0 即时 + 18:00 日报 + 周五周报；
5. LLM 研判：仅抽取/摘要，失败标「未研判」；
6. 规则：P0–P3 正式口径、组合信号、静默期、T8/T9 快照与回测。
