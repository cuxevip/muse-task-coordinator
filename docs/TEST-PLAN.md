# 中枢连续测试计划（Test Plan）

主人令（2026-12-15）：自己做测试计划，不能停，连续测试→修复→再测试，和做 M_Bot 一样，直到全绿。

## 循环（每轮）
1. 基线：`python3 -m unittest discover -s tests` + `cd cloudflare-worker && node --test test/*.test.mjs`。
2. 线上探针（只建可取消的测试单，不领真实任务；直领只按 id）：
   - 版本：summary 版本与仓库 `VERSION` 一致（/health 不回版本，防泄露）。
   - 误领：定向 muse-5 的任务 muse-2 直领不得拿到 claim_id（status 保持 pending）；未知 `*_worker` 字段 400。
   - 授权：建任务回显 `assigned_worker`/`authorized:true`；空 prompt 400 不存任务。
   - input_required：同因 30 分钟通知去重；supplement 只允许发起者（服务端盖章 `input_required_by`，客户端伪造无效）/指派者/owner，他人 403（双端）。
   - 群聊/文件：建线程、成员带文件发消息、非成员发/下载 403、下载 sha256 一致。
   - 并发：register 回显受身份天花板钳制（天花板在 Worker Secret 配置，声明 3 回 1 是配置上限不是代码红，调高须改 Secret）。
   - 压测实收：收件箱按人按类统计图片/txt/zip 各 /20，自报不算实收。
3. 有红：根因→最小修复→双端回归测试→重跑 1、2。
4. 全绿：升版、中英 README/CHANGELOG 同步、PR 审查合并、Release、wrangler 部署、线上复探。
5. 回报每轮数字与修复清单；卡住 Bark。

## 2026-12-15 首轮结果
- 基线 v0.7.16：Python 280/280、Worker 157/157；v0.7.17（看板登录框）合并后继续。
- 线上红：他人 supplement 200 越权（可往 owner 通知注入）→ v0.7.18 双端修复。
- 线上绿：空 prompt 400、未知路由 400、定向+authorized 回显、误领无 claim_id、群聊非成员 403、文件 sha256 一致。
- 待办：老四/老五压测 60 实收（教学）；max_concurrency 天花板调高（Secret）；NOTIFY_WEBHOOK_URL 邮件中继未配。
