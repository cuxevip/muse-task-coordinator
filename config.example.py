# ===== 配置区（复制为 config.py 后填写，勿提交真实凭据）=====
MAX_PARALLEL = 4
WORKER_MODE = "echo"        # echo=本地演示 | api=调用模型 API | subagent=子代理
API_BASE_URL = "https://api.example.com/v1"
API_KEY = "YOUR_API_KEY_HERE"
MODEL = "your-model-name"
BARK_KEY = ""
TELEGRAM_BOT_TOKEN = ""
TELEGRAM_CHAT_ID = ""
NOTIFY_WEBHOOK_URL = ""
NTFY_SERVER = ""            # self-hosted ntfy, e.g. https://ntfy.example.com
NTFY_TOKEN = ""             # Bearer token, env/secret file only
NTFY_TOPIC_PREFIX = "muse-wake-"
NTFY_WAKE_HMAC_KEY = ""  # optional, env only
HEARTBEAT_TIMEOUT_SEC = 300
# ===== 配置区结束 =====
