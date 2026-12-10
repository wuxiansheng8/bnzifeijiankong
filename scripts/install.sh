#!/usr/bin/env bash
set -euo pipefail

# 需要 root：优先 sudo，没有 sudo 就直接报错（最小化 Debian 镜像常不带 sudo）
if [[ ${EUID} -ne 0 ]]; then
  if command -v sudo >/dev/null 2>&1; then
    exec sudo bash "$0" "$@"
  else
    echo '请以 root 身份运行：bash install.sh' >&2
    exit 1
  fi
fi

REPO_URL="https://github.com/wuxiansheng8/bnzifeijiankong.git"
IMAGE_REPO="ghcr.io/wuxiansheng8/bnzifeijiankong"

if [[ ! -f docker-compose.yml ]]; then
  # 已经 clone 过：直接进安装目录继续，不重复 apt / clone
  if [[ -f /opt/bnzifeijiankong/docker-compose.yml ]]; then
    cd /opt/bnzifeijiankong
    exec bash /opt/bnzifeijiankong/scripts/install.sh "$@"
  fi
  echo '准备基础依赖（git / curl / sqlite3 / openssl / iproute2 / apache2-utils）...'
  apt-get update -qq
  apt-get install -y git curl ca-certificates sqlite3 openssl iproute2 apache2-utils >/dev/null
  install_dir="/opt/bnzifeijiankong"
  if [[ -d "$install_dir/.git" ]]; then
    git -C "$install_dir" pull --ff-only
  elif [[ -e "$install_dir" ]]; then
    echo "安装目录已存在但不是 Git 仓库：$install_dir" >&2; exit 1
  else
    echo "正在克隆代码到 $install_dir ..."
    git clone --depth 1 "$REPO_URL" "$install_dir"
  fi
  cd "$install_dir"
  exec bash "$install_dir/scripts/install.sh" "$@"
fi

if [[ ! -r /etc/os-release ]]; then echo '无法识别操作系统' >&2; exit 1; fi
. /etc/os-release
case "${ID:-}" in debian|ubuntu) ;; *) echo '仅支持 Debian/Ubuntu 系' >&2; exit 1 ;; esac

