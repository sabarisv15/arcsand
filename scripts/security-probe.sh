#!/usr/bin/env bash
# ==============================================================================
# ArcSand live security probe (Linux / WSL2, Bubblewrap backend).
#
# Starts a real `arcsand serve` process on a loopback port with the shipped defaults and
# attacks it over HTTP with curl:
#   1. /healthz and the real /readyz probe
#   2. arbitrary image as template            -> 400, no sandbox created
#   3. host mount with no allowed roots       -> 403
#   4. commands inside a real sandbox         -> /workspace, no /etc/shadow, no /opt, no host users
#   5. host without network namespaces        -> /readyz 503 and sandbox creation fails closed
#
# Usage: bash scripts/security-probe.sh        (exit code 0 only if every probe passes)
# ==============================================================================
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${ARCSAND_PYTHON:-python3}"
export PYTHONPATH="${ROOT_DIR}/src${PYTHONPATH:+:$PYTHONPATH}"

command -v bwrap >/dev/null 2>&1 || { echo "[SKIP] bubblewrap is not installed; this probe needs the bwrap backend." >&2; exit 2; }
command -v curl >/dev/null 2>&1 || { echo "[FAIL] curl is required" >&2; exit 1; }

WORK="$(mktemp -d "${TMPDIR:-/tmp}/arcsand-probe.XXXXXX")"
SERVER_PID=""
FAILED=0
TOKEN="probe-$("${PYTHON}" -c 'import secrets; print(secrets.token_urlsafe(24))')"

stop_server() {
  if [[ -n "${SERVER_PID}" ]] && kill -0 "${SERVER_PID}" 2>/dev/null; then
    kill "${SERVER_PID}" 2>/dev/null || true
    wait "${SERVER_PID}" 2>/dev/null || true
  fi
  SERVER_PID=""
}
cleanup() { stop_server; rm -rf "${WORK}"; }
trap cleanup EXIT

free_port() { "${PYTHON}" -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])'; }

# start_server NAME [extra PATH prefix]
start_server() {
  local name="$1" path_prefix="${2:-}"
  PORT="$(free_port)"
  BASE="http://127.0.0.1:${PORT}"
  env -i HOME="${HOME}" PATH="${path_prefix:+${path_prefix}:}${PATH}" PYTHONPATH="${PYTHONPATH}" \
    ARCSAND_HOST=127.0.0.1 ARCSAND_PORT="${PORT}" ARCSAND_BACKEND=bwrap \
    ARCSAND_DATA_DIR="${WORK}/${name}-data" ARCSAND_TEMPLATES_DIR="${ROOT_DIR}/templates" \
    ARCSAND_API_TOKEN="${TOKEN}" ARCSAND_TOKEN_SECRET="$(printf 'ab%.0s' $(seq 1 32))" \
    "${PYTHON}" -m arcsand.cli serve >"${WORK}/${name}.log" 2>&1 &
  SERVER_PID=$!
  for _ in $(seq 1 100); do
    if curl -fsS "${BASE}/healthz" >/dev/null 2>&1; then return 0; fi
    kill -0 "${SERVER_PID}" 2>/dev/null || break
    sleep 0.1
  done
  echo "[FAIL] ArcSand server '${name}' did not start:" >&2
  cat "${WORK}/${name}.log" >&2
  exit 1
}

# api METHOD PATH [JSON_BODY] [IDEMPOTENCY_KEY] -> sets CODE and BODY
api() {
  local method="$1" path="$2" body="${3:-}" idem="${4:-}" out
  local args=(-sS -X "${method}" -H "Authorization: Bearer ${TOKEN}" -H "Accept: application/json" -w '\n%{http_code}')
  [[ -n "${body}" ]] && args+=(-H "Content-Type: application/json" --data "${body}")
  [[ -n "${idem}" ]] && args+=(-H "Idempotency-Key: ${idem}")
  out="$(curl "${args[@]}" "${BASE}${path}")"
  CODE="${out##*$'\n'}"
  BODY="${out%$'\n'*}"
}

json() { "${PYTHON}" -c 'import json,sys; d=json.load(sys.stdin); print(eval(sys.argv[1], {"d": d}))' "$1"; }

