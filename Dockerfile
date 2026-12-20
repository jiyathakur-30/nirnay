# NIRNAY Option B — Single same-origin Docker Web Service (React + Django/Gunicorn + private OSRM)
# Strictly self-hosted OSRM (127.0.0.1:5000). No paid external routing service.

# ── Stage 1: Build React + Vite SPA ────────────────────────────────────────────
FROM node:20-alpine AS frontend-build
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ── Stage 2: Fetch & SHA-256 verify preprocessed Bombay OSRM runtime archive ──
FROM debian:bullseye-slim AS osrm-data
ARG OSRM_DATA_URL
ARG OSRM_DATA_SHA256
RUN set -eux; \
    rm -f /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; \
    printf '%s\n' \
      'deb [check-valid-until=no] http://archive.debian.org/debian bullseye main' \
      'deb [check-valid-until=no] http://archive.debian.org/debian bullseye-updates main' \
      'deb [check-valid-until=no] http://archive.debian.org/debian-security bullseye-security main' \
      > /etc/apt/sources.list; \
    apt-get -o Acquire::Check-Valid-Until=false update; \
    apt-get install -y --no-install-recommends \
      ca-certificates curl tar gzip; \
    rm -rf /var/lib/apt/lists/*
RUN test -n "${OSRM_DATA_URL}" || (echo "ERROR: Build arg OSRM_DATA_URL is required." >&2 && exit 1)
RUN test -n "${OSRM_DATA_SHA256}" || (echo "ERROR: Build arg OSRM_DATA_SHA256 is required." >&2 && exit 1)
RUN set -eux; \
    mkdir -p /osrm-data; \
    curl -fL --retry 3 --retry-delay 5 -o /tmp/bombay-osrm.tar.gz "${OSRM_DATA_URL}"; \
    echo "${OSRM_DATA_SHA256}  /tmp/bombay-osrm.tar.gz" | sha256sum -c -; \
    tar -xzf /tmp/bombay-osrm.tar.gz -C /osrm-data; \
    rm -f /tmp/bombay-osrm.tar.gz; \
    test -f /osrm-data/Bombay.osrm.mldgr

# ── Stage 3: Extract OSRM v5.27.1 binary ───────────────────────────────────────
FROM ghcr.io/project-osrm/osrm-backend:v5.27.1 AS osrm-bin

# ── Stage 4: Slim Python 3.12 runtime (Debian 11 matches osrm-backend:v5.27.1) ─
FROM python:3.12-slim-bullseye AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_DEBUG=false \
    FRONTEND_DIST_DIR=/app/frontend/dist \
    OSRM_GRAPH=/osrm-data/Bombay.osrm \
    OSRM_BASE_URL=http://127.0.0.1:5000 \
    PORT=10000

RUN set -eux; \
    rm -f /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; \
    printf '%s\n' \
      'deb [check-valid-until=no] http://archive.debian.org/debian bullseye main' \
      'deb [check-valid-until=no] http://archive.debian.org/debian bullseye-updates main' \
      'deb [check-valid-until=no] http://archive.debian.org/debian-security bullseye-security main' \
      > /etc/apt/sources.list; \
    apt-get -o Acquire::Check-Valid-Until=false update; \
    apt-get install -y --no-install-recommends \
      curl \
      libboost-program-options1.74.0 \
      libboost-filesystem1.74.0 \
      libboost-iostreams1.74.0 \
      libboost-thread1.74.0 \
      libbz2-1.0 \
      liblzma5 \
      libzstd1 \
      zlib1g \
      libstdc++6 \
      libgcc-s1; \
    rm -rf /var/lib/apt/lists/*

COPY --from=osrm-bin /usr/local/bin/osrm-routed /usr/local/bin/osrm-routed

WORKDIR /app
COPY backend/requirements.txt backend/requirements-prod.txt /app/backend/
RUN pip install --no-cache-dir -r /app/backend/requirements-prod.txt

COPY matching/ /app/matching/
COPY config/ /app/config/
COPY data/hospitals.json /app/data/hospitals.json
COPY backend/ /app/backend/
COPY --from=frontend-build /build/frontend/dist /app/frontend/dist
COPY --from=osrm-data /osrm-data /osrm-data
COPY docker/entrypoint.sh /app/entrypoint.sh

# Normalize line endings in case repo was checked out on Windows.
RUN sed -i 's/\r$//' /app/entrypoint.sh && chmod +x /app/entrypoint.sh

# Collect Django admin static files for WhiteNoise at build time.
RUN DJANGO_SECRET_KEY=build-time-only-placeholder \
    DJANGO_DEBUG=false \
    python /app/backend/manage.py collectstatic --noinput

# Run as non-root user.
RUN useradd --create-home --shell /bin/bash nirnay \
    && chown -R nirnay:nirnay /app \
    && chmod -R a+rX /osrm-data
USER nirnay

EXPOSE 10000
ENTRYPOINT ["/app/entrypoint.sh"]
