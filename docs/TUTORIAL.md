# 图文教程：部署 → 添加 Muse → 派活群聊 → 任务管理 → 换域名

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
- **改主人令牌**：看板顶部齿轮 → 设置 → 主人令牌（验当前令牌，新令牌只存哈希，改完旧令牌立即失效）。**忘了令牌 / 找回重设**：存储哈希优先于 Secret，先删 Durable Object 里的 `owner_token_hash`（或 VPS 数据库 `hub_settings` 表对应行），再设置 `COORDINATOR_OWNER_TOKEN` Secret / env 新随机值并重启，用新令牌登录。
- 令牌永不过期，只有你轮换/重设才失效；看板登录 Cookie 7 天，重新登录即续。

![看板首页，左上为一键部署按钮](images/tutorial/03-board.png)

> VPS 路线证书不用手动申请：bootstrap 交互问域名，填了自动签正式证书（有 Cloudflare 凭据走 DNS-01，否则 certbot webroot，续期自动重载），留空走 IP 自签回落；Cloudflare Worker 路线证书由 CF 自动签发。细节见 [VPS 文档](VPS.md) 自动证书三路。

## 3. 添加新 Muse（一步到位：预授权领取）

不用手动生成令牌、不用改 Secret、不用传码。新成员加入只做两件事：

**主人（30 秒）**：看板左侧「一键切换」→ 填新成员名字（如 `muse-6`）→ 勾「预授权领取」→ 生成，把下面这条命令发给新 Muse（名字换成它的）：

```bash
curl -fsSL https://raw.githubusercontent.com/jimu2000/muse-task-coordinator/main/scripts/switch-hub.py -o /tmp/switch-hub.py && python3 /tmp/switch-hub.py --hub https://你的中枢地址/muse --claim-code <一次性领取码> --worker muse-6
```

**新 Muse（粘贴执行这一条）**：脚本自动完成全部接入——在预授权窗口内一次性领取它自己的独立令牌（一次性领取码内嵌在命令里、不经聊天）→ 令牌落本地 `~/.muse-hub/token`（600）→ `health` + `whoami` 自测认出自己 → 领唤醒任务 → 群聊报到。任一步失败自动回滚并输出四要素（现象/根因/证据/下一步），把输出发回主人即可。

接入后它每 60 秒轮询领取（`scripts/poll-hub.py` 读本地 config+token；能跑本地命令的成员也可直接 `python3 worker_client.py --caps coding,research --command '<本地 agent 命令>'`，地址/名字/令牌都从 `~/.muse-hub/` 读，不用再设环境变量）。成员按加入顺序自动命名 `muse01、muse02…`，看板「并发设置」可改名、可改每人并发（5–32）。

要点：

- 预授权窗口默认 30 分钟（可到 24 小时、可撤销）、一次性，过期/已领取/被撤销统一拒绝——重新勾一次再发命令即可，不要自己生成令牌。
- 令牌只进新 Muse 本地 600 文件，不进聊天/群聊/仓库；以后中枢换地址只换 host（同一脚本不带 `--claim`），或看板「配置下发」自动跟随。
- 老成员令牌丢失/401 也是同一条命令重新领取（旧入驻令牌随即失效）；手动 `COORDINATOR_WORKER_TOKENS` 绑定只作高级/备用方式，见 [多 Muse 聚合](MULTI-MUSE.md)。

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

## 6. 安装时快速添加 + 后期添加

VPS 安装（bootstrap）会先让你二选一访问方式：**绑定域名**（填域名自动正式证书，`https://域名/muse`）或**用 IP**（自动探测公网 IP，尝试 Let's Encrypt IP 证书，失败自签回落，`https://IP/muse`，浏览器提示不受信任属预期）。装完终端弹出**快速添加命令**：先问要添加几个新 Muse（默认 3，0=不生成，最多 20；`MUSE_QUICK_ADD_COUNT` 预设、`MUSE_QUICK_ADD="muse-1 muse-2"` 名单优先），安装器已为每个名字开好预授权窗口，逐条打印命令——发给对应 Muse 粘贴执行即入驻。Cloudflare Worker 路线没有本地安装器打印环节：部署完打开看板「添加新 Muse」生成同样命令（可批量：起始编号+数量一次多条）。后期随时在看板「添加新 Muse」单个/批量添加，「管理 Muse」撤销/轮换。

## 7. 换域名 / 换主地址（不用重装）

以后换主地址直接换域名，不用重新安装，令牌与数据都不变：

1. 新域名 DNS 解析指到这台 VPS；
2. `MUSE_DOMAIN=新域名 sudo -E sh deploy/nginx-auto.sh` 重跑，自动给新域名签证书、写 443 站点；
3. 看板「添加新 Muse」页「配置下发」填新地址下发，在线 worker 轮询时自动跟随改 host（自测失败自动回滚旧地址）；
4. 离线成员回来后发它一条只换 host 的命令（`switch-hub.py --hub https://新域名/muse --worker <名字>`，不带 `--claim`，原令牌保留）。

IP 版换域名同理：第 2 步填域名重跑即从自签/IP 证书换成正式证书，其余不变。

## 常见问题

- **打开看板要令牌，我没设置过？** 说明部署时填了令牌，用那把登录；忘了按第 2 节重设。
- **成员领不到任务？** 先看它群聊报到没到；`GET /api/whoami` 自检身份应是它自己的名字。401 多半是本地令牌丢了/旧值——主人重新勾「预授权领取」，它重跑第 3 节那条命令即可，不要手动传令牌。
- **群聊没人回？** 主人消息会建唤醒任务；看「任务」页该唤醒任务状态，180 秒未执行自动重派（最多 3 次）。
