# syntax=docker/dockerfile:1
# qoder-wb-hub: Unified Multi-Platform AI Gateway (qoder2api-hub + wb2api)
# Supports linux/amd64 and linux/arm64 (including UGREEN NAS RK3588C).

# ---------------------------------------------------------------------------
# Stage 1: Build embedded wb2api Go engine (static binary, CGO_ENABLED=0)
# ---------------------------------------------------------------------------
FROM golang:1.26-alpine AS wb-builder
WORKDIR /wb-src
COPY wb2api/go.mod wb2api/go.sum ./
RUN go mod download
COPY wb2api/ ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/wb2api ./cmd/server \
 && CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/signin_bin ./cmd/signin \
 && CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/login ./cmd/login \
 && CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/credit ./cmd/credit

# ---------------------------------------------------------------------------
# Stage 2: Extract Qoder UMID runtime-info component
# ---------------------------------------------------------------------------
FROM python:3.11-alpine AS umid-builder
ARG TARGETARCH
WORKDIR /build
COPY _install_umid.py ./
RUN apk add --no-cache ca-certificates && \
    arch="x64"; [ "$TARGETARCH" = "arm64" ] && arch="arm64"; \
    python _install_umid.py --platform linux --arch "$arch" --dest /build/umid || \
    echo "WARN: UMID extraction failed (gateway will fall back to derived identity)"; \
    mkdir -p /build/umid

# ---------------------------------------------------------------------------
# Stage 3: Final unified runtime image
# ---------------------------------------------------------------------------
FROM python:3.11-alpine

ENV PYTHONUNBUFFERED=1 \
    HOST=0.0.0.0 \
    PORT=8790 \
    API_KEY= \
    WB_ENABLED=1 \
    WB_BIN=/app/bin/wb2api \
    WB_LISTEN=127.0.0.1:7863 \
    WB_CONFIG_PATH=/app/wb_data/config.json \
    WB_AUTH_DIR=/app/wb_auths \
    WB_STATE_FILE=/app/wb_data/state.json \
    WB_TRAE_DATA_DIR=/app/wb_data/trae \
    WB_PID_FILE=/tmp/wb2api.pid \
    MINIMAX_POOL_FILE=/app/wb_data/minimax_accounts.json \
    MINIMAX_AUTH_FILE=/app/wb_data/minimax_auth.json \
    DOUBAO_POOL_FILE=/app/wb_data/doubao_accounts.json \
    CODEARTS_POOL_FILE=/app/wb_data/codearts_accounts.json \
    CODEARTS_SLOT_ROOT=/app/wb_data/codearts_slots \
    IDEAUTH_POOL_DIR=/app/wb_data/ideauth \
    CHROME_PATH=/usr/bin/chromium-browser \
    TZ=Asia/Shanghai

WORKDIR /app

RUN apk add --no-cache tzdata ca-certificates gcompat libstdc++ libgcc bash wget chromium && \
    cp /usr/share/zoneinfo/${TZ} /etc/localtime && \
    echo "${TZ}" > /etc/timezone

RUN python -m pip install --no-cache-dir "Pillow>=12.1.1,<14"

# Copy qoder-proxy core + unified hub bridge/launcher
COPY qoder_proxy.py qoder_accounts.py qoder_catalog.py qoder_fingerprint.py \
     qoder_scheduler.py qoder_settings.py qoder_sign.py qoder_tasks.py \
     qoder_anthropic.py qoder_anthropic_web.py qoder_agents.py qoder_updater.py \
     qoder_pricing.py qoder_activity.py qoder_webtools.py qoder_official_web.py \
     qoder_web_response.py qoder_external_web.py qoder_session_cache.py \
     qoder_keepalive.py qoder_images.py qoder_cache.py qoder_admin.py \
     qoder_routing.py qoder_logpaths.py qoder_identity_guard.py \
     wb_bridge.py hub_launcher.py \
     dashboard.html baseprompt.json \
     qoder_catalog_intl.json qoder_catalog_cn.json ./

COPY i18n/ ./i18n/
COPY --from=umid-builder /build/umid /app/umid
COPY --from=wb-builder /out/wb2api /app/bin/wb2api
COPY --from=wb-builder /out/signin_bin /app/bin/signin_bin
COPY --from=wb-builder /out/login /app/bin/login
COPY --from=wb-builder /out/credit /app/bin/credit

COPY _test_qoder.py _diag_gateway.py _diag_campaign.py _verify_models.py \
     _refresh_catalog.py _install_umid.py ./

RUN mkdir -p /app/accounts /app/usage /app/logs/usage /app/wb_auths /app/wb_data

VOLUME ["/app/accounts", "/app/usage", "/app/logs", "/app/wb_auths", "/app/wb_data"]

EXPOSE 8790

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/ping' % os.environ.get('PORT','8790'), timeout=3)" || exit 1

CMD ["python", "hub_launcher.py", "--lan"]
