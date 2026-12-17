# PATCH-REPORT — Muse Task Coordinator v0.7.75 累计修复最终版

## 1. 交付与基线

- 补丁：`fix-4P1-3P2.patch`
- 基线：用户上传的原始 `muse-task-coordinator-v0.7.75-round3-desensitized.zip`
- 格式：Git unified diff，包含新增测试文件；从原始 ZIP 解压出的干净目录实际 `git apply --check`、`git apply` 成功。
- 最终补丁：1,860 行，88,103 字节。
- SHA-256：`8c99003ced050941dcac47b8c83f4552a14f6ad043f6ba3eb714645c010e859a`
- 累计包含：P1-01、P1-02、P1-03、P1-04、P2-01、P2-02、P2-03；新增 round 3/4/5 回归测试。

## 2. 本轮 P2-02 — 已批准站点自动增量同步

### 修改文件

- `coordinator/web.py`
- `cloudflare-worker/src/worker.js`
- `scripts/poll-hub.py`
- `docs/allow-sites.txt`
- `docs/WORKER-CONNECT.md`
- `tests/test_round5_auth_sync_parity.py`
- `cloudflare-worker/test/auth-replay-watchdog.test.mjs`

### 改法

1. Python 与 Worker 的 `GET /api/client-config` 都返回 `approved_sites` 和 `approved_sites_version`。列表按小写域名去重、排序，并用 SHA-256 对紧凑 JSON 数组计算版本；两端使用同一规范。
2. poll-hub 每轮已有的 client-config 拉取结果会携带授权站点快照；本地默认每 300 秒才允许执行一次变更同步，`approved_sites_sync_seconds` 可配置但最小 60 秒。
3. 默认目标为 `docs/allow-sites.txt`；也可在本地 config 设置 `allow_sites_path`。只替换 `BEGIN/END MUSE HUB APPROVED SITES` 托管区块，区块外人工注释和人工条目保留。
4. 仅在服务端哈希变化且列表域名格式与哈希均校验成功时写入。使用同目录临时文件、flush/fsync、`os.replace` 和目录 fsync 原子替换。
5. HTTP/字段缺失、哈希不匹配、非法域名、托管标记损坏、文件写入失败均不更新同步游标，不清空原清单。
6. 后端批准站点为追加式语义；如果已有托管区块含站点，而服务端突然返回合法哈希的空列表，本地同步拒绝清空，避免异常快照误撤销授权。

### 测试

`tests/test_round5_auth_sync_parity.py` 的真实文件系统测试覆盖：人工行保留、托管区块更新、相同哈希不重写、哈希变化更新、非法/缺失响应不清空、损坏标记 fail-closed、空快照不清除已批准站点。

Worker 测试验证 `client-config` 的域名规范化及 SHA-256 与 Node `crypto` 计算结果一致。

## 3. 本轮 P2-03 — Python / Worker 授权审计语义统一

### 修改文件

- `coordinator/queue.py`
- `coordinator/web.py`
- `cloudflare-worker/src/worker.js`
- `tests/test_round5_auth_sync_parity.py`
- `cloudflare-worker/test/auth-replay-watchdog.test.mjs`

### 统一事件契约

| 事件 | Python / Worker 统一字段 |
|---|---|
| `auth_requested` | `task_id`、`worker`；detail=`{site, already_approved}`，已批准快速路径也必须记录 |
| `owner_approved` | `worker=owner`；detail=`{auth_approved_sites, approval_id}` |
| `task_resumed` | `worker=owner`；detail=`{site, approval_id, from_status, to_status}` |
| `auth_approved` | `worker=owner`；detail=`{sites, resumed, approval_id}` |

Python `TaskQueue.approve_task()` 在带 `approval_id` 的授权恢复路径写入统一的 owner/task-resumed 事件；marker replay 仍然幂等，不重复追加上下文或事件。Worker 已批准站点快速返回路径现在也会写入 `auth_requested`，补齐此前与 Python 的差异。Worker/Python 授权批准事件的 worker 归属和 detail schema 对齐。

