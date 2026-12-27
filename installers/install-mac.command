#!/usr/bin/env bash
set -euo pipefail

# ArcSand One-Click Installer for macOS (Apple Silicon & Intel)
# Works both from the repository (installers/) and from an exported offline USB bundle.

export PATH="/opt/homebrew/bin:/usr/local/bin:/Applications/Docker.app/Contents/Resources/bin:${HOME}/.orbstack/bin:${HOME}/.rd/bin:${PATH}"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [ -f "${SCRIPT_DIR}/docker-compose.offline.yml" ] || [ -f "${SCRIPT_DIR}/docker-compose.yml" ]; then
  ROOT_DIR="${SCRIPT_DIR}"
else
  ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
fi
cd "${ROOT_DIR}"

echo "============================================================"
echo "  ArcSand Production Sandbox — macOS One-Click Installer"
echo "============================================================"
echo "Directory: ${ROOT_DIR}"
echo ""

# 1. Verify Docker CLI is installed
if ! command -v docker >/dev/null 2>&1; then
  echo "[ERROR] Docker is not installed on this Mac."
  echo ""
  echo "Please install Docker Desktop (or OrbStack) first:"
  echo "  - Docker Desktop: https://www.docker.com/products/docker-desktop/"
  echo "  - OrbStack:       https://orbstack.dev/"
  echo ""
  echo "After installing, double-click install-mac.command again."
  read -r -p "Press Return to close..."
  exit 1
fi

# 2. Ensure Docker daemon is running (start automatically if installed)
if ! docker info >/dev/null 2>&1; then
  echo "[INFO] Docker engine is not running yet. Attempting to start it..."
  if [ -d "/Applications/Docker.app" ]; then
    open -a Docker || true
  elif [ -d "/Applications/OrbStack.app" ]; then
    open -a OrbStack || true
  fi

  READY=0
  for i in $(seq 1 45); do
    if docker info >/dev/null 2>&1; then
      READY=1
      break
    fi
    sleep 1
  done

  if [ "${READY}" -ne 1 ]; then
    echo "[ERROR] Docker engine did not become ready within 45 seconds."
    echo "Please open Docker Desktop (or OrbStack), wait until it shows 'Running', and try again."
    read -r -p "Press Return to close..."
    exit 1
  fi
fi
echo "[OK] Docker engine is running."

# 3. Create .env with strong random tokens if missing or placeholder
generate_token() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -base64 32 | tr -d '\n'
  else
    python3 -c 'import secrets; print(secrets.token_urlsafe(32), end="")'
  fi
}

generate_hex() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 32 | tr -d '\n'
  else
    python3 -c 'import secrets; print(secrets.token_hex(32), end="")'
  fi
}

if [ ! -f ".env" ]; then
  if [ -f ".env.example" ]; then
    cp .env.example .env
  else
    cat > .env <<'EOF'
ARCSAND_HOST=127.0.0.1
ARCSAND_PORT=8085
ARCSAND_BACKEND=docker
ARCSAND_ALLOW_NETWORK=0
ARCSAND_API_TOKEN=change-me-in-production
ARCSAND_TOKEN_SECRET=change-me-to-64-hex-chars
CYBERARC_PADDLEOCRVL_SERVICE_URL=http://host.docker.internal:8119
CYBERARC_VLM_FALLBACK_URL=http://host.docker.internal:8080/v1
CYBERARC_VLM_FALLBACK_KEY=arcnave-local
CYBERARC_VLM_FALLBACK_MODEL=muse-glimmer-1.5
EOF
  fi
fi

if grep -q "change-me-in-production" .env; then
  NEW_API_TOKEN="$(generate_token)"
  sed -i.bak "s|change-me-in-production|${NEW_API_TOKEN}|g" .env && rm -f .env.bak
fi
if grep -q "change-me-to-64-hex-chars" .env; then
  NEW_SECRET="$(generate_hex)"
  sed -i.bak "s|change-me-to-64-hex-chars|${NEW_SECRET}|g" .env && rm -f .env.bak
fi
chmod 600 .env
echo "[OK] Configuration ready in ${ROOT_DIR}/.env"

# 4. Detect Offline USB Bundle vs Online Build Mode
OFFLINE_IMAGES=()
if [ -d "${ROOT_DIR}/images" ]; then
  while IFS= read -r img; do
    OFFLINE_IMAGES+=("${img}")
  done < <(find "${ROOT_DIR}/images" -maxdepth 1 -type f \( -name "*.tar" -o -name "*.tar.gz" \) | sort)
fi

if [ "${#OFFLINE_IMAGES[@]}" -gt 0 ]; then
  echo ""
  echo "[INFO] Offline USB image bundle detected (${#OFFLINE_IMAGES[@]} archive(s)). Loading into Docker..."
  for archive in "${OFFLINE_IMAGES[@]}"; do
    echo "       Loading $(basename "${archive}")..."
    docker load -i "${archive}"
  done
  echo "[INFO] Starting ArcSand API in offline mode (zero internet required)..."
  docker compose -f docker-compose.offline.yml up -d
else
  echo ""
  echo "[INFO] Starting ArcSand API via Docker Compose (building if needed)..."
  docker compose up -d --build
fi

# 5. Verify live health and readiness endpoints
ARCSAND_PORT="$(grep -E '^ARCSAND_PORT=' .env | tail -n 1 | cut -d'=' -f2 | tr -d '[:space:]' || true)"
ARCSAND_PORT="${ARCSAND_PORT:-8085}"
HEALTH_URL="http://127.0.0.1:${ARCSAND_PORT}/v1/health"
READY_URL="http://127.0.0.1:${ARCSAND_PORT}/v1/ready"

echo "[INFO] Waiting for ArcSand API at ${HEALTH_URL}..."
HEALTHY=0
for i in $(seq 1 30); do
  if curl -fsS "${HEALTH_URL}" >/dev/null 2>&1; then
    HEALTHY=1
    break
  fi
  sleep 1
done

if [ "${HEALTHY}" -ne 1 ]; then
  echo "[ERROR] ArcSand API did not pass health check within 30 seconds."
  echo "Recent container logs:"
  docker logs --tail 30 arcsand-api || true
  read -r -p "Press Return to close..."
  exit 1
fi

echo ""
echo "============================================================"
echo "  ArcSand is RUNNING and READY"
echo "============================================================"
echo "  API Endpoint:  http://127.0.0.1:${ARCSAND_PORT}"
echo "  Health Check:  $(curl -fsS "${HEALTH_URL}")"
echo "  Ready Check:   $(curl -fsS "${READY_URL}")"
echo "  Token File:    ${ROOT_DIR}/.env"
echo "  Stop Sandbox:  Double-click stop-mac.command"
echo "============================================================"
echo ""
read -r -p "Press Return to close this window..."
