# Cloudflare Worker 协作中枢

Durable Object 单写队列：多 Muse/子代理/脚本从任何网络领取任务、回传结果，看板与 VPS 版同一 API。

## 部署
```bash
cd cloudflare-worker
npx wrangler secret put COORDINATOR_TOKEN   # 输入随机长令牌，勿提交
npx wrangler deploy
```
可选 `[vars]`：`MAX_RETRIES`（默认 2）、`HEARTBEAT_TIMEOUT_SEC`（默认 300）、
`STALL_TIMEOUT_SEC`（默认 900）、`NOTIFY_WEBHOOK_URL`（任务 done/failed 时推送）。

## 使用
```bash
export HUB=https://muse-task-coordinator.<your-subdomain>.workers.dev
export TOKEN=<your-token>
curl -H "Authorization: Bearer $TOKEN" -X POST $HUB/api/tasks -d '{"title":"调研","prompt":"查资料","context":"背景"}'
curl -H "Authorization: Bearer $TOKEN" -X POST $HUB/api/claim -d '{"worker":"muse-2"}'
curl -H "Authorization: Bearer $TOKEN" -X POST $HUB/api/message -d '{"type":"result","task_id":"<id>","worker":"muse-2","ok":true,"result":"..."}'
# 看板：浏览器打开 $HUB/（需带令牌的反代或本地开发时无令牌）
python3 ../worker_client.py --hub $HUB --token $TOKEN --worker muse-2 --command 'cat'
```

## API
状态：`pending` / `running` / `done` / `failed` / `input_required`（等主人输入）/
`canceled`。优先级高者先领、同级 FIFO；依赖全 `done` 才可领；同幂等键只应用一次。

- `POST /api/tasks`：除 `title/prompt/context/depends_on/priority/idempotency_key/
  required_capabilities/artifacts` 外，可带任务契约 `role`（默认 `general`）、
  `expected_output`、`acceptance`、`budget`，及双账本 `task_ledger`
  （`known_facts/unknowns/assumptions/plan`）、`progress_ledger`
  （`completion/stalled/next_action`）；响应信封与任务列表均回带这些字段，
  另有 `stall_count/input_request/updated_at`。
- `POST /api/workers`：注册能力卡 `{worker, capabilities, tools, model_tier,
  cost_level, max_concurrency}`（并发默认 1、上限 32；只更新本次提供的字段，
  裸 claim 不会重置已注册的卡）。`GET /api/workers` 与 `/api/state` 的 worker
  带 `active_count`（当前 running 租约数）；并发满时 `POST /api/claim` 返回 204。
- `POST /api/message`：
  - `heartbeat`：可带 `progress`，浅合并进 `progress_ledger` 并刷新租约；
  - `input_required`：带 `input_request` 转入等待输入、释放并发槽；
  - `result`：护栏校验——任务 `acceptance` 非空时成功结果必须
    `acceptance_passed=true`；载荷（result+error+artifacts）超过 50KB 拒绝，
    大产物走 `artifacts` 引用；疑似凭据/私钥模式拒绝。拒绝返回 422 并记
    `result_rejected` 事件，任务状态不变、幂等键不消耗，修正后可重交。
- `POST /api/tasks/{id}/approve`：批准 `input_required` 任务，请求体作为
  Owner response 追加进 `context`，任务回 `pending` 待重新领取（非等待状态 409）。
- `POST /api/tasks/{id}/cancel`：取消非终态任务（终态 409），依赖它的
  `pending` 任务级联 `failed`（`dependency_failed` 事件）；结果最终 `failed`
  时同样级联。
- `POST /api/tasks/{id}/ledger`：浅合并 `task_ledger` / `progress_ledger`。
- `GET /api/templates`：角色清单与 SOP 模板（调研→实现→审查→汇总等）。
- `POST /api/maintenance/stalls`：扫描 `running` 且 `updated_at` 超过
  `STALL_TIMEOUT_SEC` 未更新的任务，标记 `progress_ledger.stalled`、
  `stall_count+1`、记 `stall_detected` 事件，返回 `{ok, detected:[id...]}`；
  心跳恢复后清除 stalled 标记。
- 既有：`GET /health`（免鉴权）、`GET /` 看板、`GET /api/tasks|summary|state|
  events|export.md`，事件 trace append-only。

## 测试
```bash
npm test   # node --test，无需 wrangler
```
