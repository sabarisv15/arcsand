"""Durable SQLite WAL state store for sandboxes, operations, sessions, and idempotency keys."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .config import IDEMPOTENCY_TTL_SECS


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def request_fingerprint(method: str, path: str, body: Any) -> str:
    canonical = json.dumps(
        {"method": method.upper(), "path": path, "body": body},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


class StateStore:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sandboxes (
                    sandbox_id TEXT PRIMARY KEY,
                    template TEXT NOT NULL,
                    template_digest TEXT NOT NULL,
                    runtime TEXT NOT NULL,
                    state TEXT NOT NULL,
                    name TEXT,
                    metadata_json TEXT NOT NULL,
                    env_json TEXT NOT NULL,
                    mounts_json TEXT NOT NULL DEFAULT '[]',
                    resources_json TEXT NOT NULL,
                    idle_timeout_secs INTEGER NOT NULL,
                    backend_ref TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_activity_ts REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS operations (
                    operation_id TEXT PRIMARY KEY,
                    sandbox_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    state TEXT NOT NULL,
                    error_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS command_sessions (
                    session_id TEXT PRIMARY KEY,
                    process_id TEXT NOT NULL,
                    sandbox_id TEXT NOT NULL,
                    command_json TEXT NOT NULL,
                    cwd TEXT,
                    env_json TEXT NOT NULL,
                    timeout_secs INTEGER,
                    state TEXT NOT NULL,
                    exit_code INTEGER,
                    exit_status TEXT,
                    output_truncated INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    exited_at TEXT,
                    exited_ts REAL
                );

                CREATE TABLE IF NOT EXISTS idempotency_keys (
                    key TEXT PRIMARY KEY,
                    fingerprint TEXT NOT NULL,
                    status_code INTEGER NOT NULL,
                    response_json TEXT NOT NULL,
                    created_ts REAL NOT NULL
                );
                """
            )
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(sandboxes)").fetchall()}
            if "mounts_json" not in cols:
                self._conn.execute("ALTER TABLE sandboxes ADD COLUMN mounts_json TEXT NOT NULL DEFAULT '[]'")
            self._conn.commit()

    # ── Idempotency ──────────────────────────────────────────────────────────

    def get_idempotency(self, key: str, fingerprint: str) -> tuple[str, int | None, dict[str, Any] | None]:
        """Returns ('miss', None, None) | ('hit', status, body) | ('conflict', None, None)."""
        now = time.time()
        with self._lock:
            row = self._conn.execute(
                "SELECT fingerprint, status_code, response_json, created_ts FROM idempotency_keys WHERE key = ?",
                (key,),
            ).fetchone()
            if row is None:
                return ("miss", None, None)
            if now - float(row["created_ts"]) > IDEMPOTENCY_TTL_SECS:
                self._conn.execute("DELETE FROM idempotency_keys WHERE key = ?", (key,))
                self._conn.commit()
                return ("miss", None, None)
            if row["fingerprint"] != fingerprint:
                return ("conflict", None, None)
            return ("hit", int(row["status_code"]), json.loads(row["response_json"]))

    def save_idempotency(self, key: str, fingerprint: str, status_code: int, response: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO idempotency_keys(key, fingerprint, status_code, response_json, created_ts)
                VALUES (?, ?, ?, ?, ?)
                """,
                (key, fingerprint, status_code, json.dumps(response), time.time()),
            )
            self._conn.commit()

    # ── Sandboxes ────────────────────────────────────────────────────────────

    def create_sandbox(self, record: dict[str, Any]) -> None:
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO sandboxes(
                    sandbox_id, template, template_digest, runtime, state, name,
                    metadata_json, env_json, mounts_json, resources_json, idle_timeout_secs,
                    backend_ref, created_at, updated_at, last_activity_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record["sandbox_id"],
                    record["template"],
                    record["template_digest"],
                    record["runtime"],
                    record["state"],
                    record.get("name"),
                    json.dumps(record.get("metadata", {})),
                    json.dumps(record.get("env", {})),
                    json.dumps(record.get("mounts", [])),
                    json.dumps(record.get("resources", {})),
                    int(record["idle_timeout_secs"]),
                    record.get("backend_ref"),
                    now,
                    now,
                    time.time(),
                ),
            )
            self._conn.commit()

    def _row_to_sandbox(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "sandbox_id": row["sandbox_id"],
            "template": row["template"],
            "template_digest": row["template_digest"],
            "runtime": row["runtime"],
            "state": row["state"],
            "name": row["name"],
            "metadata": json.loads(row["metadata_json"]),
            "env": json.loads(row["env_json"]),
            "mounts": json.loads(row["mounts_json"]) if "mounts_json" in row.keys() and row["mounts_json"] else [],
            "resources": json.loads(row["resources_json"]),
            "idle_timeout_secs": int(row["idle_timeout_secs"]),
            "backend_ref": row["backend_ref"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "last_activity_ts": float(row["last_activity_ts"]),
        }

    def get_sandbox(self, sandbox_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM sandboxes WHERE sandbox_id = ?",
                (sandbox_id,),
            ).fetchone()
            return self._row_to_sandbox(row) if row else None

    def list_sandboxes(self, limit: int = 50, cursor: str | None = None, include_deleted: bool = False) -> tuple[list[dict[str, Any]], str | None]:
        limit = max(1, min(limit, 200))
        with self._lock:
            clauses = []
            params: list[Any] = []
            if not include_deleted:
                clauses.append("state != 'deleted'")
            if cursor:
                clauses.append("sandbox_id > ?")
                params.append(cursor)
            where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            rows = self._conn.execute(
                f"SELECT * FROM sandboxes {where} ORDER BY sandbox_id ASC LIMIT ?",
                (*params, limit + 1),
            ).fetchall()
            has_more = len(rows) > limit
            items = [self._row_to_sandbox(r) for r in rows[:limit]]
            next_cursor = items[-1]["sandbox_id"] if has_more and items else None
            return (items, next_cursor)

    def update_sandbox(self, sandbox_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {"state", "name", "metadata", "idle_timeout_secs", "backend_ref", "last_activity_ts"}
        sets = ["updated_at = ?"]
        params: list[Any] = [_now_iso()]
        for k, v in fields.items():
            if k not in allowed:
                continue
            if k == "metadata":
                sets.append("metadata_json = ?")
                params.append(json.dumps(v))
            else:
                sets.append(f"{k} = ?")
                params.append(v)
        params.append(sandbox_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE sandboxes SET {', '.join(sets)} WHERE sandbox_id = ?",
                params,
            )
            self._conn.commit()
            return self.get_sandbox(sandbox_id)

    def touch_sandbox(self, sandbox_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE sandboxes SET last_activity_ts = ?, updated_at = ? WHERE sandbox_id = ?",
                (time.time(), _now_iso(), sandbox_id),
            )
            self._conn.commit()

    # ── Operations ───────────────────────────────────────────────────────────

    def create_operation(self, operation_id: str, sandbox_id: str, kind: str, state: str = "queued") -> dict[str, Any]:
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO operations(operation_id, sandbox_id, kind, state, error_json, created_at, updated_at)
                VALUES (?, ?, ?, ?, NULL, ?, ?)
                """,
                (operation_id, sandbox_id, kind, state, now, now),
            )
            self._conn.commit()
            return self.get_operation(operation_id)  # type: ignore[return-value]

    def update_operation(self, operation_id: str, state: str, error: dict[str, Any] | None = None) -> dict[str, Any] | None:
        with self._lock:
            self._conn.execute(
                "UPDATE operations SET state = ?, error_json = ?, updated_at = ? WHERE operation_id = ?",
                (state, json.dumps(error) if error is not None else None, _now_iso(), operation_id),
            )
            self._conn.commit()
            return self.get_operation(operation_id)

    def get_operation(self, operation_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM operations WHERE operation_id = ?",
                (operation_id,),
            ).fetchone()
            if row is None:
                return None
            return {
                "operation_id": row["operation_id"],
                "sandbox_id": row["sandbox_id"],
                "kind": row["kind"],
                "state": row["state"],
                "error": json.loads(row["error_json"]) if row["error_json"] else None,
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
            }

    # ── Command Sessions / Processes ─────────────────────────────────────────

    def create_command_session(self, record: dict[str, Any]) -> None:
        now = _now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO command_sessions(
                    session_id, process_id, sandbox_id, command_json, cwd, env_json,
                    timeout_secs, state, exit_code, exit_status, output_truncated,
                    created_at, started_at, exited_at, exited_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, 0, ?, NULL, NULL, NULL)
                """,
                (
                    record["session_id"],
                    record["process_id"],
                    record["sandbox_id"],
                    json.dumps(record["command"]),
                    record.get("cwd"),
                    json.dumps(record.get("env", {})),
                    record.get("timeout_secs"),
                    record.get("state", "created"),
                    now,
                ),
            )
            self._conn.commit()

    def _row_to_session(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "session_id": row["session_id"],
            "process_id": row["process_id"],
            "sandbox_id": row["sandbox_id"],
            "command": json.loads(row["command_json"]),
            "cwd": row["cwd"],
            "env": json.loads(row["env_json"]),
            "timeout_secs": row["timeout_secs"],
            "state": row["state"],
            "exit_code": row["exit_code"],
            "exit_status": row["exit_status"],
            "output_truncated": bool(row["output_truncated"]),
            "created_at": row["created_at"],
            "started_at": row["started_at"],
            "exited_at": row["exited_at"],
            "exited_ts": row["exited_ts"],
        }

    def get_command_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM command_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
            return self._row_to_session(row) if row else None

    def update_command_session(self, session_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {"state", "exit_code", "exit_status", "output_truncated", "started_at", "exited_at", "exited_ts"}
        sets: list[str] = []
        params: list[Any] = []
        for k, v in fields.items():
            if k not in allowed:
                continue
            sets.append(f"{k} = ?")
            params.append(int(v) if k == "output_truncated" else v)
        if not sets:
            return self.get_command_session(session_id)
        params.append(session_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE command_sessions SET {', '.join(sets)} WHERE session_id = ?",
                params,
            )
            self._conn.commit()
            return self.get_command_session(session_id)

    def list_running_processes(self, sandbox_id: str, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 200))
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM command_sessions
                WHERE sandbox_id = ? AND state = 'running'
                ORDER BY created_at DESC LIMIT ?
                """,
                (sandbox_id, limit),
            ).fetchall()
            return [self._row_to_session(r) for r in rows]
