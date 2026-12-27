#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
INSTALL_MODE="${OPENCODE_INSTALL_MODE:-online}"
TARGET="${1:-all}"

if ! command -v docker >/dev/null 2>&1; then
  echo "ERROR: docker is required to build container templates." >&2
  exit 1
fi

build_one() {
  local name="$1"
  local dir="$2"
  echo "=== Building ${name}:latest (OPENCODE_INSTALL_MODE=${INSTALL_MODE}) ==="
  docker build \
    --build-arg "OPENCODE_INSTALL_MODE=${INSTALL_MODE}" \
    -t "${name}:latest" \
    "${dir}"
}

case "${TARGET}" in
  general)
    build_one "arcsand-general" "${ROOT_DIR}/templates/general"
    ;;
  cyber)
    build_one "arcsand-cyber" "${ROOT_DIR}/templates/cyber"
    ;;
  all)
    build_one "arcsand-general" "${ROOT_DIR}/templates/general"
    build_one "arcsand-cyber" "${ROOT_DIR}/templates/cyber"
    ;;
  *)
    echo "Usage: $0 [general|cyber|all]" >&2
    exit 1
    ;;
esac