### 测试

- Python 实际 `ExtrasStore` / `TaskQueue` 回归测试验证请求事件、批准上下文、恢复事件和重复批准幂等。
- Worker 实际 Durable Object storage mock 测试验证 already-approved 请求审计、task-resumed 事件、client-config 站点 hash。
- 跨端源码契约测试校验事件名和关键字段一致。

## 4. 累计 P1/P2 修复摘要

| 项目 | 状态 | 主要文件 | 改法摘要 |
|---|---|---|---|
| P1-01 Worker 授权时间 | 完成 | `cloudflare-worker/src/worker.js`、`tests/test_round3_patch.py` | 集中授权恢复设置 `approved_at` 并写入批准上下文；Python 原有行为保留。 |
| P1-02 授权批准崩溃可重放 | 完成 | `coordinator/extras.py`、`coordinator/queue.py`、`coordinator/web.py`、Worker | Python `approving` journal + approval_id；Worker `auth-approval-journal`；任务恢复 marker 幂等，任务/事件先持久化，再完成 journal。 |
| P1-03 长任务误停 | 完成 | `coordinator/queue.py`、Worker | Python / Worker 使用 120 秒成员在线窗口；成员在线时不因 task progress 暂停而误停，离线才进入恢复；保留显式强制 reaper 开关。 |
| P1-04 spool 丢失/重复投递 | 完成 | `scripts/poll-hub.py`、`docs/SPOOL-CONCURRENCY.md`、`tests/test_round4_spool_reliability.py` | 持久化 in-flight、稳定 message_id、ACK ledger、重启重投、handler 成功后 ACK；语义为 at-least-once。 |
| P2-01 慢任务拖住 drain | 完成 | `scripts/poll-hub.py`、`docs/SPOOL-CONCURRENCY.md` | 持久化执行池最多 10 槽，drain 等待默认 1 秒；单 handler 阻塞不占住调用者，其他空闲槽继续处理新任务。 |
| P2-02 批准站点本地同步 | 完成 | `coordinator/web.py`、Worker、`scripts/poll-hub.py`、docs | 低频、hash 变化同步，原子替换托管区块，保留人工清单，失败不清空。 |
| P2-03 授权审计语义 | 完成 | Python queue/web、Worker、测试 | `auth_requested`、`owner_approved`、`task_resumed`、`auth_approved` 字段和已批准快速路径对齐，重复批准幂等。 |

## 5. 最终实际验证记录

### 5.1 干净原始 ZIP 应用验证

在重新解压的原始 ZIP 目录执行：

```bash
git apply --check /mnt/data/fix-4P1-3P2.patch
git apply /mnt/data/fix-4P1-3P2.patch
```

结果：**PASS**。随后执行 `git apply --reverse --check`，结果：**PASS**，证明补丁已完整应用且可反向识别。

### 5.2 干净应用目录 Python 定向回归

```bash
python3 -m py_compile scripts/poll-hub.py coordinator/web.py coordinator/queue.py tests/test_round5_auth_sync_parity.py
python3 -m unittest tests.test_round5_auth_sync_parity tests.test_round3_p1_02_03 tests.test_round3_patch tests.test_round4_spool_reliability tests.test_gemini_v075 tests.test_heartbeat_separation -v
```

结果：**40 tests，全部通过，2.922 秒**。

### 5.3 干净应用目录 Worker 全量测试

```bash
node --check cloudflare-worker/src/worker.js
cd cloudflare-worker && node --test test/*.test.mjs
```

结果：**229 tests，229 pass，0 fail，0 skipped，约 25.37 秒**。

### 5.4 额外 Python 分片运行

以下分片在本轮最终修改工作树上实际运行，结果：

