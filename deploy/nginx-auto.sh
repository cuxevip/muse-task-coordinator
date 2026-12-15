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
#   - 自动证书（照搬 M_Bot 套路）：有域名+Cloudflare 凭据
#     (CF_API_TOKEN 或 CF_API_KEY+CF_EMAIL) 走 DNS-01；有域名无
#     CF 凭据走 certbot certonly --webroot（不用 --nginx 插件，
#     443 vhost 自己写，续期 deploy hook 重载 nginx）；80 被占
#     检测后回落并四要素提示；没域名默认自签证书 IP 访问
#     （浏览器提示不受信任），MUSE_IP_CERT=on 且本机有 lego 时
#     尝试 Let's Encrypt IP 证书（shortlived），失败回落自签。
#     装完自检证书颁发者/有效期/域名 + health。
#   - 重跑幂等：片段原地更新，不重复添加。
#
# 环境变量（配置区）：
#   MUSE_DOMAIN=hub.example.com   对外域名（不填走 IP/自签回落）
#   CF_API_TOKEN=...              Cloudflare DNS-01 凭据（可选）
#   CF_API_KEY=... CF_EMAIL=...   Cloudflare DNS-01 凭据（可选）
#   MUSE_IP_CERT=on               没域名时尝试 lego IP 证书
#   MUSE_SELF_SIGNED=off          没域名时不建自签站点（只出片段）
#   MUSE_PATH=/muse               子路径（默认 /muse）
#   MUSE_PORT=9529                中枢本机端口
#   MUSE_EMAIL=you@example.com    certbot 邮箱（默认 admin@域名）
#   MUSE_NGINX=auto|off           off 跳过本脚本
#   MUSE_CERTBOT=auto|off         off 不自动签证书
#   MUSE_NGINX_ROOT=/path         测试隔离：所有路径加此前缀，
#                                 不装包、不 reload（配合 MUSE_NGINX_TEST_CMD）
#   MUSE_NGINX_TEST_CMD="..."     自定义 nginx -t 命令（测试用）
#   MUSE_CERTBOT_CMD="..."        自定义 certbot 命令（测试用）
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

