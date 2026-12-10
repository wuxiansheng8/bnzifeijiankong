# syntax=docker/dockerfile:1
FROM node:20-alpine AS frontend-build
WORKDIR /src/frontend
# 给 Node 提高堆上限：vite 构建 naive-ui + echarts 时默认 250MB 会 OOM
ENV NODE_OPTIONS=--max-old-space-size=1024
# 使用 npmmirror（亚洲节点拉包快数倍）；失败自动回退官方源
RUN npm config set registry https://registry.npmmirror.com \
    && npm config set fetch-retries 3 \
    && npm config set fetch-retry-maxtimeout 60000
COPY frontend/package*.json ./
RUN if [ -f package-lock.json ]; then npm ci --no-audit --no-fund; else npm install --no-audit --no-fund; fi
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS runtime
ARG GIT_SHA=unknown
ENV GIT_SHA=${GIT_SHA} PYTHONPATH=/app/backend PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && adduser --disabled-password --gecos '' --uid 1000 appuser
COPY backend/requirements.txt /app/backend/requirements.txt
# pip 用清华源加速（东京节点直连 PyPI 较慢，cryptography 等需要编译）
RUN pip install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple \
        --trusted-host pypi.tuna.tsinghua.edu.cn \
        -r /app/backend/requirements.txt
COPY backend/ /app/backend/
COPY --from=frontend-build /src/frontend/dist /app/frontend/dist
RUN mkdir -p /app/data /app/logs /app/secrets && chown -R 1000:1000 /app
USER 1000
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/health || exit 1
CMD ["uvicorn","app.main:app","--host","0.0.0.0","--port","8000","--workers","1"]
