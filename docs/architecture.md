# ArcSand Architecture

ArcSand separates the lifetimes of a **sandbox**, a **lifecycle operation**, and a **command session**, ensuring that long-lived agent workspaces remain predictable, durable, and safe to retry.

## Core Concepts

| Concept | Prefix | Responsibility |
| --- | --- | --- |
| Template | `arcsand-*:latest` | Immutable starting filesystem, environment defaults, and resource specification (`template.toml` + `Dockerfile`). |
| Sandbox | `sbx_` | Isolated runtime with private writable `/workspace`, `/tmp`, and `/home/user` plus its own lifecycle state. |
| Operation | `op_` | Durable asynchronous record tracking `create`, `pause`, `suspend`, `wake`, or `delete` until terminal state. |
| Command Session | `proc_` | One command invocation inside a running sandbox. Creating a session registers it; attaching to its SSE stream starts execution. |

## Lifecycle State Machine

| State | Execution | Retained State | Valid Next Actions |
| --- | --- | --- | --- |
| `creating` | Provisioning | Metadata and desired resources | Wait for create operation |
| `running` | Active commands and file I/O | Live workspace and resident processes | Run commands, file ops, `:pause`, `:suspend`, `DELETE` |
| `paused` | Frozen (`SIGSTOP` / `docker pause`) | Resident memory and workspace | `:wake`, `:suspend`, `DELETE` |
| `suspended` | Stopped | Compressed snapshot archive / committed image; active compute released | `:wake`, `DELETE` |
| `deleted` | None | Removed from storage and backend | Create a new sandbox |

By default, idle running sandboxes automatically suspend after 6 hours (`ARCSAND_DEFAULT_IDLE_SUSPEND_SECS=21600`) without losing workspace files.

## Security and Isolation Boundaries

1. **Separate Tokens:** Management endpoints require the operator `ARCSAND_API_TOKEN` bearer token. SSE command streams require a short-lived HMAC-SHA256 attachment token (`att_...`) bound to a single `session_id`; management tokens are rejected on stream routes.
2. **Air-Gapped by Default:** Outbound network access is disabled by default (`ARCSAND_ALLOW_NETWORK=0` -> `--unshare-net` on Bubblewrap, `--network=none` on Docker).
3. **Filesystem Isolation:**
   - **Bubblewrap (`bwrap`):** Private PID, IPC, UTS, and network namespaces, read-only system directories, `--clearenv` with explicit allowlist, and private per-sandbox `/workspace`, `/tmp`, and `/home/user`.
   - **Docker:** `--cap-drop=ALL`, `--security-opt=no-new-privileges:true`, `--pids-limit=256`, CPU and memory limits, and non-root `user`.
4. **Path Traversal Protection:** File API operations resolve real paths strictly within `/workspace`, `/tmp`, and `/home/user` and reject any escape attempt with HTTP `403`.
5. **Durable State:** All sandboxes, operations, sessions, and 24-hour idempotency records persist in SQLite WAL mode (`ARCSAND_DATA_DIR/arcsand.sqlite3`).