check() { # DESCRIPTION CONDITION...
  local desc="$1"; shift
  if "$@"; then echo "[PASS] ${desc}"; else echo "[FAIL] ${desc}"; FAILED=1; fi
}

wait_operation() { # OP_ID -> prints final state
  local op="$1" state=""
  for _ in $(seq 1 200); do
    api GET "/v1/operations/${op}"
    state="$(printf '%s' "${BODY}" | json 'd["state"]')"
    case "${state}" in succeeded|failed|canceled|expired) break ;; esac
    sleep 0.05
  done
  printf '%s' "${state}"
}

# run_in_sandbox SANDBOX_ID SHELL_SNIPPET -> sets EXIT_CODE and OUTPUT (single-shot SSE)
run_in_sandbox() {
  local sbx="$1" snippet="$2" payload events
  payload="$("${PYTHON}" -c 'import json,sys; print(json.dumps({"command": ["/bin/sh", "-c", sys.argv[1]], "timeout": "20s"}))' "${snippet}")"
  events="$(curl -sS -N -X POST "${BASE}/v1/sandboxes/${sbx}/commands" \
    -H "Authorization: Bearer ${TOKEN}" -H "Accept: text/event-stream" -H "Content-Type: application/json" \
    -H "Idempotency-Key: probe-cmd-$(date +%s%N)" --data "${payload}")"
  OUTPUT="$(printf '%s\n' "${events}" | "${PYTHON}" -c '
import base64, json, sys
out = b""
code = None
for line in sys.stdin:
    if line.startswith("data:"):
        ev = json.loads(line[5:])
        if ev.get("type") in ("stdout", "stderr"):
            out += base64.b64decode(ev["data_base64"])
        elif ev.get("type") == "process_exited":
            code = ev.get("exit_code")
print("no-exit-event" if code is None else code)
sys.stdout.write(out.decode("utf-8", "replace"))')"
  EXIT_CODE="${OUTPUT%%$'\n'*}"
  OUTPUT="${OUTPUT#*$'\n'}"
  if [[ "${EXIT_CODE}" == "no-exit-event" ]]; then
    echo "[FAIL] command did not run in the sandbox: ${events}"
    FAILED=1
  fi
}

echo "=== ArcSand live security probe (bwrap $(bwrap --version 2>/dev/null | awk '{print $2}')) ==="

# ── Server 1: shipped defaults ─────────────────────────────────────────────────
start_server default
echo "--- server with default policy at ${BASE}"

api GET /healthz
echo "GET /healthz -> ${CODE} ${BODY}"
check "healthz answers 200" [ "${CODE}" = "200" ]

api GET /readyz
echo "GET /readyz -> ${CODE} ${BODY}"
check "readyz answers 200 after a real bwrap probe" [ "${CODE}" = "200" ]
check "readyz reports bwrap_executes=true and no missing isolation" \
  [ "$(printf '%s' "${BODY}" | json 'd["ready"] and d["checks"]["bwrap_executes"] and d["checks"]["missing_isolation"] == []')" = "True" ]

api POST /v1/sandboxes '{"template":"evil.example/whatever:latest"}' probe-evil-template
echo "POST /v1/sandboxes template=evil.example/whatever:latest -> ${CODE} ${BODY}"
check "arbitrary image as template is rejected with 400" [ "${CODE}" = "400" ]

api POST /v1/sandboxes '{"template":"arcsand-general:latest","mounts":[{"source":"/home/user","target":"/mnt/host","read_only":true}]}' probe-host-mount
echo "POST /v1/sandboxes mounts=/home/user -> ${CODE} ${BODY}"
check "host mount is denied by default with 403" [ "${CODE}" = "403" ]

api POST /v1/sandboxes '{"template":"arcsand-general:latest","mounts":[{"source":"/","target":"/mnt/root","read_only":true}]}' probe-root-mount
check "mounting / is denied with 403" [ "${CODE}" = "403" ]

api GET /v1/sandboxes
check "the rejected requests created no sandbox" [ "$(printf '%s' "${BODY}" | json 'len(d["data"])')" = "0" ]

api POST /v1/sandboxes '{"template":"arcsand-general"}' probe-good-sandbox
echo "POST /v1/sandboxes template=arcsand-general -> ${CODE} ${BODY}"
check "known template is accepted (202) and canonicalised" \
  [ "${CODE}" = "202" -a "$(printf '%s' "${BODY}" | json 'd["template"]')" = "arcsand-general:latest" ]
