# Bark + ntfy 融合推送设计与部署（v0.7.89）

## 设计
一个事件两条腿，互不替代：
- **Bark 腿**：推主人手机（现有通道，加密在 Bark App 侧配置；服务端只发 title/body）。
- **ntfy 腿**：publish 到目标 worker 的 topic `muse-wake-<worker>`，worker 本机
  `scripts/ntfy-wake-subscribe.py` 长连订阅，收到才唤醒 agent。空闲零轮询、零 token，
  替代每分钟 claim 轮询（实测老三 3 小时轮询烧 3280 万 token 占 60.5%）。

触发点：
- 定向任务创建（task_assigned）：Bark + ntfy 同发（`_notify_event` 带 worker）。
- 群聊唤醒（owner/member_chat_wake）：只发 ntfy 给每个目标 worker，Bark 不逐条推主人防刷屏。
- 任务终态通知不变（Bark/Telegram/webhook）；ntfy 不进终态通道结算，避免 worker 离线拖住归档。

载荷只含 event_id/ts/worker/event/task_id/短 hint（可选 HMAC 签名，NTFY_WAKE_HMAC_KEY），绝不带令牌/凭据；worker 收到后仍用自己的
worker 令牌回中枢读 inbox/claim，ntfy 只是门铃、不是授权。

## .121 自建 ntfy（验收后部署，本补丁未部署）
1. 二进制/Docker 部署 ntfy，监听 127.0.0.1，nginx 反代 `ntfy.<域名>` HTTPS。
2. `auth-default-access: deny-all`；建用户：中枢 publish 账号（write muse-wake-*）、
   每 worker 只读账号（read 自己的 topic），各自 token 只进 env/secret 文件 600。
3. 中枢 env：`NTFY_SERVER=https://ntfy.<域名>`、`NTFY_TOKEN=<publish token>`、
   `NTFY_TOPIC_PREFIX=muse-wake-`；重启 muse-coordinator。
4. 每 worker：`NTFY_SERVER/NTFY_TOKEN(只读)/NTFY_TOPIC=muse-wake-<自己>` +
   `WAKE_CMD=<预筛/claim 脚本>` 常驻跑订阅脚本（systemd/hook 托管，断线自重连、
   since 续传、防抖 5 秒）。
5. 验收：主人群发一条 → 目标 worker 秒级唤醒；定向派任务 → 主人手机 Bark +
   worker 唤醒同时到；停 ntfy 后中枢不报错阻塞（best-effort，失败记 wake_attempts 不影响 Bark 结算）。

## 安全
- topic 白名单拒绝非法 worker/prefix（不归一化防碰撞）；订阅端 flock 单实例、持久去重、游标唤醒成功后推进、退避带抖动、无 shell；ntfy URL 走 netguard（https 或 loopback）。
- token 只在 Authorization 头，不进载荷/日志/群聊。
- ntfy 消息伪造只能按门铃：worker 必须回中枢核对 msg id/任务才行动。
