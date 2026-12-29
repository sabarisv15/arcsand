#!/usr/bin/env bash
set -euo pipefail

# ArcSand One-Click Installer for macOS (Apple Silicon & Intel)
# Works both from the repository (installers/) and from an exported offline USB bundle.
#
# Optional environment variables:
#   ARCSAND_INSTALL_TEMPLATES  Templates to make available: general, cyber, or "general cyber".
#                              Defaults to install-templates.txt next to the compose file,
#                              else "general".
#   ARCSAND_INSTALL_NO_PAUSE=1 Do not wait for Return before closing (unattended runs).
#   ARCSAND_INSTALL_READY_RETRIES  Readiness polls (2 s apart) before giving up. Default 30.

export PATH="/opt/homebrew/bin:/usr/local/bin:/Applications/Docker.app/Contents/Resources/bin:${HOME}/.orbstack/bin:${HOME}/.rd/bin:${PATH}"

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
if [ -f "${SCRIPT_DIR}/docker-compose.offline.yml" ] || [ -f "${SCRIPT_DIR}/docker-compose.yml" ]; then
  ROOT_DIR="${SCRIPT_DIR}"
else
  ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
fi
cd "${ROOT_DIR}"

pause_before_close() {
  if [ "${ARCSAND_INSTALL_NO_PAUSE:-0}" != "1" ] && [ -t 0 ]; then
    read -r -p "Press Return to close this window..." _ || true
  fi
}

die() {
  echo ""
  echo "[ERROR] $*"
  pause_before_close
  exit 1
}

echo "============================================================"
echo "  ArcSand Production Sandbox - macOS One-Click Installer"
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
  pause_before_close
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
  for _ in $(seq 1 90); do
    if docker info >/dev/null 2>&1; then
      READY=1
      break
    fi
    sleep 1
  done

  if [ "${READY}" -ne 1 ]; then
    die "Docker engine did not become ready within 90 seconds. Open Docker Desktop (or OrbStack), wait until it shows 'Running', and try again."
  fi
fi
echo "[OK] Docker engine is running."

# 3. Create .env with strong random tokens if missing or placeholder
generate_token() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -base64 32 | tr -d '\n' | tr '+/' '-_' | tr -d '='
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

# set_env_value KEY VALUE: replace an existing KEY= line in .env or append one.
set_env_value() {
  local key="$1" value="$2" tmp
  tmp="$(mktemp "${ROOT_DIR}/.env.XXXXXX")"
  if grep -q "^${key}=" .env; then
    awk -v k="${key}" -v v="${value}" 'BEGIN { FS = OFS = "=" } $1 == k { print k "=" v; next } { print }' .env > "${tmp}"
  else
    cat .env > "${tmp}"
    if [ -s "${tmp}" ] && [ -n "$(tail -c 1 "${tmp}")" ]; then
      printf '\n' >> "${tmp}"
    fi
    printf '%s=%s\n' "${key}" "${value}" >> "${tmp}"
  fi
  mv "${tmp}" .env
  chmod 600 .env
}

if [ ! -f ".env" ]; then
  if [ -f ".env.example" ]; then
    cp .env.example .env
  else
    cat > .env <<'ENVEOF'
ARCSAND_HOST=127.0.0.1
ARCSAND_PORT=8085
ARCSAND_BACKEND=docker
ARCSAND_ALLOW_NETWORK=0
ARCSAND_API_TOKEN=change-me-in-production
ARCSAND_TOKEN_SECRET=change-me-to-64-hex-chars
DOCKER_SOCKET_GID=0
ARCSAND_ALLOWED_MOUNT_ROOTS=
ARCSAND_OCR_SERVICE_URL=http://host.docker.internal:8119
ARCSAND_VLM_FALLBACK_URL=http://host.docker.internal:8080/v1
ARCSAND_VLM_FALLBACK_MODEL=muse-glimmer-1.5
ENVEOF
  fi
fi
chmod 600 .env

if grep -q "change-me-in-production" .env; then
  set_env_value ARCSAND_API_TOKEN "$(generate_token)"
fi
if grep -q "change-me-to-64-hex-chars" .env; then
  set_env_value ARCSAND_TOKEN_SECRET "$(generate_hex)"
fi
# macOS always runs sandboxes as Docker containers.
set_env_value ARCSAND_BACKEND docker
echo "[OK] Configuration ready in ${ROOT_DIR}/.env"

# 4. Decide which sandbox templates this installation needs
TEMPLATE_SPEC="${ARCSAND_INSTALL_TEMPLATES:-}"
if [ -z "${TEMPLATE_SPEC}" ] && [ -f "${ROOT_DIR}/install-templates.txt" ]; then
  TEMPLATE_SPEC="$(grep -v '^#' "${ROOT_DIR}/install-templates.txt" | tr '\r\n,' '   ')"
fi
TEMPLATE_SPEC="${TEMPLATE_SPEC:-general}"
TEMPLATES=()
for t in ${TEMPLATE_SPEC//,/ }; do
  case "${t}" in
    general|cyber) TEMPLATES+=("${t}") ;;
    *) die "Unknown ArcSand template '${t}' (expected general or cyber)." ;;
  esac
done
[ "${#TEMPLATES[@]}" -gt 0 ] || TEMPLATES=(general)