SBX="$(printf '%s' "${BODY}" | json 'd["sandbox_id"]')"
OP="$(printf '%s' "${BODY}" | json 'd["operation_id"]')"
check "sandbox creation succeeds" [ "$(wait_operation "${OP}")" = "succeeded" ]

run_in_sandbox "${SBX}" 'pwd'
echo "sandbox: pwd -> exit ${EXIT_CODE}: ${OUTPUT}"
check "commands start in /workspace" [ "${OUTPUT}" = "/workspace" ]

run_in_sandbox "${SBX}" 'cat /etc/shadow'
echo "sandbox: cat /etc/shadow -> exit ${EXIT_CODE}: ${OUTPUT}"
check "/etc/shadow is not readable inside the sandbox" [ "${EXIT_CODE}" = "1" ]

run_in_sandbox "${SBX}" 'for p in /etc/shadow /etc/sudoers /opt /root /var /srv; do [ -e "$p" ] && echo "VISIBLE $p"; done; echo done'
echo "sandbox: host paths -> ${OUTPUT}"
check "/etc/shadow, /etc/sudoers, /opt, /root, /var and /srv do not exist in the sandbox" [ "${OUTPUT}" = "done" ]

run_in_sandbox "${SBX}" 'cut -d: -f1 /etc/passwd | tr "\n" " "'
echo "sandbox: /etc/passwd users -> ${OUTPUT}"
check "the account database is synthesized (root user nobody only)" [ "${OUTPUT}" = "root user nobody " ]

run_in_sandbox "${SBX}" 'env | grep -c -E "FALLBACK_KEY|ARCSAND_API_TOKEN|ARCSAND_TOKEN_SECRET" || true'
echo "sandbox: credential variables in env -> ${OUTPUT}"
check "no API token, signing secret or VLM key is exported into the sandbox" [ "${OUTPUT}" = "0" ]

run_in_sandbox "${SBX}" 'touch /usr/probe 2>/dev/null; echo "rc=$?"'
echo "sandbox: touch /usr/probe -> ${OUTPUT}"
check "the OS runtime is read-only" [ "${OUTPUT}" = "rc=1" ]

api DELETE "/v1/sandboxes/${SBX}" "" probe-delete
stop_server

# ── Server 2: host whose bwrap cannot create a network namespace ────────────────
mkdir -p "${WORK}/nonet-bin"
REAL_BWRAP="$(command -v bwrap)"
cat > "${WORK}/nonet-bin/bwrap" <<WRAP
#!/bin/sh
# Simulates a host without unprivileged network namespaces.
for arg in "\$@"; do
  if [ "\$arg" = "--unshare-net" ]; then
    echo "bwrap: Creating new namespace failed: Operation not permitted" >&2
    exit 1
  fi
done
exec "${REAL_BWRAP}" "\$@"
WRAP
chmod +x "${WORK}/nonet-bin/bwrap"

start_server nonet "${WORK}/nonet-bin"
echo "--- server on a host without network namespaces at ${BASE}"

api GET /healthz
check "healthz still answers 200 (process is alive)" [ "${CODE}" = "200" ]

api GET /readyz
echo "GET /readyz -> ${CODE} ${BODY}"
check "readyz answers 503 when isolation is incomplete" [ "${CODE}" = "503" ]
check "readyz names the missing namespace" \
  [ "$(printf '%s' "${BODY}" | json 'd["checks"]["missing_isolation"]')" = "['net']" ]

api POST /v1/sandboxes '{"template":"arcsand-general:latest"}' probe-failclosed
OP="$(printf '%s' "${BODY}" | json 'd["operation_id"]')"
STATE="$(wait_operation "${OP}")"
api GET "/v1/operations/${OP}"
echo "create operation -> ${BODY}"
check "sandbox creation fails closed instead of running without isolation" [ "${STATE}" = "failed" ]
stop_server

if [[ "${FAILED}" -ne 0 ]]; then
  echo "=== ArcSand live security probe FAILED ==="
  exit 1
fi
echo "=== ArcSand live security probe passed ==="
