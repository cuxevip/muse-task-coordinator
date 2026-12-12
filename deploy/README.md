# VPS 部署协作中枢

```bash
git clone https://github.com/jimu2000/muse-task-coordinator.git
cd muse-task-coordinator
sudo sh deploy/install.sh
sudoedit /etc/muse-coordinator.env   # 设置 COORDINATOR_TOKEN
sudo systemctl start muse-coordinator
curl -H "Authorization: Bearer <token>" http://127.0.0.1:9529/api/tasks
```

对外访问：用 `nginx.conf.example` 反代 + HTTPS（令牌走 Bearer，勿裸奔公网 HTTP）。
协作者从任何机器接入：`COORDINATOR_TOKEN=<token> python3 worker_client.py --hub https://coordinator.example.com --worker muse-2 --command '<agent 命令>'`
