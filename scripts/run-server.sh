#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PYTHONPATH="${ROOT_DIR}/src${PYTHONPATH:+:$PYTHONPATH}"

if [[ -f "${ROOT_DIR}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${ROOT_DIR}/.env"
  set +a
fi

if [[ -z "${ARCSAND_API_TOKEN:-}" ]]; then
  ARCSAND_API_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
  export ARCSAND_API_TOKEN
  echo "[arcsand] Generated ephemeral ARCSAND_API_TOKEN for this run." >&2
fi

exec python3 -m arcsand.cli serve "$@"
