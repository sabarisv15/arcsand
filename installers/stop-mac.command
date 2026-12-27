#!/usr/bin/env bash
set -euo pipefail

export PATH="/opt/homebrew/bin:/usr/local/bin:/Applications/Docker.app/Contents/Resources/bin:${HOME}/.orbstack/bin:${HOME}/.rd/bin:${PATH}"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [ -f "${SCRIPT_DIR}/docker-compose.offline.yml" ] || [ -f "${SCRIPT_DIR}/docker-compose.yml" ]; then
  ROOT_DIR="${SCRIPT_DIR}"
else
  ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
fi
cd "${ROOT_DIR}"

echo "Stopping ArcSand API..."
if [ -f "docker-compose.offline.yml" ] && [ -d "images" ]; then
  docker compose -f docker-compose.offline.yml down
else
  docker compose down
fi
echo "[OK] ArcSand stopped."
read -r -p "Press Return to close..."
