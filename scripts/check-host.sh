#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export PYTHONPATH="${ROOT_DIR}/src${PYTHONPATH:+:$PYTHONPATH}"

echo "=== ArcSand Host Readiness Check ==="
python3 -m arcsand.cli check

echo "=== Local OCR & Vision Endpoints (Optional) ==="
# ARCSAND_* names are authoritative; the former CYBERARC_* names are read as a fallback.
PADDLE_URL="${ARCSAND_OCR_SERVICE_URL:-${CYBERARC_PADDLEOCRVL_SERVICE_URL:-http://127.0.0.1:8119}}"
VLM_URL="${ARCSAND_VLM_FALLBACK_URL:-${CYBERARC_VLM_FALLBACK_URL:-http://127.0.0.1:8080/v1}}"
curl -fsS --max-time 2 "${PADDLE_URL}/health" >/dev/null 2>&1 \
  && echo "PaddleOCR-VL-1.8 (${PADDLE_URL}): reachable" \
  || echo "PaddleOCR-VL-1.8 (${PADDLE_URL}): not running (start via serve-local-models.sh)"
curl -fsS --max-time 2 "${VLM_URL}/models" >/dev/null 2>&1 \
  && echo "Muse Glimmer 1.5 (${VLM_URL}): reachable" \
  || echo "Muse Glimmer 1.5 (${VLM_URL}): not running (start via serve-local-models.sh)"
