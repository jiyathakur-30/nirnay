#!/usr/bin/env bash
set -euo pipefail

OSRM_HOST="127.0.0.1"
OSRM_PORT="5000"
OSRM_THREADS="${OSRM_THREADS:-1}"
OSRM_GRAPH="${OSRM_GRAPH:-/osrm-data/Bombay.osrm}"
GUNICORN_WORKERS="${GUNICORN_WORKERS:-1}"
GUNICORN_THREADS="${GUNICORN_THREADS:-4}"
WEB_PORT="${PORT:-10000}"

if [[ ! -f "${OSRM_GRAPH}.mldgr" ]]; then
  echo "ERROR: OSRM runtime data missing at ${OSRM_GRAPH}.mldgr" >&2
  exit 1
fi

if [[ "${DJANGO_DEBUG:-false}" != "true" ]]; then
  if [[ -z "${DJANGO_SECRET_KEY:-}" ]]; then
    echo "ERROR: DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is not true." >&2
    exit 1
  fi
  if [[ -z "${DATABASE_URL:-}" && -z "${POSTGRES_PASSWORD:-}" ]]; then
    echo "ERROR: DATABASE_URL (or POSTGRES_PASSWORD) must be set." >&2
    exit 1
  fi
  if [[ -z "${DEMO_USER_PASSWORD:-}" ]]; then
    echo "ERROR: DEMO_USER_PASSWORD must be set when DJANGO_DEBUG is not true." >&2
    exit 1
  fi
  if [[ -z "${ADMIN_USER_PASSWORD:-}" ]]; then
    echo "ERROR: ADMIN_USER_PASSWORD must be set when DJANGO_DEBUG is not true." >&2
    exit 1
  fi
  if [[ "${#ADMIN_USER_PASSWORD}" -lt 12 ]]; then
    echo "ERROR: ADMIN_USER_PASSWORD must be at least 12 characters." >&2
    exit 1
  fi
  if [[ "${ADMIN_USER_PASSWORD}" == "${DEMO_USER_PASSWORD}" ]]; then
    echo "ERROR: ADMIN_USER_PASSWORD must be different from DEMO_USER_PASSWORD." >&2
    exit 1
  fi
fi

# Enforce private loopback routing inside the single container.
export OSRM_BASE_URL="http://${OSRM_HOST}:${OSRM_PORT}"

osrm_pid=""
gunicorn_pid=""

shutdown() {
  echo "==> Shutting down OSRM and Gunicorn..."
  [[ -n "${gunicorn_pid}" ]] && kill -TERM "${gunicorn_pid}" 2>/dev/null || true
  [[ -n "${osrm_pid}" ]] && kill -TERM "${osrm_pid}" 2>/dev/null || true
  wait 2>/dev/null || true
}
trap shutdown SIGTERM SIGINT

echo "==> Starting private osrm-routed on ${OSRM_HOST}:${OSRM_PORT} (threads=${OSRM_THREADS})"
osrm-routed \
  --algorithm mld \
  --ip "${OSRM_HOST}" \
  --port "${OSRM_PORT}" \
  --threads "${OSRM_THREADS}" \
  "${OSRM_GRAPH}" &
osrm_pid=$!

echo "==> Running Django migrations (while OSRM loads in parallel)"
python /app/backend/manage.py migrate --noinput

if [[ "${AUTO_SEED_DEMO:-true}" == "true" ]]; then
  echo "==> Running idempotent seed_demo"
  python /app/backend/manage.py seed_demo
fi

if [[ "${DJANGO_DEBUG:-false}" != "true" ]]; then
  echo "==> Configuring public judge demo access and rotating admin/H03-H12 lockdown"
  python /app/backend/manage.py configure_demo_access
fi

echo "==> Waiting for OSRM readiness..."
ready=0
for i in $(seq 1 60); do
  if ! kill -0 "${osrm_pid}" 2>/dev/null; then
    echo "ERROR: osrm-routed exited unexpectedly during startup." >&2
    exit 1
  fi
  if curl -sf "http://${OSRM_HOST}:${OSRM_PORT}/nearest/v1/driving/72.8428,19.0176?number=1" >/dev/null 2>&1; then
    ready=1
    echo "==> OSRM ready (wait=${i}s)"
    break
  fi
  sleep 1
done
if [[ "${ready}" -ne 1 ]]; then
  echo "ERROR: osrm-routed did not become ready within 60s." >&2
  exit 1
fi

echo "==> Starting Gunicorn on 0.0.0.0:${WEB_PORT} (workers=${GUNICORN_WORKERS}, threads=${GUNICORN_THREADS})"
cd /app/backend
gunicorn config.wsgi:application \
  --bind "0.0.0.0:${WEB_PORT}" \
  --workers "${GUNICORN_WORKERS}" \
  --threads "${GUNICORN_THREADS}" \
  --timeout 120 \
  --access-logfile - \
  --error-logfile - &
gunicorn_pid=$!

# Exit non-zero if either child process terminates so Render restarts the container.
set +e
wait -n "${osrm_pid}" "${gunicorn_pid}"
exit_code=$?
set -e
echo "ERROR: A managed process exited (status=${exit_code}); terminating container." >&2
shutdown
exit "${exit_code:-1}"
