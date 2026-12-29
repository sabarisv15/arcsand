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

By default, idle running sandboxes automatically suspend after 6 hours (`ARCSAND_DEFAULT_IDLE_SUSPEND_SECS=21600`) without losing workspace files. The idle reconciler walks every page of the sandbox store on each sweep, isolates per-sandbox failures, and keeps running after a failed sweep.

## Liveness and Readiness

| Endpoint | Meaning |
| --- | --- |
| `GET /healthz` | The API process is serving requests. Always `200` while the process is up. |
| `GET /readyz` | The active backend can start a sandbox now. `200` with `{"ready": true, ...}` or `503` with `reasons`. Bubblewrap: `bwrap` executes a real probe with the required namespaces. Docker: the daemon answers `docker version` and at least one template image is loaded. Results are cached for 10 seconds. |

## Security and Isolation Boundaries

1. **Separate Tokens:** Management endpoints require the operator `ARCSAND_API_TOKEN` bearer token. SSE command streams require a short-lived HMAC-SHA256 attachment token (`att_...`) bound to a single `session_id`; management tokens are rejected on stream routes.
2. **Air-Gapped by Default:** Outbound network access is disabled by default (`ARCSAND_ALLOW_NETWORK=0` -> `--unshare-net` on Bubblewrap, `--network=none` on Docker).
3. **Filesystem Isolation:**
   - **Bubblewrap (`bwrap`):** Private PID, IPC, UTS, and network namespaces, `--clearenv` with explicit allowlist, and private per-sandbox `/workspace`, `/tmp`, and `/home/user`. Only the OS runtime directories (`/usr`, `/bin`, `/sbin`, `/lib*`) and an allowlist of `/etc` files are bound read-only; `/etc/shadow`, `/opt`, `/root`, `/var` and the host account database are not visible (`/etc/passwd` and `/etc/group` are synthesized per sandbox). Extra read-only directories need `ARCSAND_BWRAP_RO_BINDS`. The backend **fails closed**: if a required namespace is unavailable it refuses to start sandboxes unless `ARCSAND_ALLOW_DEGRADED_BWRAP=1`.
   - **Docker:** `--pull=never`, `--init`, `--cap-drop=ALL`, `--security-opt=no-new-privileges:true`, `--pids-limit=256`, CPU and memory limits, `--workdir /workspace`, and the template's non-root `user`. Signals and timeouts are delivered to the workload inside the container (the PID of each command is recorded in the container and `kill` is run there), not to the local `docker exec` client.
4. **Template Allowlist:** `template` must resolve to a template discovered in the templates directory. Unknown names and arbitrary image references are rejected with `400` before any backend call.
5. **Default-Deny Host Mounts:** Caller-supplied mounts are rejected with `403` unless the source resolves (after symlink resolution) inside `ARCSAND_ALLOWED_MOUNT_ROOTS`; read-write mounts additionally need `ARCSAND_ALLOW_RW_MOUNTS=1`.
6. **No Implicit Credentials:** Only model endpoint URLs are exported into sandboxes. The VLM API key is exported only with `ARCSAND_FORWARD_VLM_KEY=1`; management tokens are never exported.
7. **Path Traversal Protection:** File API operations resolve real paths strictly within `/workspace`, `/tmp`, and `/home/user` and reject any escape attempt with HTTP `403`.
8. **Non-Root Control Plane:** The `arcsand-api` image runs as uid 10001 and reaches the Docker socket through a supplementary group (`DOCKER_SOCKET_GID`). Access to the Docker socket is still equivalent to control of the Docker daemon, so the API must stay bound to loopback or a trusted network.
9. **Durable State:** All sandboxes, operations, sessions, and 24-hour idempotency records persist in SQLite WAL mode (`ARCSAND_DATA_DIR/arcsand.sqlite3`).
