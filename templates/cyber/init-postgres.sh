#!/usr/bin/env bash
set -euo pipefail

# Initialize a dedicated loopback-only local PostgreSQL cluster inside arcsand-cyber.
# Binds strictly to 127.0.0.1 and a private socket directory for offline Cyber-Arc workloads.

PG_HOST="${CYBERARC_PG_HOST:-127.0.0.1}"
PG_PORT="${CYBERARC_PG_PORT:-5432}"
PG_DB="${CYBERARC_PG_DB:-cyberarc}"
PG_DATA="${CYBERARC_PG_DATA_DIR:-/home/user/.local/share/cyberarc/pgdata}"
PG_SOCK="${CYBERARC_PG_SOCKET_DIR:-/home/user/.local/share/cyberarc/pgrun}"

PG_BIN="$(find /usr/lib/postgresql -maxdepth 2 -type d -name bin 2>/dev/null | sort -V | tail -n 1 || true)"
if [ -z "${PG_BIN}" ] || [ ! -x "${PG_BIN}/initdb" ]; then
  echo "[ERROR] PostgreSQL binaries not found under /usr/lib/postgresql/*/bin" >&2
  exit 1
fi

mkdir -p "${PG_DATA}" "${PG_SOCK}"
chmod 700 "${PG_DATA}" "${PG_SOCK}"

if [ ! -f "${PG_DATA}/PG_VERSION" ]; then
  "${PG_BIN}/initdb" -D "${PG_DATA}" --encoding=UTF8 --locale=C.UTF-8 --auth=trust >/dev/null
  cat >> "${PG_DATA}/postgresql.conf" <<EOF
listen_addresses = '${PG_HOST}'
port = ${PG_PORT}
unix_socket_directories = '${PG_SOCK}'
logging_collector = off
EOF
  cat > "${PG_DATA}/pg_hba.conf" <<'EOF'
local   all             all                                     trust
host    all             all             127.0.0.1/32            trust
host    all             all             ::1/128                 trust
EOF
fi

if ! "${PG_BIN}/pg_ctl" -D "${PG_DATA}" status >/dev/null 2>&1; then
  "${PG_BIN}/pg_ctl" -D "${PG_DATA}" -l "${PG_SOCK}/postgres.log" start >/dev/null
fi

if ! "${PG_BIN}/psql" -h "${PG_SOCK}" -p "${PG_PORT}" -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='${PG_DB}'" | grep -q 1; then
  "${PG_BIN}/createdb" -h "${PG_SOCK}" -p "${PG_PORT}" "${PG_DB}"
fi

if [ "${1:-}" = "--init-only" ]; then
  "${PG_BIN}/pg_ctl" -D "${PG_DATA}" -m fast stop >/dev/null
fi

echo "[OK] Local loopback PostgreSQL cluster ready (${PG_HOST}:${PG_PORT}/${PG_DB})"
