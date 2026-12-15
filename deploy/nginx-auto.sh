#!/bin/sh
# Muse Task Coordinator — nginx 自动反代 / 自动适配（Debian/Ubuntu）
#
# 行为：
#   - 未装 nginx：自动安装，生成子路径反代配置（默认 /muse/ ->
#     127.0.0.1:9529），nginx -t 通过后 reload。
#   - 已装 nginx：不重装、不覆盖现有站点。目标域名已有 server 块时，
#     把反代 location 片段 include 插入/更新到那个块里；没有才新建
#     独立站点文件。改前带时间戳备份，nginx -t 失败自动回滚。
#   - 单文件 nginx.conf 自适应：nginx.conf 不 include sites-enabled
#     （或 conf.d）时，新建的站点文件不会生效、certbot 也找不到
#     server 块——检测到缺失就在 http 块结束前插入 include（备份、
#     nginx -t 失败回滚、幂等不重复插入）；已有 include 则不动。
#     目标域名 server 块直接写在 nginx.conf 里时，片段插入那个块。
#   - 有域名且无证书：尝试 certbot 自动签发 HTTPS，失败不中断，
#     给出手动步骤。无域名：只生成配置片段并提示如何启用。
#   - 重跑幂等：片段原地更新，不重复添加。
#
# 环境变量（配置区）：
#   MUSE_DOMAIN=hub.example.com   对外域名（不填只生成片段）
#   MUSE_PATH=/muse               子路径（默认 /muse）
#   MUSE_PORT=9529                中枢本机端口
#   MUSE_EMAIL=you@example.com    certbot 邮箱（默认 admin@域名）
#   MUSE_NGINX=auto|off           off 跳过本脚本
#   MUSE_CERTBOT=auto|off         off 不自动签证书
#   MUSE_NGINX_ROOT=/path         测试隔离：所有路径加此前缀，
#                                 不装包、不 reload（配合 MUSE_NGINX_TEST_CMD）
#   MUSE_NGINX_TEST_CMD="..."     自定义 nginx -t 命令（测试用）
set -eu
umask 022

