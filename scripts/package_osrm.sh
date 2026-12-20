#!/usr/bin/env bash
set -euo pipefail

# Package ONLY the runtime Bombay.osrm.* files (excludes .pbf, .poly, CHECKSUM.txt)
# into a compressed archive for free hosting as a GitHub Release asset.
# Prints the exact SHA-256 digest required for the OSRM_DATA_SHA256 Docker build arg.

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OSRM_DIR="${REPO_ROOT}/data/osrm"
OUT_FILE="${1:-${REPO_ROOT}/bombay-osrm-v5.27.1-mld.tar.gz}"

if [[ ! -f "${OSRM_DIR}/Bombay.osrm.mldgr" ]]; then
  echo "ERROR: ${OSRM_DIR}/Bombay.osrm.mldgr not found. Run scripts/build_osrm.sh first." >&2
  exit 1
fi

tar -czf "${OUT_FILE}" -C "${OSRM_DIR}" Bombay.osrm.*
echo "Created: ${OUT_FILE}"
ls -lh "${OUT_FILE}"

if command -v sha256sum >/dev/null 2>&1; then
  sha256sum "${OUT_FILE}"
elif command -v shasum >/dev/null 2>&1; then
  shasum -a 256 "${OUT_FILE}"
fi
