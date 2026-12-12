# 使用示例

当前版本 v0.6.0。接口定义见 [API.md](API.md)，部署见 [DEPLOYMENT.md](DEPLOYMENT.md)，角色/SOP 约定见 [SOP_TEMPLATES.json](SOP_TEMPLATES.json)。以下地址与令牌均为占位符。

```bash
export HUB=https://coordinator.example.com   # 或本机 http://127.0.0.1:9529
export TOKEN=<owner-token>          # 建任务/读状态用主人令牌
export COORDINATOR_TOKEN=<worker-token>  # 协作者领取/回传用
```

## 1. 建任务（带验收标准与能力要求）

`role`、`expected_output`、`acceptance`、`budget` 是建任务的顶层结构化字段（模板见 SOP_TEMPLATES.json）；验收标准必须写进顶层 `acceptance` 才会启用结果护栏，只写进 `context` 时未声明验收通过的成功结果也能完成任务。`context` 只放背景与约束。

```bash
curl -sS -X POST "$HUB/api/tasks" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"title":"调研 API 行为","prompt":"查清公开 API 的实际行为并报告。","context":"背景：……约束：只查公开文档与实测。","role":"research","expected_output":"Markdown 报告，结论与证据分开","acceptance":"引用证据，事实与猜测分开列，未知项单列","budget":{"max_workers":1,"max_rounds":2},"priority":10,"required_capabilities":["research"],"idempotency_key":"api-research-001"}'
```

同 `idempotency_key` 重跑返回原任务 + `deduplicated:true`，编排脚本可安全重跑。依赖任务把上游 id 放进 `depends_on`，领取信封会自动带 `upstream_results`。

## 2. 注册协作者（能力卡）

```bash
curl -sS -X POST "$HUB/api/workers" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"worker":"coder-1","capabilities":["research","coding"],"tools":["web","git","python"],"model_tier":"high","max_concurrency":1}'
curl -sS "$HUB/api/workers" -H "Authorization: Bearer $TOKEN"
```

能力卡 `tools`/`model_tier`/`cost_level`/`max_concurrency` 放请求顶层（放进 `meta` 不会被读取）；`capabilities` 须覆盖任务的 `required_capabilities`（上例任务要求 `research`），否则领取返回 204。

## 3. 领取、心跳、回传（裸 API）

```bash
curl -sS -X POST "$HUB/api/claim" -H "Authorization: Bearer $COORDINATOR_TOKEN" \
  -d '{"worker":"coder-1","capabilities":["research","coding"]}'  # 204 = 暂无可领任务
curl -sS -X POST "$HUB/api/message" -H "Authorization: Bearer $COORDINATOR_TOKEN" \
  -d '{"type":"heartbeat","task_id":"<id>","worker":"coder-1","claim_id":"<领取信封的claim_id>"}'
curl -sS -X POST "$HUB/api/message" -H "Authorization: Bearer $COORDINATOR_TOKEN" \
  -d '{"type":"result","task_id":"<id>","worker":"coder-1","ok":true,"acceptance_passed":true,"result":"结论……","artifacts":[{"name":"report.md","url":"https://example.com/report.md"}],"idempotency_key":"<新键>","claim_id":"<领取信封的claim_id>"}'
```

任务顶层 `acceptance` 非空时，成功结果须带 `acceptance_passed:true`（确已通过验收才声明），缺失返回 422、任务状态不变。

## 4. 协作者常驻领取（worker_client.py）

```bash
python3 worker_client.py --hub "$HUB" --worker coder-1 \
  --caps research,coding --command '<agent 命令>'
```

命令从 stdin 读任务信封 JSON，stdout 作结果；stdout 输出 `{"result":"...","artifacts":[{"name":"report.md","url":"https://example.com/report.md"}]}` 可附产物引用。非零退出回传失败（中枢自动重试，上限 2 次）；执行中每 60 秒自动心跳。只对可信任务与命令使用，中枢本身从不执行命令。

## 5. 编排演示（DAG 一键下发）

```bash
MUSE_HUB_URL="$HUB" COORDINATOR_TOKEN="$TOKEN" python3 orchestrator_demo.py --wait
```

下发带依赖与能力路由的演示 DAG，幂等可重跑；`--wait` 轮询 `/api/state` 直到全部完成并打印 `/api/summary`。

## 6. 看状态、Trace 与导出

```bash
curl -sS "$HUB/health"                                            # 免鉴权存活
curl -sS "$HUB/api/summary" -H "Authorization: Bearer $TOKEN"    # 计数+任务+Markdown
curl -sS "$HUB/api/events?task_id=<id>" -H "Authorization: Bearer $TOKEN"  # 单任务回放
curl -sS "$HUB/api/export.md" -H "Authorization: Bearer $TOKEN" -o muse-summary-report.md
```

## 7. 本地演示与测试（不起中枢）

```bash
python3 app.py                            # 本地队列并行分发演示
python3 -m unittest discover -s tests     # Python 测试
cd cloudflare-worker && npm test          # Worker 测试
```
