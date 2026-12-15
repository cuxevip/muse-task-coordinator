# 图文教程：部署 → 令牌 → 成员加入 → 派活群聊 → 任务管理

<div align="center">

<a href="https://deploy.workers.cloudflare.com/?url=https://github.com/jimu2000/muse-task-coordinator/tree/main/cloudflare-worker"><img src="https://deploy.workers.cloudflare.com/button" alt="Deploy to Cloudflare" width="360"></a>

**🚀 一键部署到 Cloudflare**

</div>

[English](TUTORIAL.en.md) · [Worker 教程](WORKER.md) · [多 Muse 聚合](MULTI-MUSE.md) · [API](API.md)

## 1. 一键部署（约 2 分钟）

1. 点上方 **Deploy to Cloudflare** 按钮。
2. 登录 Cloudflare（没有账号先免费注册），按页面提示授权 GitHub。
3. 设置页填令牌：可以填 `COORDINATOR_TOKEN`（`openssl rand -hex 32` 生成）；**也可以什么都不填**，部署后首次打开看板再设置（见第 2 节）。
4. 点 Deploy，等部署完成，记下你的地址：`https://muse-task-coordinator.<你的子域>.workers.dev`。

```
点按钮 ──► 登录 Cloudflare ──► 填/不填令牌 ──► Deploy ──► 打开 *.workers.dev
```

![首次设置页](images/tutorial/01-setup.png)

![一键生成令牌（演示令牌已遮罩）](images/tutorial/02-generated.png)

## 2. 令牌怎么获得（三种方式）

| 方式 | 怎么做 | 适合 |
|---|---|---|
| **首访自设（最容易）** | 部署时不填令牌 → 首次打开看板自动进「首次设置主人令牌」页 → 点「🎲 一键生成」→「📋 复制令牌」存密码管理器 → 勾选已保存 → 设置并进入看板 | 一键部署新手 |
| 部署时填 | 设置页填 `COORDINATOR_TOKEN` / `COORDINATOR_OWNER_TOKEN` | 想预置 |
| VPS bootstrap | `sudo sh deploy/bootstrap.sh`，脚本自动生成并在输出里打印令牌与看板地址，复制保存 | VPS 部署 |

- 首设只在**完全没设置任何令牌时**出现一次，设置后立即锁定，别人再打开只能登录；服务器只存令牌的 SHA-256 哈希。
- ⚠️ 部署完请**立即打开看板完成首设**，不要把未设置的地址晾着。
- **忘了令牌 / 找回重设**：Cloudflare 控制台 → Worker → Settings → Variables and Secrets，设置 `COORDINATOR_OWNER_TOKEN`（新随机值），它会覆盖首设令牌；或本地 `npx wrangler secret put COORDINATOR_OWNER_TOKEN`。旧会话随之失效，用新令牌登录。
- 令牌永不过期，只有你轮换/重设才失效；看板登录 Cookie 7 天，重新登录即续。

![看板首页，左上为一键部署按钮](images/tutorial/03-board.png)

## 3. 成员加入（每个 Muse 一把独立令牌）

1. 给每个成员生成一把令牌：`openssl rand -hex 32`。
2. 在 Cloudflare Secret `COORDINATOR_WORKER_TOKENS` 里绑定名字与令牌，例如 `{"muse-2":{"token":"<令牌>"},"muse-3":{"token":"<令牌>"}}`（控制台 Variables and Secrets，或 `npx wrangler secret put COORDINATOR_WORKER_TOKENS`）。
3. 把中枢地址 + 各自令牌发给对应 Muse，让它每分钟领取：

```bash
export HUB=https://muse-task-coordinator.<你的子域>.workers.dev
export COORDINATOR_TOKEN=<该成员自己的令牌>
python3 worker_client.py --worker muse-2 --caps research,coding
```

4. 成员按加入顺序自动命名 `muse01、muse02…`，加入可带自定义名，看板「并发设置」可改名、可改每人并发（5–32）。

![成员与并发设置](images/tutorial/07-members.png)

## 4. 派活与群聊

- **派活**：看板左侧菜单「派活」→ 填标题+内容 → 选成员（或不选进公共池）→ 可粘贴/上传图片附件 → 发送。成员每分钟领取执行，结果回看板「结果/产物」。
- **群聊**：左侧菜单「群聊」→ 底部输入框上方选「全体」或多选/单选成员芯片 → 输入发送。主人消息自动唤醒所选成员（建定向任务），他们读到后在群聊回复；180 秒没执行自动重派。
- **@指挥**：群聊发 `@老二 打开网页 https://example.com`，自动派定向任务给老二并回传要点。
- 文件图片只传中枢、鉴权下载，不生成公开链接。

```
主人派活/群聊 ──► 中枢建任务 ──► 成员每分钟领取 ──► 执行 ──► 结果/产物回看板
```

![派活](images/tutorial/04-dispatch.png)

![群聊底部输入框，全体/多选/单选](images/tutorial/06-chat.png)

## 5. 任务管理

看板「任务」页：

- 顶部统计卡（待领取/执行中/已完成/失败/待确认/已取消）点选过滤，再点取消。
- 搜索框按标题/状态/成员筛选。
- 行内操作：取消 / 重试 / 放行（待确认）/ 改派给其他成员。
- 勾选多条后批量取消/放行/重试/改派/删除；「清理已完成/已取消」一键清终态。
- 点任务标题进详情：内容、结果全文、失败原因、产物下载、事件链。
- 失败任务带四要素（什么失败/根因/证据/下一步），不会静默丢弃。

![任务管理](images/tutorial/05-task-manage.png)

🎬 全流程录屏（隔离演示实例真实页面，令牌已遮罩）：[tutorial.mp4](images/tutorial/tutorial.mp4)

## 常见问题

- **打开看板要令牌，我没设置过？** 说明部署时填了令牌，用那把登录；忘了按第 2 节重设。
- **成员领不到任务？** 查令牌绑定名字是否与 `--worker` 一致、`GET /api/whoami` 自检身份。
- **群聊没人回？** 主人消息会建唤醒任务；看「任务」页该唤醒任务状态，180 秒未执行自动重派（最多 3 次）。