DOMAIN="${MUSE_DOMAIN:-}"
HUB_PATH="${MUSE_PATH:-/muse}"
PORT="${MUSE_PORT:-9529}"
ROOT="${MUSE_NGINX_ROOT:-}"
case "$HUB_PATH" in
  /*) : ;;
  *) HUB_PATH="/$HUB_PATH" ;;
esac
HUB_PATH="$(printf '%s' "$HUB_PATH" | sed 's:/*$::')"
[ -n "$HUB_PATH" ] || HUB_PATH="/muse"

if [ "${MUSE_NGINX:-auto}" = "off" ]; then
  echo "MUSE_NGINX=off，跳过 nginx 自动反代"
  exit 0
fi
if [ -z "$ROOT" ] && [ "$(id -u)" -ne 0 ]; then
  echo "请以 root 运行 nginx 自动反代（或设 MUSE_NGINX=off 跳过）" >&2
  exit 1
fi

# 1) 检测 / 安装 nginx
if ! command -v nginx >/dev/null 2>&1; then
  if [ -n "$ROOT" ]; then
    echo "隔离模式下未找到 nginx 二进制，跳过安装" >&2
  elif command -v apt-get >/dev/null 2>&1; then
    echo "未检测到 nginx，自动安装…"
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq nginx
  else
    echo "未检测到 nginx 且无 apt-get，请先手动安装 nginx 后重跑" >&2
    exit 1
  fi
fi
command -v nginx >/dev/null 2>&1 && nginx -v 2>&1 | sed 's/^/检测到 /'

ETC="$ROOT/etc/nginx"
SNIPPET_DIR="$ETC/snippets"
SNIPPET="$SNIPPET_DIR/muse-hub-location.conf"
mkdir -p "$SNIPPET_DIR"

# 2) 生成优化反代片段（原地更新，幂等）
cat > "$SNIPPET" <<EOF
# muse-hub begin (managed by muse-task-coordinator nginx-auto.sh)
# 看板 https://你的域名$HUB_PATH/  健康检查 https://你的域名$HUB_PATH/health
location = $HUB_PATH {
    return 301 $HUB_PATH/;
}
location $HUB_PATH/ {
    proxy_pass http://127.0.0.1:$PORT/;
    proxy_http_version 1.1;
    proxy_set_header Host \$host;
    proxy_set_header X-Real-IP \$remote_addr;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
    proxy_set_header X-Forwarded-Prefix $HUB_PATH;
    proxy_set_header Connection "";
    proxy_connect_timeout 5s;
    proxy_send_timeout 120s;
    proxy_read_timeout 120s;
    client_max_body_size 16m;
    proxy_redirect / $HUB_PATH/;
    proxy_set_header Accept-Encoding "";
    gzip on;
    gzip_types text/css application/javascript application/json;
    gzip_min_length 1024;
    add_header X-Content-Type-Options nosniff always;
    add_header X-Frame-Options DENY always;
    add_header Referrer-Policy no-referrer always;
    sub_filter_once off;
    sub_filter '"/api/' '"$HUB_PATH/api/';
    sub_filter '"/logout"' '"$HUB_PATH/logout"';
    sub_filter '"/login"' '"$HUB_PATH/login"';
    sub_filter 'action=/logout' 'action=$HUB_PATH/logout';
}
# muse-hub end
EOF
echo "反代片段已生成：$SNIPPET（$HUB_PATH/ -> 127.0.0.1:$PORT/）"

if [ -z "$DOMAIN" ]; then
  echo "未设置 MUSE_DOMAIN：片段已就绪，在你的 server 块里加一行即可启用："
  echo "    include $SNIPPET;"
  echo "或带域名重跑：MUSE_DOMAIN=hub.example.com sh deploy/nginx-auto.sh"
  exit 0
fi

# 3) 检测配置布局
if [ -d "$ETC/sites-available" ] && [ -d "$ETC/sites-enabled" ]; then
  LAYOUT="sites"
elif [ -d "$ETC/conf.d" ]; then
  LAYOUT="confd"
else
  mkdir -p "$ETC/sites-available" "$ETC/sites-enabled"
  LAYOUT="sites"
fi
echo "nginx 配置布局：$LAYOUT"

backup() {  # $1=file -> echoes backup path
  b="$1.muse-bak-$(date +%Y%m%d%H%M%S)"
  cp -a "$1" "$b"
  echo "$b"
}
nginx_test() {
  if [ -n "${MUSE_NGINX_TEST_CMD:-}" ]; then
    sh -c "$MUSE_NGINX_TEST_CMD"
  elif [ -n "$ROOT" ]; then
    nginx -t -c "$ETC/nginx.conf"
  else
    nginx -t
  fi
}
rollback() {  # $1=file $2=backup(or empty=delete file)
  if [ -n "$2" ]; then cp -a "$2" "$1"; else rm -f "$1"; fi
  echo "nginx -t 失败，已回滚 $1" >&2
}

# 3b) 单文件 nginx.conf 自适应：确保 http 块 include 站点目录。
# 缺 include 时 sites-enabled/conf.d 里的站点文件根本不生效，
# certbot --nginx 也找不到 server 块。已有 include 不动（幂等）；
# 插入前备份，nginx -t 失败回滚。
NGINX_CONF="$ETC/nginx.conf"
ensure_include() {  # $1=sites|confd
  case "$1" in
    sites) _inc_dir="sites-enabled"
           _inc_line="    include $ETC/sites-enabled/*; # muse-hub" ;;
    confd) _inc_dir="conf.d"
           _inc_line="    include $ETC/conf.d/*.conf; # muse-hub" ;;
    *) return 0 ;;
  esac
  if [ ! -f "$NGINX_CONF" ]; then
    echo "未找到 $NGINX_CONF，跳过 include 检查" >&2
    return 0
  fi
  if grep -Eq "^[[:space:]]*include[[:space:]]+[^;]*$_inc_dir" \
       "$NGINX_CONF"; then
    echo "nginx.conf 已 include $_inc_dir，不动"
    return 0
  fi
  _inc_bak="$(backup "$NGINX_CONF")"
  echo "nginx.conf 未 include $_inc_dir（单文件配置），插入 include（备份 $_inc_bak）…"
  if ! python3 - "$NGINX_CONF" "$_inc_line" <<'PYEOF'
import re, sys
path, line = sys.argv[1:3]
text = open(path).read()
# Mask comments and quoted strings (same length) so braces or the
# word http inside them cannot confuse the block scan.
masked = list(text)
i, state = 0, None
while i < len(text):
    c = text[i]
    if state == '#':
        if c == '\n':
            state = None
        else:
            masked[i] = ' '
    elif state in ('"', "'"):
        if c == state:
            state = None
        elif c != '\n':
            masked[i] = ' '
    elif c in '#"\'':
        state = c
        masked[i] = ' '
    i += 1
masked = ''.join(masked)
m = re.search(r'\bhttp\s*\{', masked)
if not m:
    open(path, 'w').write(text.rstrip('\n') + "\nhttp {\n" + line + "\n}\n")
    sys.exit(0)
depth, i = 1, m.end()
while i < len(masked) and depth:
    depth += {'{': 1, '}': -1}.get(masked[i], 0)
    i += 1
if depth:
    sys.exit(1)
sep = '' if text[i - 2:i - 1] == '\n' else '\n'
open(path, 'w').write(text[:i - 1] + sep + line + "\n" + text[i - 1:])
PYEOF
  then
    rollback "$NGINX_CONF" "$_inc_bak"
    echo "未能定位 nginx.conf 的 http 块，已回滚" >&2
    exit 1
  fi
  if ! nginx_test; then
    rollback "$NGINX_CONF" "$_inc_bak"
    exit 1
  fi
  echo "已插入 include $_inc_dir 到 nginx.conf 的 http 块"
}

# 4) 找目标域名的现有 server 块（已装适配：插入 include，不覆盖站点）
# 单文件配置：server 块可能直接写在 nginx.conf 里，那个块一定生效，
# 优先适配它，也就不需要再给 sites-enabled 补 include（免重复站点）。
TARGET_FILE=""
TARGET_KIND=""
if [ -f "$NGINX_CONF" ] && \
   grep -v '^[[:space:]]*#' "$NGINX_CONF" | \
   grep -Eq "server_name[^;]*[[:space:]]$DOMAIN([[:space:];]|$)"; then
  TARGET_FILE="$NGINX_CONF"
fi
if [ -z "$TARGET_FILE" ]; then
  for d in "$ETC/sites-enabled" "$ETC/conf.d" "$ETC/sites-available"; do
    [ -d "$d" ] || continue
    for f in "$d"/*; do
      [ -f "$f" ] || continue
      case "$f" in *.muse-bak-*) continue ;; esac
      if grep -Eq "server_name[^;]*[[:space:]]$DOMAIN([[:space:];]|$)" "$f" 2>/dev/null; then
        # sites-available 里命中的文件要确认已启用；未启用则新建独立站点
        if [ "$d" = "$ETC/sites-available" ] && [ ! -e "$ETC/sites-enabled/$(basename "$f")" ]; then
          continue
        fi
        # Resolve symlinks (sites-enabled -> sites-available) so
        # backup/edit/rollback act on the real file.
        TARGET_FILE="$(readlink -f "$f")"
        case "$d" in
          */conf.d) TARGET_KIND="confd" ;;
          *) TARGET_KIND="sites" ;;
        esac
        break 2
      fi
    done
  done
