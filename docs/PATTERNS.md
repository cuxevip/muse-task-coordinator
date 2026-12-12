# 编排模式：向同类多 Agent 项目学什么

原则不变：只借机制，不搬运行时。中枢仍是轻量队列（Worker/VPS + 任意
协作者），不绑定任何厂商 Agent SDK。`coordinator/patterns.py` 是纯函数
模式层：构建器产出与建任务 API 同字段的任务 spec，`enqueue()` 把符号
依赖解析成真实任务 id；不改协议、存储与鉴权。

## 对照表

| 来源项目 | 优点 | 融入方式 | 状态 |
|---|---|---|---|
| Google ADK | 确定性 Workflow Agent：Sequential / Parallel / Loop，不靠 LLM 猜下一步；`output_key` 命名状态槽交接；Loop 以 escalate 或 `max_iterations` 退出 | `sequential()` / `fan_out_fan_in()`（fan-in 屏障等全部分支）/ `maker_checker()`（DAG 上展开、轮次封顶、审查走 acceptance 护栏 escalate）；step 可声明 `output_key` | 已实现 |
| Microsoft Agent Framework | 图编排 + checkpoint + human-in-the-loop 请求/响应契约；fan-out/fan-in barrier；中间变换节点做校验 | 屏障汇合任务强制调和分歧；人工确认继续走已有 `input_required`/approve，不另造通道 | 已实现（屏障）/ 已有（HITL） |
| Aider architect/editor | 强推理模型只出方案（ask 只读），便宜编辑模型落地；两档模型各扬所长 | `architect_editor()`：architect 能力 + 只读约束，editor 能力 + 只按方案落地，方案有误回 `input_required` | 已实现 |
| Restate / Temporal | Saga 补偿逆序回滚、补偿须幂等；transient/terminal 错误区分；durable timer/awakeable 等外部事件不占进程 | `saga()` + `compensation_plan()`（逆序、串行链）；`classify_error()`；等外部事件继续用 `input_required`，不引入新状态 | 已实现 |
| Hatchet | per-key 并发上限 + 跨 key 公平（round-robin）、`Retry-After`、条件父任务（skip_if/cancel_if）、cron | `pick_fair()`（per-key 上限 + 轮转领取序）；`retry_delay()`（Retry-After 优先、指数退避+确定性抖动）；条件跳过暂以取消尾部任务实现 | 已实现（公平/退避） |
| smolagents ManagedAgent | 协作者以 name+description 暴露给 manager，像工具一样被调用；`provide_run_summary` 压缩回传 | `managed_agent_card()`：注册 payload + manager 提示词一行，强制压缩运行摘要 | 已实现 |
| OpenHands microagents | 仓库级指令常开、知识片段按关键词触发注入，上下文最小化 | `select_snippets()`：repo 型常开，knowledge 型命中 triggers 才注入 | 已实现 |
| IBM ACP（已并入 A2A） | 注册表发现、manifest、会话 | 不新做 ACP：其用例已由 A2A 承接，本项目能力卡 + 注册表已覆盖；日后互通走 A2A 兼容层评估 | 不借鉴（已归档） |

此前已借鉴的 CrewAI/MetaGPT/LangGraph/AutoGen/Anthropic/OpenAI Agents
SDK/A2A/MCP/CAMEL/Temporal 见 [DESIGN.md](../DESIGN.md) 借鉴表，不重复。

## 用法

```python
from coordinator import TaskQueue
from coordinator.patterns import fan_out_fan_in, enqueue

q = TaskQueue()
specs = fan_out_fan_in(
    [{"title": "调研 A", "prompt": "...", "required_capabilities": ["research"],
      "output_key": "facts_a"},
     {"title": "调研 B", "prompt": "...", "required_capabilities": ["research"],
      "output_key": "facts_b"}],
    {"title": "聚合", "prompt": "调和 facts_a/facts_b", "role": "synthesis"})
ids = enqueue(q, specs, run_id="2026-12-13-research")  # 重跑幂等，不重复建
```

远程中枢（Worker/VPS）同样适用：spec 即建任务请求体，符号依赖按
`enqueue` 的顺序换成已建任务 id 后逐个 POST。

## 已知取舍

- `maker_checker` 是 DAG 展开而非真循环：早期审查通过时，后续轮次靠
  取消尾部任务回收（context 已写明），轮次封顶 10 防成本失控。
- `pick_fair`/`retry_delay` 是纯函数，尚未接进 dispatcher/claim 路径；
  接入时须 Python 与 Worker 双端同语义并补一致性测试。
- 不做自由群聊主干、不共享全部记忆、不引入重型图运行时（同 DESIGN）。

## 参考来源

- Google ADK 编排：https://codelabs.developers.google.com/devsite/codelabs/build-agents-with-adk-orchestrating-agent-workflows
- Microsoft Agent Framework 编排：https://devblogs.microsoft.com/agent-framework/unlocking-enterprise-ai-complexity-multi-agent-orchestration-with-the-microsoft-agent-framework/
- Restate Saga：https://docs.restate.dev/guides/sagas
- smolagents 多 Agent：https://huggingface.co/docs/smolagents/guided_tour