# ---- 入口校验 fail-closed（H7）----
# DOMAIN/PATH/PORT/EMAIL/PUBLIC_IP 等会直插 nginx 配置与 cron，
# 含换行/;}/空格一律拒绝退出，且在写任何文件/装包之前校验。
die_invalid() {  # $1=变量名 $2=说明
  echo "入口校验未通过：$1 $2，拒绝继续（未写任何配置）" >&2
  exit 1
}
valid_domain() {  # LDH 域名：标签字母/数字/连字符，非纯数字 TLD
  [ -n "$1" ] && [ "${#1}" -le 253 ] || return 1
  case "$1" in
    *[!A-Za-z0-9.-]*|.*|*.|*..*|-*|*-|*.-*|*-.*) return 1 ;;
  esac
  _vd_oldifs=$IFS; IFS=.; set -f; set -- $1; IFS=$_vd_oldifs; set +f
  for _vd_label in "$@"; do
    [ "${#_vd_label}" -ge 1 ] && [ "${#_vd_label}" -le 63 ] \
      || return 1
  done
  case "${_vd_label}" in *[!0-9]*) : ;; *) return 1 ;; esac
  return 0
}
valid_hub_path() {  # /段/段，段字符白名单，拒 // 与 . ..
  [ "${#1}" -ge 2 ] && [ "${#1}" -le 128 ] || return 1
  case "$1" in
    /*) : ;;
    *) return 1 ;;
  esac
  case "$1" in
    *[!A-Za-z0-9._~/-]*|*//*|*/|*/./*|*/../*|*/.|*/..) return 1 ;;
  esac
  return 0
}
valid_port() {
  case "$1" in ""|*[!0-9]*|0*) return 1 ;; esac
  [ "${#1}" -le 5 ] && [ "$1" -ge 1 ] && [ "$1" -le 65535 ]
}
valid_email() {  # 单行邮箱：一个 @，本地段白名单，域名 LDH 带点
  [ -n "$1" ] && [ "${#1}" -le 254 ] || return 1
  case "$1" in
    *[!A-Za-z0-9._%+@-]*|*@*@*|@*|*@|.*|*.|*..*) return 1 ;;
  esac
  _ve_local="${1%%@*}"; _ve_dom="${1##*@}"
  [ "${#_ve_local}" -ge 1 ] && [ "${#_ve_local}" -le 64 ] \
    || return 1
  case "$_ve_local" in .*|*.|*..*) return 1 ;; esac
  case "$_ve_dom" in *.*) : ;; *) return 1 ;; esac
  valid_domain "$_ve_dom" || return 1
  case "${_ve_dom##*.}" in *[!A-Za-z]*|?) return 1 ;; esac
  return 0
}
valid_public_ip() {  # ipaddress 校验（仅 IPv4，公网探测同口径）
  command -v python3 >/dev/null 2>&1 || return 1
  MUSE_IP_CHECK="$1" python3 -c '
import ipaddress, os, sys
try:
    ip = ipaddress.ip_address(os.environ["MUSE_IP_CHECK"])
except ValueError:
    raise SystemExit(1)
raise SystemExit(0 if ip.version == 4 and not ip.is_unspecified
                 and not ip.is_multicast else 1)' 2>/dev/null
}
valid_no_ws() {  # 凭据类：拒空白/控制字符（防 INI/cron 换行注入）
  case "$1" in *[[:space:]]*|*[[:cntrl:]]*) return 1 ;; esac
  return 0
}
# server_name 精确 token 比较（域名不作 grep 正则，防误命中
# xhub.example.com / hub.example.com.evil.com / 注释行）。
domain_in_file() {  # $1=域名 $2=文件
  awk -v dom="$1" '
    { sub(/#.*/, ""); buf = buf " " $0 }
    END {
      while (match(buf, /(^|[[:space:];{}])server_name[[:space:]]+[^;]*;/)) {
        s = substr(buf, RSTART, RLENGTH)
        sub(/^[^a-z]*server_name[[:space:]]+/, "", s)
        sub(/;$/, "", s)
        n = split(s, t, /[[:space:]]+/)
        for (i = 1; i <= n; i++) if (t[i] == dom) found = 1
        buf = substr(buf, RSTART + RLENGTH)
      }
      exit(found ? 0 : 1)
    }' "$2" 2>/dev/null
}

[ -z "$DOMAIN" ] || valid_domain "$DOMAIN" \
  || die_invalid "MUSE_DOMAIN" "不是合法 LDH 域名"
valid_hub_path "$HUB_PATH" \
  || die_invalid "MUSE_PATH" "不是合法子路径（段字符 [A-Za-z0-9._~-]）"
valid_port "$PORT" \
  || die_invalid "MUSE_PORT" "不是 1-65535 的端口数字"
[ -z "${MUSE_EMAIL:-}" ] || valid_email "$MUSE_EMAIL" \
  || die_invalid "MUSE_EMAIL" "不是单行邮箱格式"
[ -z "${CF_EMAIL:-}" ] || valid_email "$CF_EMAIL" \
  || die_invalid "CF_EMAIL" "不是单行邮箱格式"
[ -z "${MUSE_PUBLIC_IP:-}" ] || valid_public_ip "$MUSE_PUBLIC_IP" \
  || die_invalid "MUSE_PUBLIC_IP" "不是合法 IPv4 地址"
[ -z "${CF_API_TOKEN:-}" ] || valid_no_ws "$CF_API_TOKEN" \
  || die_invalid "CF_API_TOKEN" "含空白/控制字符"
[ -z "${CF_API_KEY:-}" ] || valid_no_ws "$CF_API_KEY" \
  || die_invalid "CF_API_KEY" "含空白/控制字符"
if [ -n "$ROOT" ]; then
  case "$ROOT" in
    /*) : ;;
    *) die_invalid "MUSE_NGINX_ROOT" "必须是绝对路径" ;;
  esac
  ROOT="$(printf '%s' "$ROOT" | sed 's:/*$::')"
  case "$ROOT" in
    ""|*[!A-Za-z0-9._/-]*|*//*|*/../*|*/..|/etc|/usr|/bin|/sbin|/lib|/lib64|/proc|/sys|/dev|/boot)
      die_invalid "MUSE_NGINX_ROOT" "非法或指向系统目录" ;;
  esac
  case "${ROOT#/}" in
    */*) : ;;
    *) die_invalid "MUSE_NGINX_ROOT" "层级太浅（须至少两级）" ;;
  esac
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
location ^~ /.well-known/acme-challenge/ {
    root ${ROOT:-}/var/www/muse-acme;
    default_type text/plain;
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
    sub_filter '"/task/' '"$HUB_PATH/task/';
    sub_filter '"/logout"' '"$HUB_PATH/logout"';
    sub_filter '"/login"' '"$HUB_PATH/login"';
    sub_filter 'action=/logout' 'action=$HUB_PATH/logout';
    sub_filter 'action=/login' 'action=$HUB_PATH/login';
    sub_filter 'action=/setup' 'action=$HUB_PATH/setup';
}
# muse-hub end
EOF
echo "反代片段已生成：$SNIPPET（$HUB_PATH/ -> 127.0.0.1:$PORT/）"

# ---- 通用辅助（无域名自签分支与有域名分支共用）----
detect_layout() {
  if [ -d "$ETC/sites-available" ] && [ -d "$ETC/sites-enabled" ]; then
    LAYOUT="sites"
  elif [ -d "$ETC/conf.d" ]; then
    LAYOUT="confd"
  else
    mkdir -p "$ETC/sites-available" "$ETC/sites-enabled"
    LAYOUT="sites"
  fi
}
site_path() {
  if [ "$LAYOUT" = "sites" ]; then
    echo "$ETC/sites-available/muse-hub.conf"
  else
    echo "$ETC/conf.d/muse-hub.conf"
  fi
}
reload_nginx() {
  [ -n "$ROOT" ] && return 0
  if command -v systemctl >/dev/null 2>&1; then
    systemctl reload nginx 2>/dev/null || systemctl restart nginx
  else
    nginx -s reload 2>/dev/null || nginx
  fi
  echo "nginx 已 reload"
}
cert_selfcheck() {  # $1=cert pem $2=期望域名或 IP（可空）
  [ -f "$1" ] || return 0
  if command -v openssl >/dev/null 2>&1; then
    echo "证书自检：$(openssl x509 -in "$1" -noout -issuer -enddate -subject 2>/dev/null | tr '\n' ' ')"
    _san="$(openssl x509 -in "$1" -noout -ext subjectAltName 2>/dev/null | tail -1)"
    [ -n "$_san" ] && echo "证书 SAN：$_san"
    if [ -n "${2:-}" ]; then
      case "$_san" in
        *"DNS:$2,"*|*"DNS:$2 "*|*"DNS:$2"|\
        *"IP Address:$2,"*|*"IP Address:$2 "*|*"IP Address:$2")
          echo "证书域名匹配：$2 ✓" ;;
        *) echo "警告：证书 SAN 未见 $2，请核对域名/IP" >&2 ;;
      esac
    fi
  fi
}
write_renewal_hook() {
  _hook_dir="$ROOT/etc/letsencrypt/renewal-hooks/deploy"
  mkdir -p "$_hook_dir"
  cat > "$_hook_dir/muse-hub-reload-nginx.sh" <<'HOOK'
#!/bin/sh
# certbot 续期后重载 nginx，否则新证不生效（M_Bot 套路）。
systemctl reload nginx 2>/dev/null || nginx -s reload 2>/dev/null || true
HOOK
  chmod +x "$_hook_dir/muse-hub-reload-nginx.sh"
  echo "续期 hook 已写：$_hook_dir/muse-hub-reload-nginx.sh"
}
self_signed_site() {  # 没域名回落：自签证书 + IP 访问站点
  detect_layout
  _ssl_dir="$ROOT/etc/muse-hub/ssl"
  mkdir -p "$_ssl_dir"
  _crt="$_ssl_dir/muse-hub-selfsigned.crt"
  _key="$_ssl_dir/muse-hub-selfsigned.key"
  if [ ! -f "$_crt" ] || [ ! -f "$_key" ]; then
    if ! command -v openssl >/dev/null 2>&1; then
      echo "现象：无 openssl，无法生成自签证书" >&2
      echo "根因：本机未装 openssl" >&2
      echo "证据：command -v openssl 无结果" >&2
      echo "下一步：apt install openssl 后重跑，或填 MUSE_DOMAIN 走正式证书" >&2
      return 1
    fi
    _san="DNS:localhost,IP:127.0.0.1"
    [ -n "${MUSE_PUBLIC_IP:-}" ] && _san="$_san,IP:$MUSE_PUBLIC_IP"
    echo "生成自签证书（10 年，仅加密传输，浏览器会提示不受信任）…"
    openssl req -x509 -newkey rsa:2048 -days 3650 -nodes \
      -keyout "$_key" -out "$_crt" -subj "/CN=muse-hub" \
      -addext "subjectAltName=$_san" >/dev/null 2>&1 || {
      echo "自签证书生成失败" >&2; return 1; }
    chmod 600 "$_key"
  fi
  _site="$(site_path)"
  _bak=""
  [ -f "$_site" ] && _bak="$(backup "$_site")"
  cat > "$_site" <<EOF
# muse-hub site (managed by muse-task-coordinator nginx-auto.sh)
# 无域名回落：自签证书 IP 访问，浏览器提示不受信任属预期；
# 有域名后带 MUSE_DOMAIN 重跑即换正式证书。
server {
    listen 443 ssl default_server;
    ssl_protocols TLSv1.2 TLSv1.3;
    server_name _;
    ssl_certificate $_crt;
    ssl_certificate_key $_key;
    include $SNIPPET; # muse-hub
}
server {
    listen 80 default_server;
    server_name _;
    return 301 https://\$host\$request_uri;
}
EOF
  if [ "$LAYOUT" = "sites" ]; then
    ln -sf "$_site" "$ETC/sites-enabled/muse-hub.conf"
  fi
  if ! nginx_test; then
    rollback "$_site" "$_bak"
    [ "$LAYOUT" = "sites" ] && [ -z "$_bak" ] && \
      rm -f "$ETC/sites-enabled/muse-hub.conf"
    return 1
  fi
  reload_nginx
  cert_selfcheck "$_crt" "${MUSE_PUBLIC_IP:-}"
  echo "完成（自签回落）：看板 https://<服务器IP>$HUB_PATH/（浏览器提示证书不受信任，点继续访问；填域名重跑可换正式证书）"
}

if [ -z "$DOMAIN" ]; then
  # 没域名：照搬 M_Bot——先试 IP 证书（可选），默认/失败回落自签。
  if [ "${MUSE_SELF_SIGNED:-auto}" = "off" ]; then
    echo "未设置 MUSE_DOMAIN 且 MUSE_SELF_SIGNED=off：片段已就绪，在你的 server 块里加一行即可启用："
    echo "    include $SNIPPET;"
    exit 0
  fi
  # backup/nginx_test/rollback 在下方有域名分支定义；此处先给
  # 自签分支同名实现（sh 后定义覆盖，行为一致）。
  backup() { b="$1.muse-bak-$(date +%Y%m%d%H%M%S)"; cp -a "$1" "$b"; echo "$b"; }
  nginx_test() {
    if [ -n "${MUSE_NGINX_TEST_CMD:-}" ]; then sh -c "$MUSE_NGINX_TEST_CMD"
    elif [ -n "$ROOT" ]; then nginx -t -c "$ETC/nginx.conf"
    else nginx -t; fi
  }
  rollback() {
    if [ -n "$2" ]; then cp -a "$2" "$1"; else rm -f "$1"; fi
    echo "nginx -t 失败，已回滚 $1" >&2
  }
  if [ "${MUSE_IP_CERT:-off}" = "on" ]; then
    if command -v lego >/dev/null 2>&1 && [ -n "${MUSE_PUBLIC_IP:-}" ] \
       && [ -z "$ROOT" ]; then
      echo "尝试 Let's Encrypt IP 证书（lego shortlived，160 小时）…"
      mkdir -p /var/www/muse-acme
      if lego --accept-tos --email "${MUSE_EMAIL:-admin@localhost}" \
           --http --http.webroot /var/www/muse-acme \
           --domains "$MUSE_PUBLIC_IP" --profile shortlived \
           --path /etc/muse-hub/lego run; then
        echo "IP 证书已签发，写入 443 站点 + 续期 cron（160 小时有效期，每 2 天续）"
        detect_layout
        _site="$(site_path)"; _bak=""
        [ -f "$_site" ] && _bak="$(backup "$_site")"
        cat > "$_site" <<EOF
# muse-hub site (managed by muse-task-coordinator nginx-auto.sh)
server {
    listen 443 ssl default_server;
    ssl_protocols TLSv1.2 TLSv1.3;
    server_name $MUSE_PUBLIC_IP;
    ssl_certificate /etc/muse-hub/lego/certificates/$MUSE_PUBLIC_IP.crt;
    ssl_certificate_key /etc/muse-hub/lego/certificates/$MUSE_PUBLIC_IP.key;
    include $SNIPPET; # muse-hub
}
server {
    listen 80 default_server;
    server_name $MUSE_PUBLIC_IP;
    location ^~ /.well-known/acme-challenge/ {
        root /var/www/muse-acme;
        default_type text/plain;
    }
    return 301 https://\$host\$request_uri;
}
EOF
        [ "$LAYOUT" = "sites" ] && ln -sf "$_site" "$ETC/sites-enabled/muse-hub.conf"
        if nginx_test; then
          reload_nginx
          cat > /etc/cron.d/muse-hub-ip-cert <<CRON
# muse-hub IP cert renewal (160h shortlived, renew every 2 days)
17 3 */2 * * root lego --accept-tos --email ${MUSE_EMAIL:-admin@localhost} --http --http.webroot /var/www/muse-acme --domains $MUSE_PUBLIC_IP --profile shortlived --path /etc/muse-hub/lego renew && (systemctl reload nginx || nginx -s reload)
CRON
          chmod 644 /etc/cron.d/muse-hub-ip-cert
          cert_selfcheck "/etc/muse-hub/lego/certificates/$MUSE_PUBLIC_IP.crt" "$MUSE_PUBLIC_IP"
          echo "完成（IP 证书）：看板 https://$MUSE_PUBLIC_IP$HUB_PATH/"
          exit 0
        fi
        rollback "$_site" "$_bak"
        echo "IP 证书站点 nginx -t 失败，回落自签" >&2
      else
        echo "IP 证书申请失败，回落自签证书" >&2
      fi
    else
      echo "MUSE_IP_CERT=on 但缺 lego 或 MUSE_PUBLIC_IP（或隔离模式），回落自签证书；装 lego 后重跑可重试" >&2
    fi
  fi
  self_signed_site
  exit $?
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
if [ -f "$NGINX_CONF" ] && domain_in_file "$DOMAIN" "$NGINX_CONF"; then
  TARGET_FILE="$NGINX_CONF"
fi
if [ -z "$TARGET_FILE" ]; then
  for d in "$ETC/sites-enabled" "$ETC/conf.d" "$ETC/sites-available"; do
    [ -d "$d" ] || continue
    for f in "$d"/*; do
      [ -f "$f" ] || continue
      case "$f" in *.muse-bak-*) continue ;; esac
      if domain_in_file "$DOMAIN" "$f"; then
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
  if grep -qF "muse-hub-location.conf" "$TARGET_FILE"; then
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
reload_nginx

# 7) 自动证书（照搬 M_Bot 套路）：
#    CF 凭据在场 -> DNS-01；否则 certonly --webroot http-01；
#    不用 --nginx 插件（reload 失败会白发证），443 vhost 自己写；
#    续期 deploy hook 重载 nginx；失败四要素提示不中断中枢。
CERT_DIR="$ROOT/etc/letsencrypt/live/$DOMAIN"
EMAIL="${MUSE_EMAIL:-admin@$DOMAIN}"
ACME_WEBROOT="$ROOT/var/www/muse-acme"
certbot_run() {
  if [ -n "${MUSE_CERTBOT_CMD:-}" ]; then
    sh -c "$MUSE_CERTBOT_CMD \"\$@\"" muse-certbot "$@"
  else
    certbot "$@"
  fi
}
ensure_certbot() {
  command -v certbot >/dev/null 2>&1 && return 0
  [ -n "${MUSE_CERTBOT_CMD:-}" ] && return 0
  [ -n "$ROOT" ] && return 1
  command -v apt-get >/dev/null 2>&1 || return 1
  echo "安装 certbot…"
  # shellcheck disable=SC2086
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq certbot $1 || true
  command -v certbot >/dev/null 2>&1
}
apply_cert_to_site() {
  if [ -z "$TARGET_FILE" ]; then
    _bak=""
    [ -f "$SITE" ] && _bak="$(backup "$SITE")"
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
    location ^~ /.well-known/acme-challenge/ {
        root $ACME_WEBROOT;
        default_type text/plain;
    }
    return 301 https://\$host\$request_uri;
}
EOF
    if ! nginx_test; then rollback "$SITE" "$_bak"; return 1; fi
  elif ! grep -qF "ssl_certificate" "$TARGET_FILE"; then
    _bak="$(backup "$TARGET_FILE")"
    if ! python3 - "$TARGET_FILE" "$DOMAIN" "$CERT_DIR" <<'PYEOF'
import re, sys
path, domain, cert_dir = sys.argv[1:4]
text = open(path).read()
def block_end(t, start):
    depth, i = 1, start
    while i < len(t) and depth:
        depth += {'{': 1, '}': -1}.get(t[i], 0)
        i += 1
    return i
for m in re.finditer(r'\bserver\s*\{', text):
    i = block_end(text, m.end())
    names = re.search(r'server_name\s+([^;]+);', text[m.start():i])
    if names and domain in names.group(1).split():
        lines = ("    listen 443 ssl;\n"
                 "    ssl_protocols TLSv1.2 TLSv1.3;\n"
                 f"    ssl_certificate {cert_dir}/fullchain.pem;\n"
                 f"    ssl_certificate_key {cert_dir}/privkey.pem;\n")
        open(path, 'w').write(text[:m.end()] + "\n" + lines + text[m.end():])
        sys.exit(0)
sys.exit(1)
PYEOF
    then
      rollback "$TARGET_FILE" "$_bak"
      echo "未能把证书行插入 $TARGET_FILE，请手动加 ssl_certificate $CERT_DIR/fullchain.pem" >&2
      return 1
    fi
    if ! nginx_test; then rollback "$TARGET_FILE" "$_bak"; return 1; fi
    echo "已把 443 证书行写入现有站点：$TARGET_FILE"
  fi
  reload_nginx
}
port80_holder() {
  if [ -n "${MUSE_PORT80_HOLDER:-}" ]; then
    echo "$MUSE_PORT80_HOLDER"; return 0
  fi
  [ -n "$ROOT" ] && return 0
  if command -v ss >/dev/null 2>&1; then
    ss -tlnp 2>/dev/null | grep -E '[:.]80[[:space:]]' | \
      grep -v nginx | head -1
  fi
}
cert_fail() {
  echo "现象：$1" >&2
  echo "根因：$2" >&2
  echo "证据：域名 $DOMAIN，证书目录 $CERT_DIR" >&2
  echo "下一步：$3（中枢本身不受影响，修好后重跑本脚本）" >&2
}

if [ -f "$CERT_DIR/fullchain.pem" ]; then
  echo "已有证书：$CERT_DIR/fullchain.pem"
  write_renewal_hook
  cert_selfcheck "$CERT_DIR/fullchain.pem" "$DOMAIN"
elif [ "${MUSE_CERTBOT:-auto}" = "off" ]; then
  echo "MUSE_CERTBOT=off，跳过自动签证书"
else
  mkdir -p "$ACME_WEBROOT"
  ISSUED=""
  if [ -n "${CF_API_TOKEN:-}" ] || \
     { [ -n "${CF_API_KEY:-}" ] && [ -n "${CF_EMAIL:-}" ]; }; then
    echo "检测到 Cloudflare 凭据，域名证书走 DNS-01 自动申请…"
    if ensure_certbot "python3-certbot-dns-cloudflare"; then
      _cred="$(mktemp)"
      chmod 600 "$_cred"
      if [ -n "${CF_API_TOKEN:-}" ]; then
        printf 'dns_cloudflare_api_token = %s\n' "$CF_API_TOKEN" > "$_cred"
      else
        printf 'dns_cloudflare_email = %s\ndns_cloudflare_api_key = %s\n' \
          "$CF_EMAIL" "$CF_API_KEY" > "$_cred"
      fi
      if certbot_run certonly --dns-cloudflare \
           --dns-cloudflare-credentials "$_cred" \
           --dns-cloudflare-propagation-seconds 30 \
           -d "$DOMAIN" --non-interactive --agree-tos -m "$EMAIL"; then
        ISSUED="dns-01"
      else
        cert_fail "Cloudflare DNS-01 签发失败" \
          "CF 凭据权限不足或域名不在该 CF 账号" \
          "核对 CF_API_TOKEN 需 Zone.DNS 编辑权限；将回落 http-01 重试"
      fi
      rm -f "$_cred"
    else
      cert_fail "无 certbot/dns-cloudflare 插件" "插件安装失败" \
        "apt install certbot python3-certbot-dns-cloudflare 后重跑；将回落 http-01"
    fi
  fi
  if [ -z "$ISSUED" ] && [ ! -f "$CERT_DIR/fullchain.pem" ]; then
    _holder="$(port80_holder)"
    if [ -n "$_holder" ]; then
      cert_fail "80 端口被占用，http-01 验证不了" "$_holder" \
        "停掉占用进程或改走 CF DNS-01（设 CF_API_TOKEN）后重跑"
    elif ensure_certbot ""; then
      echo "尝试 certbot webroot 自动签发 $DOMAIN 证书（需域名已解析到本机、80 可达）…"
      if certbot_run certonly --webroot -w "$ACME_WEBROOT" \
           -d "$DOMAIN" --non-interactive --agree-tos -m "$EMAIL"; then
        ISSUED="http-01"
      else
        cert_fail "certbot webroot 签发失败" \
          "域名未解析到本机、80 不可达或触发 LE 限速" \
          "确认 $DOMAIN A 记录指向本机且 80 可达后重跑；或设 CF_API_TOKEN 走 DNS-01"
      fi
    else
      cert_fail "无 certbot" "apt 安装失败或非 Debian/Ubuntu" \
        "手动 apt install certbot 后重跑本脚本"
    fi
  fi
  if [ -f "$CERT_DIR/fullchain.pem" ]; then
    echo "HTTPS 证书已签发（${ISSUED:-已有}），写入 443 站点…"
    write_renewal_hook
    apply_cert_to_site || true
    cert_selfcheck "$CERT_DIR/fullchain.pem" "$DOMAIN"
  fi
fi

# 8) 装完自检 health（非隔离、curl 在场才查，失败只警告）
if [ -z "$ROOT" ] && command -v curl >/dev/null 2>&1; then
  if curl -fsS --max-time 10 "https://$DOMAIN$HUB_PATH/health" \
       >/dev/null 2>&1; then
    echo "自检 health ✓ https://$DOMAIN$HUB_PATH/health"
  else
    echo "自检 health 未通（证书/解析/防火墙待生效？）：https://$DOMAIN$HUB_PATH/health" >&2
  fi
fi
echo "完成：看板 https://$DOMAIN$HUB_PATH/ 健康检查 https://$DOMAIN$HUB_PATH/health"