# 仅在缺少任一依赖时才调用 apt-get，避免重复 update/install 浪费时间
missing_pkgs=()
command -v git >/dev/null 2>&1 || missing_pkgs+=(git)
command -v curl >/dev/null 2>&1 || missing_pkgs+=(curl)
command -v sqlite3 >/dev/null 2>&1 || missing_pkgs+=(sqlite3)
command -v openssl >/dev/null 2>&1 || missing_pkgs+=(openssl)
command -v ss >/dev/null 2>&1 || missing_pkgs+=(iproute2)
command -v htpasswd >/dev/null 2>&1 || missing_pkgs+=(apache2-utils)
if (( ${#missing_pkgs[@]} > 0 )); then
  echo "安装缺少的系统依赖：${missing_pkgs[*]} ..."
  apt-get update -qq
  apt-get install -y ca-certificates "${missing_pkgs[@]}" >/dev/null
fi
echo '系统依赖就绪。'

if ! command -v docker >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
  echo '未检测到 Docker，开始安装（约 1–3 分钟）...'
  curl -fsSL https://get.docker.com | sh
  systemctl enable --now docker
  echo 'Docker 安装完成。'
else
  echo 'Docker 已安装，跳过。'
fi
systemctl enable --now docker >/dev/null 2>&1 || true

# 统一从 /dev/tty 读取交互输入，确保 curl ... | sudo bash 管道执行时也不会 EOF 失败
TTY_IN="/dev/tty"
if [[ ! -r "$TTY_IN" ]]; then
  TTY_IN="/dev/stdin"
fi

read -r -p '网页端口 [8080]: ' WEB_PORT < "$TTY_IN"
WEB_PORT=${WEB_PORT:-8080}
if [[ ! "$WEB_PORT" =~ ^[0-9]{1,5}$ ]] || (( WEB_PORT < 1 || WEB_PORT > 65535 )); then echo '端口无效' >&2; exit 1; fi
if command -v ss >/dev/null 2>&1; then
  if ss -tln | awk '{print $4}' | grep -Eq "(^|:)${WEB_PORT}$"; then echo "端口 $WEB_PORT 已占用" >&2; exit 1; fi
fi
read -r -p '网页账号 [admin]: ' WEB_USER < "$TTY_IN"
WEB_USER=${WEB_USER:-admin}
read -r -s -p '网页密码（8–72 字节，回车随机生成）: ' PASS < "$TTY_IN"; echo
if [[ -z "$PASS" ]]; then PASS=$(openssl rand -base64 18); echo "随机生成的网页密码（请立即保存）：$PASS"; fi
pass_bytes=$(LC_ALL=C printf '%s' "$PASS" | wc -c)
if (( pass_bytes < 8 || pass_bytes > 72 )); then echo '密码必须为 8–72 字节' >&2; exit 1; fi

mkdir -p data logs secrets backups
openssl rand -hex 32 > secrets/jwt_secret
openssl rand 32 > secrets/master.key
chmod 600 secrets/master.key
chown -R 1000:1000 data logs secrets
PASS_HASH=$(htpasswd -bnBC 10 '' "$PASS" | tr -d ':\n')
JWT_SECRET=$(<secrets/jwt_secret)
GIT_SHA=$(git rev-parse --short HEAD 2>/dev/null || printf unknown)
cat > .env <<EOF
WEB_PORT=$WEB_PORT
WEB_USER=$WEB_USER
WEB_PASS_HASH='$PASS_HASH'
JWT_SECRET=$JWT_SECRET
TZ=Asia/Shanghai
GIT_SHA=$GIT_SHA
BIND_ADDR=0.0.0.0
APP_IMAGE=${IMAGE_REPO}:latest
EOF
chmod 600 .env
if ! curl -s --max-time 5 https://fapi.binance.com/fapi/v1/ping >/dev/null; then echo '警告：币安 API 连通性检测失败，继续安装。'; fi

# 优先拉取 GHCR 预构建镜像（秒级启动）；拉不到则自动降级为本机编译
IMAGE_REF="${IMAGE_REPO}:latest"
if [[ "$GIT_SHA" != "unknown" ]] && docker pull "${IMAGE_REPO}:sha-${GIT_SHA}"; then
  docker tag "${IMAGE_REPO}:sha-${GIT_SHA}" "$IMAGE_REF"
  echo "已拉取预构建镜像 (${IMAGE_REPO}:sha-${GIT_SHA})，跳过本机编译。"
  docker compose up -d --no-build
else
  echo '未找到匹配的 GHCR 预构建镜像，降级为本机构建（首次约 1–3 分钟）...'
  docker compose up -d --build
fi

ready=0
for _ in $(seq 1 90); do
  code=$(curl -sS -o /tmp/bnz-ready.json -w '%{http_code}' --max-time 3 "http://127.0.0.1:${WEB_PORT}/api/ready" || true)
  if [[ "$code" == 200 ]]; then
    # 不使用 python3 解析（最小化 Debian 可能没装 python3），直接用 grep 取 status 字段
    status=$(grep -o '"status"[[:space:]]*:[[:space:]]*"[^"]*"' /tmp/bnz-ready.json 2>/dev/null | head -n1 | sed 's/.*"\([^"]*\)"$/\1/' || true)
    if [[ "$status" == ready ]]; then echo '安装成功：服务与行情均已就绪。'; ready=1; break; fi
    if [[ "$status" == degraded ]]; then echo '服务已启动但行情未连通（仍算安装成功，稍后会自动重连）'; ready=1; break; fi
  fi
  sleep 1
done
if (( ready == 0 )); then docker compose logs --tail=100; exit 1; fi
mkdir -p /usr/local/lib
printf '%s\n' "$PWD" > /usr/local/lib/bnzifeijiankong-root
chmod 644 /usr/local/lib/bnzifeijiankong-root
install -m 755 scripts/bn-upgrade /usr/local/bin/bn-upgrade
printf '访问地址: http://%s:%s\n账号: %s\n版本: %s\n升级命令: bn-upgrade\n' "$(hostname -I | awk '{print $1}')" "$WEB_PORT" "$WEB_USER" "$GIT_SHA"
