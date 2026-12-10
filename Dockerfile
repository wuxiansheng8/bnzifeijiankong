# syntax=docker/dockerfile:1
FROM node:20-alpine AS frontend-build
WORKDIR /src/frontend
# vite 构建 naive-ui + echarts 时默认 250MB 堆会 OOM，提高到 1GB
ENV NODE_OPTIONS=--max-old-space-size=1024
# 官方 npm registry（本机在日本 AWS，直连 registry.npmjs.org 才是最短路径；
# 中国镜像 npmmirror 从东京访问反而绕远，已弃用）
COPY frontend/package*.json ./
RUN if [ -f package-lock.json ]; then npm ci --no-audit --no-fund; else npm install --no-audit --no-fund; fi
# ARG GIT_SHA 放在 npm ci 之后：既保证前端 __BUILD_SHA__ 与后端锁步（§9.4），又不破坏依赖层缓存
ARG GIT_SHA=unknown
ENV GIT_SHA=${GIT_SHA}
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS runtime
ENV PYTHONPATH=/app/backend PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
# 安装 tzdata 确保容器内 zoneinfo("Asia/Shanghai") 与 TZ 环境变量正常工作（避免 DND 静默失效）
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && adduser --disabled-password --gecos '' --uid 1000 appuser
COPY backend/requirements.txt /app/backend/requirements.txt
# 官方 PyPI（日本节点直连 pypi.org 最快；清华源在中国大陆，从东京访问更慢，已弃用）
RUN pip install --no-cache-dir -r /app/backend/requirements.txt
COPY backend/ /app/backend/
COPY --from=frontend-build /src/frontend/dist /app/frontend/dist
# ARG/ENV GIT_SHA 放在依赖与代码 COPY 之后，避免每次新 commit 导致 apt/pip 层缓存全部失效
ARG GIT_SHA=unknown
ENV GIT_SHA=${GIT_SHA}
RUN mkdir -p /app/data /app/logs /app/secrets && chown -R 1000:1000 /app
USER 1000
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8000","--workers","1"]
