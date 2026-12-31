# Build context: this directory. Build on the Pi itself, from the project folder:
#   docker compose build
# (to cross-build on another machine instead:
#   docker buildx build --platform linux/arm64 -t caddy-log-monitor:latest --load .
#  and use linux/arm/v7 if `uname -m` on the Pi prints armv7l)

# ---- 1. UI build ----------------------------------------------------------
FROM node:20-alpine AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---- 2. Python dependencies -------------------------------------------------
FROM python:3.12-slim AS py-build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY backend/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt

# ---- 3. Runtime -------------------------------------------------------------
FROM python:3.12-slim AS runtime

# Fixed non-root UID/GID. Log and blocklist access come from supplementary groups
# (group_add in docker-compose.yml), not from running as root.
RUN groupadd --gid 10001 app \
 && useradd --uid 10001 --gid app --no-create-home --home-dir /app --shell /usr/sbin/nologin app \
 && mkdir -p /data && chown app:app /data

COPY --from=py-build /opt/venv /opt/venv
COPY backend/app /app/app
COPY --from=ui /ui/dist /app/static

ENV PATH=/opt/venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DATA_DIR=/data \
    STATIC_DIR=/app/static \
    BLOCKLIST_DIR=/etc/caddy/blocklist \
    LOG_GLOB=/var/log/caddy/*.log

WORKDIR /app
USER 10001:10001
EXPOSE 8000

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/session', timeout=4).status == 200 else 1)"]

CMD ["uvicorn", "app.main:load_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-server-header"]
