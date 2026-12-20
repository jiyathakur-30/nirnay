#!/usr/bin/env bash
set -euo pipefail

# Download BBBike Bombay OSM extract, verify the documented MD5, and build
# self-hosted OSRM MLD routing files into data/osrm/ using Docker (v5.27.1).

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OSRM_DIR="${REPO_ROOT}/data/osrm"
PBF_URL="https://download.bbbike.org/osm/bbbike/Bombay/Bombay.osm.pbf"
PBF_FILE="${OSRM_DIR}/Bombay.osm.pbf"
EXPECTED_MD5="0647ff75a526df9df6371e6719f3a739"
OSRM_IMAGE="ghcr.io/project-osrm/osrm-backend:v5.27.1"

mkdir -p "${OSRM_DIR}"

echo "==> Downloading ${PBF_URL}"
curl -fL -o "${PBF_FILE}" "${PBF_URL}"

echo "==> Verifying MD5 (${EXPECTED_MD5})"
if command -v md5sum >/dev/null 2>&1; then
  ACTUAL_MD5="$(md5sum "${PBF_FILE}" | awk '{print $1}')"
elif command -v md5 >/dev/null 2>&1; then
  ACTUAL_MD5="$(md5 -q "${PBF_FILE}")"
else
  echo "ERROR: Neither md5sum nor md5 is installed." >&2
  exit 1
fi

if [[ "${ACTUAL_MD5}" != "${EXPECTED_MD5}" ]]; then
  echo "ERROR: MD5 mismatch for Bombay.osm.pbf (expected ${EXPECTED_MD5}, got ${ACTUAL_MD5})." >&2
  echo "Note: BBBike refreshes weekly extracts; check CHECKSUM.txt and docs/data_sources.md before updating." >&2
  exit 1
fi
echo "MD5 OK: ${ACTUAL_MD5}"

echo "==> Running osrm-extract (-p /opt/car.lua)"
docker run --rm -v "${OSRM_DIR}:/data" "${OSRM_IMAGE}" osrm-extract -p /opt/car.lua /data/Bombay.osm.pbf

echo "==> Running osrm-partition"
docker run --rm -v "${OSRM_DIR}:/data" "${OSRM_IMAGE}" osrm-partition /data/Bombay.osrm

echo "==> Running osrm-customize"
docker run --rm -v "${OSRM_DIR}:/data" "${OSRM_IMAGE}" osrm-customize /data/Bombay.osrm

echo "==> Done. Start services with: docker compose up -d"
