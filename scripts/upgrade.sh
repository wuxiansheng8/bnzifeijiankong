#!/usr/bin/env bash
set -euo pipefail
if [[ ${EUID} -ne 0 ]]; then
  if command -v sudo >/dev/null 2>&1; then
    exec sudo bash "$0" "$@"
  else
    echo '请以 root 身份运行：bash upgrade.sh' >&2
    exit 1
  fi
fi
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$ROOT"
[[ -f .env ]] || { echo '.env 不存在，拒绝升级' >&2; exit 1; }
for tool in curl git sqlite3 openssl docker; do
  command -v "$tool" >/dev/null 2>&1 || { echo "缺少命令：$tool；请先安装该依赖。" >&2; exit 1; }
done
docker compose version >/dev/null 2>&1 || { echo '缺少 Docker Compose 插件；请安装 Docker Compose。' >&2; exit 1; }
mkdir -p backups
stamp=$(date +%Y%m%d_%H%M%S)
DB_BACKUP="backups/db-${stamp}.sqlite"
ENV_BACKUP="backups/env-${stamp}.env"
SECRETS_BACKUP="backups/secrets-${stamp}.tar.gz"
sqlite3 data/db.sqlite ".backup '$DB_BACKUP'"
cp -- .env "$ENV_BACKUP"
tar -czf "$SECRETS_BACKUP" secrets
chmod 600 "$DB_BACKUP" "$ENV_BACKUP" "$SECRETS_BACKUP"
OLD_SHA=$(awk -F= '$1 == "GIT_SHA" {print substr($0, index($0, "=") + 1); exit}' .env)
OLD_IMAGE_REF=$(docker compose config --images | head -n 1)
OLD_CONTAINER=$(docker compose ps -q app | head -n 1)
if [[ -z "$OLD_CONTAINER" || -z "$OLD_IMAGE_REF" ]]; then echo '无法确定当前容器或镜像，拒绝升级' >&2; exit 1; fi
OLD_IMAGE_ID=$(docker inspect --format '{{.Image}}' "$OLD_CONTAINER")
if [[ -z "$OLD_IMAGE_ID" ]]; then echo '无法确定旧镜像 ID，拒绝升级' >&2; exit 1; fi

git fetch --all
git reset --hard origin/main
NEW_SHA=$(git rev-parse --short HEAD)
# 用 awk 写入 SHA，避免将变量内容当作 sed 表达式解释。
awk -v sha="$NEW_SHA" 'BEGIN {done=0} /^GIT_SHA=/ {print "GIT_SHA=" sha; done=1; next} {print} END {if (!done) print "GIT_SHA=" sha}' .env > .env.tmp
mv -- .env.tmp .env
chmod 600 .env

# 优先拉取 GHCR 预构建镜像（精确匹配 sha-$NEW_SHA）；拉不到则降级为本机增量构建（保留层缓存，不再 --no-cache）
IMAGE_REPO="ghcr.io/wuxiansheng8/bnzifeijiankong"
TARGET_IMAGE_REF=$(docker compose config --images | head -n 1)
if docker pull "${IMAGE_REPO}:sha-${NEW_SHA}"; then
  docker tag "${IMAGE_REPO}:sha-${NEW_SHA}" "$TARGET_IMAGE_REF"
  echo "已拉取预构建镜像 (${IMAGE_REPO}:sha-${NEW_SHA})，跳过本机编译。"
  docker compose up -d --force-recreate --no-build
else
  echo '未找到匹配的 GHCR 预构建镜像，降级为本机增量构建...'
  docker compose build --build-arg "GIT_SHA=$NEW_SHA"
  docker compose up -d --force-recreate
fi

verify() {
  local expected_sha="$1" port code status build
  port=$(awk -F= '$1 == "WEB_PORT" {print substr($0, index($0, "=") + 1); exit}' .env)
  for _ in $(seq 1 90); do
    code=$(curl -sS -o /tmp/bnz-ready.json -w '%{http_code}' --max-time 3 "http://127.0.0.1:${port}/api/ready" || true)
    if [[ "$code" == 200 ]]; then
      # 不使用 python3 解析（最小化 Debian 可能没装）；用 grep 取字段
      status=$(grep -o '"status"[[:space:]]*:[[:space:]]*"[^"]*"' /tmp/bnz-ready.json 2>/dev/null | head -n1 | sed 's/.*"\([^"]*\)"$/\1/' || true)
      if [[ "$status" == ready || "$status" == degraded ]]; then
        # expected_sha 为空（旧 .env 未记录 GIT_SHA）时退化为"仅校验健康"，避免回滚被误判失败。
        if [[ -z "$expected_sha" ]]; then
          return 0
        fi
        build=$(curl -fsS --max-time 3 "http://127.0.0.1:${port}/api/version" | grep -o '"build"[[:space:]]*:[[:space:]]*"[^"]*"' | head -n1 | sed 's/.*"\([^"]*\)"$/\1/' || true)
        [[ "$build" == "$expected_sha" ]] && return 0
      fi
    fi
    sleep 1
  done
  return 1
}
if ! verify "$NEW_SHA"; then
  echo '升级校验失败，自动回滚。' >&2
  # 必须先停止写入进程，再移除 WAL/SHM 并覆盖主库，否则会丢失或损坏 SQLite 状态。
  docker compose stop app
  ROLLBACK_CONTAINER=$(docker compose ps -aq app | head -n 1)
  if [[ -n "$ROLLBACK_CONTAINER" ]]; then
    for _ in $(seq 1 30); do
      RUNNING=$(docker inspect --format '{{.State.Running}}' "$ROLLBACK_CONTAINER")
      [[ "$RUNNING" == false ]] && break
      sleep 1
    done
    if [[ $(docker inspect --format '{{.State.Running}}' "$ROLLBACK_CONTAINER") != false ]]; then
      echo '容器未能停止，拒绝覆盖数据库以避免损坏。' >&2; exit 1
    fi
  fi
  rm -f -- data/db.sqlite data/db.sqlite-wal data/db.sqlite-shm
  cp -- "$DB_BACKUP" data/db.sqlite
  chown 1000:1000 data/db.sqlite 2>/dev/null || true
  cp -- "$ENV_BACKUP" .env
  tar -xzf "$SECRETS_BACKUP" -C .
  chmod 600 .env secrets/master.key
  # 把旧镜像 ID 重新指向 Compose 声明的镜像引用；--no-build 防止重新构建覆盖它。
  docker tag "$OLD_IMAGE_ID" "$OLD_IMAGE_REF"
  docker compose up -d --force-recreate --no-build
  if ! verify "$OLD_SHA"; then docker compose logs --tail=100; echo '回滚后校验仍失败' >&2; exit 1; fi
  echo "已回滚到旧版本 ${OLD_SHA:-unknown}。" >&2
  exit 1
fi
docker image prune -f
printf '升级成功：%s → %s\n' "${OLD_SHA:-unknown}" "$NEW_SHA"
# 保留最近五个备份组，按统一时间戳清理旧文件。
for prefix in db env secrets; do
  mapfile -t old_files < <(ls -1t "backups/${prefix}-"* 2>/dev/null || true)
  for file in "${old_files[@]:5}"; do rm -f -- "$file"; done
done
