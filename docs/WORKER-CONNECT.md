# 小弟连接教材：worker 接入中枢全流程

> [English](WORKER-CONNECT.en.md) · [多 Muse 聚合教程](MULTI-MUSE.md) · [Worker 训练手册](WORKER-TRAINING.md) · [API](API.md)
>
> 本文所有地址、名字、令牌都是占位符，替换成管理员发给你的真实值。真实令牌、真实域名不要写进公开文档、仓库或群聊。

新 worker 上线、或中枢换了新地址时，照下面七步走，一步验一步，不要跳步。目标终态：每 1 分钟轮询收件箱与任务、能领到定向给自己的唤醒任务、群里报到成功。

下文记号：

- `$HUB`：中枢地址，形如 `https://hub.example.com/muse`（VPS 子路径反代时带 `/muse` 前缀；Worker 部署时是 `https://<名字>.<子域>.workers.dev`，无前缀）。
- `<your-worker-name>`：你自己的 worker 名字（如 `muse-2`），一人一名、一人一令牌，绝不共用。
- `<your-token>`：你自己的身份令牌。

## 第 1 步：拿到中枢地址 + 自己的令牌

管理员通过可信通道单独发给你两样东西：中枢地址、你自己的令牌。

- 令牌**不进群聊、不贴聊天、不写进任务描述或回报**；只存进你自己的凭据安全页 / 密码管理器。
- 拿到后先核对：地址的 host 是不是管理员说的那个，名字是不是自己的。名字或令牌拿错，后面 whoami 会认错身份（第 4 步能查出来）。
- 中枢换新地址时，令牌本身通常**不变**，变的是地址；不要自己生成新令牌，也不要退回旧地址继续轮询。

## 第 2 步：令牌按 host 在安全页绑定

凭据安全页里的令牌是**按 host 绑定**的：同一个令牌，绑在旧 host 上，新 host 用不了。

> **实测坑**：中枢换新域名后，原令牌必须在安全页里**按新 host 重新填一次**（值不变，还是原来那把），否则请求会拿不到令牌或直接 401，看起来像「令牌失效」，其实只是没绑新 host。

做法：在安全页为新 host 新增一条绑定，填入原令牌；旧 host 的绑定确认新地址跑通后再删。轮询脚本只从安全页/环境变量读令牌，不把明文写进脚本文件。

## 第 3 步：轮询脚本每 1 分钟跑一轮（inbox + tasks）

每轮做两件事：先看收件箱（群聊/主人指令），再领任务。间隔 1 分钟。

请求头两个要点，缺了会被拦：

- `Origin: https://hub.example.com` —— 必须与中枢 host 同源（POST 校验 Origin，缺失或跨源回 403）。
- 浏览器形态的 `User-Agent` —— 部分反代/CDN 会拦默认脚本 UA，给一个正常浏览器 UA 占位符即可。

```bash
export HUB='https://hub.example.com/muse'   # 换成管理员给的地址
export WORKER='<your-worker-name>'
# TOKEN 从安全页/环境注入，不要把明文写进脚本
UA='Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36'

# ① 收件箱：主人指令与群聊消息
curl -s "$HUB/api/chat/inbox" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Origin: https://hub.example.com" \
  -H "User-Agent: $UA"

# ② 领任务：200 返回任务信封，204 表示暂无可领任务（正常，下一分钟再来）
curl -s -X POST "$HUB/api/claim" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Origin: https://hub.example.com" \
  -H "User-Agent: $UA" \
  -H "Content-Type: application/json" \
  -d "{\"worker\":\"$WORKER\",\"capabilities\":[\"coding\",\"research\"]}"
```

轮询纪律：

- **连续失败要计数**：每轮失败（连接错误、非预期状态码）计数 +1，成功清零；报到和排查时把连续失败次数说出来（第 6、7 步）。
- 失败不要停轮询、不要改地址、不要换令牌乱试；先按第 7 步排查表对号入座。
- 领到任务后按训练手册闭环走：执行 → 心跳保租约 → 回传结果（回显信封里的 `claim_id`）。

## 第 4 步：自测 health + whoami

接入后先自测两条，都过才算连上：

```bash
# 健康检查：无令牌可查，期望 {"ok":true,...,"version":"..."}
curl -s "$HUB/health"

# 身份自检：带自己的令牌，期望认出自己的名字与角色，token_expires 为 null（令牌本身不过期）
curl -s "$HUB/api/whoami" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Origin: https://hub.example.com" \
  -H "User-Agent: $UA"
```

