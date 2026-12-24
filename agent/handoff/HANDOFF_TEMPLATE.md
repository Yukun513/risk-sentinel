# 交接摘要模板（HANDOFF_TEMPLATE）

> 每次结束任务更新 `agent/handoff/HANDOFF.md` 时参照本模板。更新前确认上一期关键信息已完整留存到 `agent/logs/SESSION_LOG.md`。

```markdown
# 最新交接摘要（HANDOFF）

- **上一位 Agent**：<AgentName>
- **交接日期**：YYYY-MM-DD
- **对应 Session ID**：`YYYYMMDD-AgentName-序号`
- **工作分支**：<branch>
- **本轮 Commit**：`<sha>`（是否已推送：是/否）

---

## 一、本轮完成了什么
<编号列事实，每条附验证方式>

## 二、当前系统状态
<哪些在跑、哪些停、调度任务状态>

## 三、未完成与阻塞
<卡在谁手里、需要人做什么>

## 四、下一步建议（按优先级）

## 五、风险与注意事项
<新 Agent 容易踩的坑，引用 BUSINESS_LOGIC 铁律条目>
```
