#!/usr/bin/env bash
set -euo pipefail

# Build and export a self-contained offline USB deployment bundle for macOS & Windows.
# Usage:
#   bash scripts/export-offline-bundle.sh [general|cyber|all] [output_dir]
# Optional env:
#   ARCSAND_TARGET_PLATFORM=linux/arm64   # Apple Silicon Mac Studio
#   ARCSAND_TARGET_PLATFORM=linux/amd64   # Windows / Intel x86_64 PC

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TARGET="${1:-all}"
OUT_DIR="${2:-${ROOT}/dist/arcsand-offline-bundle}"
PLATFORM="${ARCSAND_TARGET_PLATFORM:-}"

if ! command -v docker >/dev/null 2>&1; then
  echo "[ERROR] Docker is required to build and export offline images." >&2
  exit 1
fi

PLATFORM_ARGS=()
if [ -n "${PLATFORM}" ]; then
  PLATFORM_ARGS=(--platform "${PLATFORM}")
  echo "[INFO] Target platform: ${PLATFORM}"
fi

mkdir -p "${OUT_DIR}/images"

echo "=== 1/3 Building arcsand-api:latest ==="
docker build "${PLATFORM_ARGS[@]}" -f "${ROOT}/Dockerfile.api" -t arcsand-api:latest "${ROOT}"

IMAGES_TO_SAVE=("arcsand-api:latest")
# Templates the one-click installers must find on the target PC (written to install-templates.txt).
BUNDLE_TEMPLATES=()

build_template() {
  local name="$1"
  local dir="$2"
  echo "=== Building ${name}:latest ==="
  docker build "${PLATFORM_ARGS[@]}" \
    -f "${dir}/Dockerfile" \
    -t "${name}:latest" \
    "${dir}"
  IMAGES_TO_SAVE+=("${name}:latest")
  BUNDLE_TEMPLATES+=("${name#arcsand-}")
}

case "${TARGET}" in
  general)
    build_template "arcsand-general" "${ROOT}/templates/general"
    ;;
  cyber)
    build_template "arcsand-cyber" "${ROOT}/templates/cyber"
    ;;
  all)
    build_template "arcsand-general" "${ROOT}/templates/general"
    build_template "arcsand-cyber" "${ROOT}/templates/cyber"
    ;;
  *)
    echo "Usage: $0 [general|cyber|all] [output_dir]" >&2
    exit 1
    ;;
esac

echo "=== 2/3 Exporting offline Docker image archives ==="
rm -f "${OUT_DIR}/images/"*.tar "${OUT_DIR}/images/SHA256SUMS.txt"
for img in "${IMAGES_TO_SAVE[@]}"; do
  safe_name="${img%%:*}"
  out_tar="${OUT_DIR}/images/${safe_name}.tar"
  echo "Saving ${img} -> ${out_tar}"
  docker save -o "${out_tar}" "${img}"
done

(
  cd "${OUT_DIR}/images"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum ./*.tar > SHA256SUMS.txt
  elif command -v shasum >/dev/null 2>&1; then
    shasum -a 256 ./*.tar > SHA256SUMS.txt
  fi
)

echo "=== 3/3 Packaging one-click macOS & Windows installers ==="
cp "${ROOT}/docker-compose.offline.yml" "${OUT_DIR}/docker-compose.offline.yml"
cp "${ROOT}/.env.example" "${OUT_DIR}/.env.example"
cp "${ROOT}/LICENSE" "${OUT_DIR}/LICENSE"
cp "${ROOT}/NOTICE" "${OUT_DIR}/NOTICE"
cp "${ROOT}/THIRD-PARTY-LICENSES.md" "${OUT_DIR}/THIRD-PARTY-LICENSES.md"
cp "${ROOT}/installers/install-mac.command" "${OUT_DIR}/install-mac.command"
cp "${ROOT}/installers/stop-mac.command" "${OUT_DIR}/stop-mac.command"
cp "${ROOT}/installers/install-windows.bat" "${OUT_DIR}/install-windows.bat"
cp "${ROOT}/installers/install-windows.ps1" "${OUT_DIR}/install-windows.ps1"
cp "${ROOT}/installers/stop-windows.bat" "${OUT_DIR}/stop-windows.bat"
chmod +x "${OUT_DIR}/install-mac.command" "${OUT_DIR}/stop-mac.command"

# The installers verify that every template listed here is loaded and that /readyz answers 200.
{
  echo "# Sandbox templates shipped in this bundle (one per line)."
  printf '%s\n' "${BUNDLE_TEMPLATES[@]}"
} > "${OUT_DIR}/install-templates.txt"

cat > "${OUT_DIR}/README-OFFLINE.txt" <<'EOF'
ArcSand Offline USB Deployment Bundle
=====================================

Prerequisite on target PC (one-time install):
  - macOS (Mac Studio / MacBook): Docker Desktop or OrbStack
  - Windows 10 / 11 Officer PC:   Docker Desktop (with WSL2 enabled)

How to install (zero internet required):
  1. Copy this entire folder onto the target PC (or run directly from USB).
  2. macOS:   Double-click  install-mac.command
     Windows: Double-click  install-windows.bat
  3. Wait for "ArcSand is RUNNING and READY" (API at http://127.0.0.1:8085).
     The installer loads the image archives, checks that the sandbox template
     images listed in install-templates.txt are present, and requires
     http://127.0.0.1:8085/readyz to answer 200 before it reports success.
  4. Generated management API token is stored in the local .env file.

How to stop:
  - macOS:   Double-click  stop-mac.command
  - Windows: Double-click  stop-windows.bat
EOF

echo ""
echo "[OK] Offline USB bundle created at: ${OUT_DIR}"
ls -lh "${OUT_DIR}/images"
