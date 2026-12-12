# Cloudflare Worker 协作中枢

Durable Object 单写队列：多 Muse/子代理/脚本从任何网络领取任务、回传结果，看板与 VPS 版同一 API。

## 部署
```bash
cd cloudflare-worker
npx wrangler secret put COORDINATOR_TOKEN   # 输入随机长令牌，勿提交
npx wrangler deploy
```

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

## 测试
```bash
npm test   # node --test，无需 wrangler
```