| 命令所含模块 | 结果 |
|---|---:|
| `test_audit_v0762 test_board_regressions test_chat_poll test_enroll` | 37 通过 |
| `test_extras test_file_quota test_gemini_v075 test_heartbeat_separation test_inbox_pagination test_members_board` | 47 通过 |
| `test_quota test_round3_p1_02_03 test_round3_patch test_round4_spool_reliability test_round5_auth_sync_parity` | 42 通过 |
| `test_nginx_auto test_oneclick_install` | 18 通过 |
| `test_sealed_secrets test_security_hardening test_web_send test_worker_client_config` | 曾单独运行成功 25 通过；之后合并重跑时发生超时，`test_security_hardening` 单独重跑 14 通过 |

以上分片存在模块重叠，不将数量相加作为全套测试总数。

### 5.5 未能完成的 Python 模块

尝试分片执行时，下列测试组在 300 秒工具执行上限内未结束；日志显示当时停留在以下测试，**没有将其记为通过，也没有观察到断言失败**：

- `tests.test_coordinator`：停留在 `test_notification_marker_survives_create_replay_migration`。
- `tests.test_patterns`：停留在 `test_exits_without_reading_stdin`。
- `tests.test_quick_add`：停留在 `test_count_and_zero_and_cap`。
- `tests.test_switch`：停留在 `test_claim_without_claim_code_proceeds`。

这意味着 Python 全量测试套件仍未取得完整结果。需要在具备可控子进程/网络测试环境的 CI 中继续定位这些耗时测试。

## 6. 已知限制 / 未验证项

1. Python 全量测试套件没有完整跑完；上面列出的 4 个模块尚无完整模块级结果。
2. Worker 测试使用 Durable Object storage mock；尚未部署真实 Cloudflare Durable Object 环境做多实例并发/故障注入。
3. 授权恢复是跨存储的可重放 saga，不是 Python SQLite 与 Worker Durable Object 的跨系统 ACID 事务；依靠 approval_id 和 task marker 达到幂等恢复。
4. spool 保证 at-least-once，不保证任意外部 API 副作用 exactly-once。handler 必须把稳定 `message_id` 作为外部副作用幂等键；ACK ledger 暂无安全压缩策略。
5. 执行池线程无法被 Python 安全强杀；1 秒只限制 drain 调用等待，不是 handler 执行超时。handler 需自带网络/子进程超时；10 个 handler 全部永久阻塞时仍会耗尽执行槽。
6. P2-02 使用托管区块维护 `docs/allow-sites.txt`。若 poll-hub 不在仓库 `scripts/` 目录运行，应在本地 config 明确设置 `allow_sites_path`。
7. 尚未进行真实 agent 消费端的全链路授权卡弹出、站点批准、poll-hub 同步、再次执行联调。

## 7. 应用方法

在原始 v0.7.75 仓库根目录：

```bash
git apply --check fix-4P1-3P2.patch
git apply fix-4P1-3P2.patch
python3 -m py_compile scripts/poll-hub.py coordinator/web.py coordinator/queue.py
python3 -m unittest tests.test_round5_auth_sync_parity tests.test_round3_p1_02_03 tests.test_round3_patch tests.test_round4_spool_reliability tests.test_gemini_v075 tests.test_heartbeat_separation -v
node --check cloudflare-worker/src/worker.js
cd cloudflare-worker && node --test test/*.test.mjs
```

回滚累计补丁：

```bash
git apply -R fix-4P1-3P2.patch
```

## 8. 最终生产复评

**代码修复范围：** 本轮将此前未完成的 P2-02 和 P2-03 剩余部分补齐；累计 4 个 P1 + 3 个 P2 均已实现，并有对应定向回归测试。干净原始 ZIP 应用、Python 定向 40 项和 Worker 全量 229 项均通过。

**生产结论：仍不签署无人值守生产 GO。** 原因不是还有上述 7 项未实现，而是 Python 全量套件中 4 个模块未能在当前执行环境内完成，且尚未完成真实 agent/Cloudflare 部署联调、真实进程强杀和外部副作用幂等验证。建议可进入 staging / 受控灰度；在上述未验证项通过前，不建议直接替换无人值守生产中枢。