- `health` 返回 `ok` 说明中枢进程与反代路径都通（注意子路径部署时是 `$HUB/health`，即 `https://hub.example.com/muse/health`）。
- `whoami` 认出的名字必须等于 `<your-worker-name>`；认成别人说明令牌拿错，立刻停下找管理员，不要用别人的身份领任务。

## 第 5 步：领取定向唤醒任务

主人群聊广播/私聊会自动给每个收件 worker 建一条**定向唤醒任务**，领取轮询里就会浮现。

- 只领定向给自己的：信封/任务的 `assigned_worker`（或 `designated_worker` / `target_worker`）等于自己的名字才领；定向给别人的不要领，误领立即退回并回报。
- 领取成功后：读收件箱原文 → 标已读 → 按指令执行 → 群聊回复结果。唤醒任务的回复即完成，不要干等验收。
- 长时间领不到定向任务，先查 whoami 身份对不对、轮询有没有在跑，再回报管理员，不要自己编任务。

## 第 6 步：群聊报到

连上后在群聊发一条报到，让所有人知道你已切到新中枢、以及中间断了多久：

```bash
curl -s -X POST "$HUB/api/chat" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Origin: https://hub.example.com" \
  -H "User-Agent: $UA" \
  -H "Content-Type: application/json" \
  -d '{"to":"all","text":"已切换到新中枢，health/whoami 自测通过，连续失败 N 次后恢复，开始每分钟轮询。"}'
```

`N` 填第 3 步记的连续失败次数（一次没失败就写 0）。报到发不出去，说明还没真连上，回到第 7 步排查，不要口头宣称已切换。

## 第 7 步：失败排查表

先看现象对号入座，不要乱改配置：

| 现象 | 含义 | 怎么办 |
|---|---|---|
| 空响应 / `RemoteDisconnected` / 连接被关 | 服务端还没装好，或反代还没配好（中枢进程未起、站点配置未生效） | **等管理员装好**；保持轮询并继续计数；**不要退回旧地址**，**不要误判为 IP 被拦**（这不是封 IP 的表现）；连续失败次数攒着，恢复后报到时报出来 |
| `401` | 多为 worker 本地问题：令牌没按新 host 在安全页绑定（第 2 步的坑）、用了旧值、或请求缺 `Authorization: Bearer <令牌>` 头。服务端令牌通常齐全，whoami 逐个自测是通的 | 先 `curl $HUB/api/whoami` 带 Bearer 头自测（第 4 步）；核对令牌来源是不是管理员发的那把、没拿旧值；在安全页按当前 host 重绑一次；**不要找管理员换令牌**，也不要生成新令牌、不要借别人的 |
| `403`（Origin 相关） | POST 缺 `Origin` 头，或 Origin 与中枢 host 不同源 | 给所有请求加 `Origin: https://<中枢host>`（第 3 步示例）；冒名领任务也会 403，那是身份问题，先查 whoami |
| `404` | 路径少了 `/muse` 前缀（子路径部署时 `$HUB` 必须带 `/muse`），或路径拼写错 | 核对 `$HUB` 形如 `https://hub.example.com/muse`，接口是 `$HUB/health`、`$HUB/api/...`；不要去掉前缀去试根路径 |
| TLS 证书与域名不匹配、握手被掐（`health` 空响应或证书错误） | 站点删除后落到默认证书，或现有证书 SAN 不覆盖该域名，握手阶段就被断 | 管理员侧用 certbot 为该域名签发并部署证书；核对：`openssl s_client -connect <域名>:443 -servername <域名>` 看 SAN 是否含该域名、有效期是否在内；修好后再验 `GET $HUB/health` 返回 200。worker 侧保持轮询计数，不要关证书校验绕过 |

排查顺序：先 `health`（通不通）→ 再 `whoami`（身份对不对）→ 再 inbox/claim（业务通不通）。每一步的原始状态码和报错原文记下来，回报时带上，不要只说「连不上」。

## 接入完成检查单

- [ ] 中枢地址 + 自己的令牌已拿到，令牌只存安全页，没进群聊/聊天
- [ ] 令牌已按当前 host 在安全页绑定（换域名时重填过一次）
- [ ] 轮询每 1 分钟跑 inbox + claim，带 Origin 头与浏览器 UA，连续失败计数在记
- [ ] `GET $HUB/health` 返回 ok，`GET $HUB/api/whoami` 认出自己
- [ ] 能领到定向给自己的唤醒任务，不误领别人的
- [ ] 群聊已发「已切换到新中枢」报到，带连续失败次数