# 5. Detect Offline USB Bundle vs Online Build Mode, and make the images available
OFFLINE_IMAGES=()
if [ -d "${ROOT_DIR}/images" ]; then
  while IFS= read -r img; do
    OFFLINE_IMAGES+=("${img}")
  done < <(find "${ROOT_DIR}/images" -maxdepth 1 -type f \( -name "*.tar" -o -name "*.tar.gz" \) | sort)
fi

COMPOSE=(docker compose)
OFFLINE=0
if [ "${#OFFLINE_IMAGES[@]}" -gt 0 ]; then
  OFFLINE=1
  COMPOSE=(docker compose -f docker-compose.offline.yml)
  echo ""
  echo "[INFO] Offline USB image bundle detected (${#OFFLINE_IMAGES[@]} archive(s)). Loading into Docker..."
  for archive in "${OFFLINE_IMAGES[@]}"; do
    echo "       Loading $(basename "${archive}")..."
    docker load -i "${archive}" || die "Failed to load image archive $(basename "${archive}")"
  done
  docker image inspect arcsand-api:latest >/dev/null 2>&1 \
    || die "The offline bundle does not contain the arcsand-api:latest image."
else
  echo ""
  echo "[INFO] Building the ArcSand API image..."
  docker compose build || die "docker compose build failed"
fi

for t in "${TEMPLATES[@]}"; do
  image="arcsand-${t}:latest"
  if docker image inspect "${image}" >/dev/null 2>&1; then
    echo "[OK] Sandbox template image ${image} is available."
    continue
  fi
  if [ "${OFFLINE}" -eq 1 ]; then
    die "Sandbox template image ${image} is missing from the offline bundle (images/arcsand-${t}.tar)."
  fi
  if [ ! -f "${ROOT_DIR}/templates/${t}/Dockerfile" ]; then
    die "Sandbox template image ${image} is not loaded and templates/${t}/Dockerfile is not available to build it."
  fi
  echo "[INFO] Building sandbox template image ${image} (first run can take several minutes)..."
  docker build --build-arg "OPENCODE_INSTALL_MODE=online" -t "${image}" "${ROOT_DIR}/templates/${t}" \
    || die "Building sandbox template image ${image} failed"
  echo "[OK] Built ${image}."
done

# 6. The API container runs as a non-root user: grant it the group that owns the Docker socket
SOCKET_GID="$(docker run --rm --user 0 --entrypoint stat -v /var/run/docker.sock:/var/run/docker.sock arcsand-api:latest -c '%g' /var/run/docker.sock 2>/dev/null | tr -d '[:space:]' || true)"
case "${SOCKET_GID}" in
  ''|*[!0-9]*)
    echo "[WARN] Could not detect the Docker socket group; using gid 0."
    SOCKET_GID=0
    ;;
esac
set_env_value DOCKER_SOCKET_GID "${SOCKET_GID}"

# 7. Start the API
echo ""
echo "[INFO] Starting ArcSand API..."
"${COMPOSE[@]}" up -d || die "docker compose startup failed"

# 8. Verify live health and REAL readiness (Docker daemon reachable + template image loaded)
ARCSAND_PORT="$(grep -E '^ARCSAND_PORT=' .env | tail -n 1 | cut -d'=' -f2 | tr -d '[:space:]' || true)"
ARCSAND_PORT="${ARCSAND_PORT:-8085}"
HEALTH_URL="http://127.0.0.1:${ARCSAND_PORT}/healthz"
READY_URL="http://127.0.0.1:${ARCSAND_PORT}/readyz"

echo "[INFO] Waiting for ArcSand API at ${HEALTH_URL}..."
HEALTHY=0
for _ in $(seq 1 30); do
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
  pause_before_close
  exit 1
fi

READY_RETRIES="${ARCSAND_INSTALL_READY_RETRIES:-30}"
case "${READY_RETRIES}" in ''|*[!0-9]*) READY_RETRIES=30 ;; esac
READY_CODE=000
READY_BODY=""
for attempt in $(seq 1 "${READY_RETRIES}"); do
  READY_BODY="$(curl -sS -o - -w '\n%{http_code}' --max-time 20 "${READY_URL}" 2>/dev/null || true)"
  READY_CODE="$(printf '%s' "${READY_BODY}" | tail -n 1)"
  READY_BODY="$(printf '%s' "${READY_BODY}" | sed '$d')"
  if [ "${READY_CODE}" = "200" ]; then
    break
  fi
  if [ "${attempt}" -lt "${READY_RETRIES}" ]; then
    sleep 2
  fi
done

if [ "${READY_CODE}" != "200" ]; then
  echo ""
  echo "[ERROR] ArcSand API is running but NOT READY to start sandboxes (HTTP ${READY_CODE})."
  echo "Diagnostics from ${READY_URL}:"
  echo "  ${READY_BODY}"
  echo ""
  echo "Recent container logs:"
  docker logs --tail 30 arcsand-api || true
  pause_before_close
  exit 1
fi

echo ""
echo "============================================================"
echo "  ArcSand is RUNNING and READY"
echo "============================================================"
echo "  API Endpoint:  http://127.0.0.1:${ARCSAND_PORT}"
echo "  Health Check:  $(curl -fsS "${HEALTH_URL}")"
echo "  Ready Check:   ${READY_BODY}"
echo "  Templates:     ${TEMPLATES[*]}"
echo "  Token File:    ${ROOT_DIR}/.env"
echo "  Stop Sandbox:  Double-click stop-mac.command"
echo "============================================================"
echo ""
pause_before_close