fi
# 站点文件所在目录必须被 nginx.conf include，否则建了也不生效。
if [ "$TARGET_FILE" != "$NGINX_CONF" ]; then
  ensure_include "${TARGET_KIND:-$LAYOUT}"
fi

INCLUDE_LINE="    include $SNIPPET; # muse-hub"
if [ -n "$TARGET_FILE" ]; then
  if grep -q "muse-hub-location.conf" "$TARGET_FILE"; then
    echo "域名 $DOMAIN 的 server 块已含中枢反代（$TARGET_FILE），片段已原地更新"
  else
    BAK="$(backup "$TARGET_FILE")"
    echo "域名 $DOMAIN 已有 server 块：$TARGET_FILE（备份 $BAK），插入反代 include…"
    if ! python3 - "$TARGET_FILE" "$DOMAIN" "$INCLUDE_LINE" "$HUB_PATH" <<'PYEOF'
import re, sys
path, domain, include, hub_path = sys.argv[1:5]
text = open(path).read()
def block_end(t, start):
    depth, i = 1, start
    while i < len(t) and depth:
        depth += {'{': 1, '}': -1}.get(t[i], 0)
        i += 1
    return i
def server_span(t):
    for m in re.finditer(r'\bserver\s*\{', t):
        i = block_end(t, m.end())
        names = re.search(r'server_name\s+([^;]+);', t[m.start():i])
        if names and domain in names.group(1).split():
            return m.start(), i
    return None
span = server_span(text)
if not span:
    sys.exit(1)
# Drop every hand-written location for the hub path inside the
# target server block; the snippet replaces them (no duplicates).
while True:
    a, b = server_span(text)
    block = text[a:b]
    lm = re.search(r'location\s+(?:=\s*)?' + re.escape(hub_path)
                   + r'/?\s*\{', block)
    if not lm:
        break
    j = block_end(text, a + lm.end())
    text = text[:a + lm.start()] + text[j:]
a, b = server_span(text)
open(path, 'w').write(text[:b - 1] + include + "\n" + text[b - 1:])
PYEOF
    then
      rollback "$TARGET_FILE" "$BAK"
      echo "未能定位 $DOMAIN 的 server 块，已回滚" >&2
      exit 1
    fi
    if ! nginx_test; then
      rollback "$TARGET_FILE" "$BAK"
      exit 1
    fi
    echo "已适配现有站点：$TARGET_FILE"
  fi
else
  # 5) 无对应块：新建独立站点文件
  CERT_DIR="$ROOT/etc/letsencrypt/live/$DOMAIN"
  if [ "$LAYOUT" = "sites" ]; then
    SITE="$ETC/sites-available/muse-hub.conf"
  else
    SITE="$ETC/conf.d/muse-hub.conf"
  fi
  BAK=""
  [ -f "$SITE" ] && BAK="$(backup "$SITE")"
  if [ -f "$CERT_DIR/fullchain.pem" ]; then
    cat > "$SITE" <<EOF
# muse-hub site (managed by muse-task-coordinator nginx-auto.sh)
server {
    listen 443 ssl;
    ssl_protocols TLSv1.2 TLSv1.3;
    server_name $DOMAIN;
    ssl_certificate $CERT_DIR/fullchain.pem;
    ssl_certificate_key $CERT_DIR/privkey.pem;
    add_header Strict-Transport-Security "max-age=31536000" always;
$INCLUDE_LINE
}
server {
    listen 80;
    server_name $DOMAIN;
    return 301 https://\$host\$request_uri;
}
EOF
  else
    cat > "$SITE" <<EOF
# muse-hub site (managed by muse-task-coordinator nginx-auto.sh)
server {
    listen 80;
    server_name $DOMAIN;
$INCLUDE_LINE
}
EOF
  fi
  if [ "$LAYOUT" = "sites" ]; then
    ln -sf "$SITE" "$ETC/sites-enabled/muse-hub.conf"
  fi
  if ! nginx_test; then
    rollback "$SITE" "$BAK"
    [ "$LAYOUT" = "sites" ] && [ -z "$BAK" ] && rm -f "$ETC/sites-enabled/muse-hub.conf"
    exit 1
  fi
  echo "已新建站点：$SITE"
fi

# 6) reload（隔离模式跳过）
if [ -z "$ROOT" ]; then
  if command -v systemctl >/dev/null 2>&1; then
    systemctl reload nginx 2>/dev/null || systemctl restart nginx
  else
    nginx -s reload 2>/dev/null || nginx
  fi
  echo "nginx 已 reload"
fi

# 7) HTTPS：有域名无证书时尝试 certbot，失败不中断
CERT_DIR="$ROOT/etc/letsencrypt/live/$DOMAIN"
if [ "${MUSE_CERTBOT:-auto}" != "off" ] && [ -z "$ROOT" ] && \
   [ ! -f "$CERT_DIR/fullchain.pem" ]; then
  EMAIL="${MUSE_EMAIL:-admin@$DOMAIN}"
  if ! command -v certbot >/dev/null 2>&1 && \
     command -v apt-get >/dev/null 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
      certbot python3-certbot-nginx || true
  fi
  if command -v certbot >/dev/null 2>&1; then
    echo "尝试 certbot 自动签发 $DOMAIN 证书…"
    if certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos \
         -m "$EMAIL" --redirect; then
      echo "HTTPS 证书已签发并启用"
    else
      echo "certbot 自动签发失败（不影响中枢运行）。手动步骤：" >&2
      echo "  1) 确认 $DOMAIN 的 A 记录指向本机、80 端口可达" >&2
      echo "  2) certbot --nginx -d $DOMAIN" >&2
    fi
  else
    echo "无 certbot，手动签发：apt install certbot python3-certbot-nginx && certbot --nginx -d $DOMAIN" >&2
  fi
fi

echo "完成：看板 https://$DOMAIN$HUB_PATH/ 健康检查 https://$DOMAIN$HUB_PATH/health"
