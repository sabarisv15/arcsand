# ArcSand v1 API Reference

All management endpoints require `Authorization: Bearer <ARCSAND_API_TOKEN>`. Command event streams require `Authorization: Bearer <attach_token>` returned by command creation.

## Endpoints

| Method & Path | Auth | Idempotency-Key | Purpose |
| --- | --- | --- | --- |
| `GET /healthz` (or `/v1/health`) | None | No | Liveness check and active backend name |
| `GET /readyz` (or `/v1/ready`) | None | No | Real readiness probe: `200` when the backend can start sandboxes, `503` with `reasons` otherwise (see below) |
| `POST /auth/v1/sessions` | Password | No | Optional admin login returning management bearer token |
| `GET /v1/templates` | Management | No | List available templates and SHA-256 digests |
| `POST /v1/sandboxes` | Management | Required | Create a sandbox asynchronously (`202`, returns `sbx_...` + `op_...`) |
| `GET /v1/sandboxes` | Management | No | List active sandboxes with `limit` and `cursor` pagination |
| `GET /v1/sandboxes/{id}` | Management | No | Inspect sandbox state, resolved digest, and metadata |
| `PATCH /v1/sandboxes/{id}` | Management | No | Update `name`, `metadata`, or `idle_timeout` |
| `POST /v1/sandboxes/{id}:pause` | Management | Required | Pause execution while retaining resident state (`202`) |
| `POST /v1/sandboxes/{id}:suspend` | Management | Required | Snapshot workspace and release active resources (`202`) |
| `POST /v1/sandboxes/{id}:wake` | Management | Required | Resume a paused sandbox or restore a suspended snapshot (`202`) |
| `DELETE /v1/sandboxes/{id}` | Management | Required | Stop processes and delete sandbox + snapshots (`202`) |
| `GET /v1/operations/{op_id}` | Management | No | Poll lifecycle operation (`queued`, `running`, `succeeded`, `failed`) |
| `POST /v1/sandboxes/{id}/commands` | Management | Required | Create command session (`201`); supports `Accept: text/event-stream` for single-shot create+attach |
| `GET /v1/sessions/{sid}/events` | Attach Token | No | Attach to start process and stream live SSE events (`Last-Event-ID` supported) |
| `GET /v1/sandboxes/{id}/processes` | Management | No | List currently running processes |
| `GET /v1/sandboxes/{id}/processes/{pid}` | Management | No | Inspect running or recently exited process (15-minute retention) |
| `POST /v1/sandboxes/{id}/processes/{pid}:signal` | Management | No | Send `SIGTERM`, `SIGKILL`, `SIGINT`, or `SIGHUP` |
| `POST /v1/sandboxes/{id}/processes/{pid}:kill` | Management | No | Send `SIGKILL` to a running process |
| `POST /v1/sandboxes/{id}/files:write` | Management | Required | Atomically write base64 content inside sandbox |
| `POST /v1/sandboxes/{id}/files:read` | Management | No | Read file bytes as base64 |
| `POST /v1/sandboxes/{id}/files:list` | Management | No | List directory entries |
| `POST /v1/sandboxes/{id}/files:mkdir` | Management | Required | Create directory inside sandbox |
| `POST /v1/sandboxes/{id}/files:remove` | Management | Required | Delete file or directory inside sandbox |

## Request Limits

Requests violating these bounds fail immediately with `400 invalid_request`:

| Field | Limit |
| --- | --- |
| `name` | Up to 256 UTF-8 bytes, no NUL |
| `metadata` | Up to 64 entries; keys <= 128 bytes; values <= 1024 bytes; 16 KiB total |
| `env` | Up to 256 entries; keys <= 128 bytes; values <= 8192 bytes; 64 KiB total |
| `template` | Must be a discovered template: its name (`arcsand-general`), reference (`arcsand-general:latest`) or digest. Anything else returns `400 invalid_request`. The response always carries the canonical reference. |
| `runtime` | Omit, `auto`, or the server's active backend. A different backend returns `400 invalid_request`. |
| `mounts` | Up to 8 entries; absolute host `source` directory and sandbox `target`. **Denied by default:** `403 forbidden` unless the source is inside `ARCSAND_ALLOWED_MOUNT_ROOTS`. Read-only enforced unless `ARCSAND_ALLOW_RW_MOUNTS=1`. |
| `cwd` (commands) | Defaults to `/workspace`; must be inside `/workspace`, `/tmp`, `/home/user` or a mount target. |
| `resources.vcpu` | 1 to 32 |
| `resources.memory_mib` | 512 to 65536 |
| `resources.disk_mib` | 1 to 131072 |
| `Idempotency-Key` | 1 to 1024 printable ASCII characters or tabs |

## Readiness Response

```json
{
  "ready": false,
  "backend": "docker",
  "templates": ["arcsand-cyber:latest", "arcsand-general:latest"],
  "checks": {
    "daemon_reachable": true,
    "server_version": "27.3.1",
    "template_images_available": [],
    "template_images_missing": ["arcsand-cyber:latest", "arcsand-general:latest"],
    "state_store": true
  },
  "reasons": ["no ArcSand template image is loaded (...); run scripts/build-templates.sh or load the offline bundle"]
}
```

With the Bubblewrap backend `checks` contains `bwrap_executes`, `namespaces`, `missing_isolation`, `degraded_allowed` and `network_allowed`.

## Idempotency and Conflict Semantics

- Reusing an `Idempotency-Key` with the exact same method, path, and body within 24 hours returns the original response (command replays mint a fresh attachment token).
- Reusing an `Idempotency-Key` with a different payload returns `409 idempotency_conflict`.
- Issuing commands or file operations against a `paused` or `suspended` sandbox returns `409 conflict` with details pointing to `POST /v1/sandboxes/{id}:wake`.

## SSE Command Event Format

Each SSE frame carries an `id` sequence number and JSON `data`:

```text
id: 1
data: {"type":"stdout","data_base64":"SGVsbG8gZnJvbSBBcmNTYW5kCg=="}

id: 2
data: {"type":"process_exited","exit_code":0,"exit_status":"completed","output_truncated":false}
```

Reconnect with `Last-Event-ID: <seq>` to resume from the retained event ring buffer without duplicating output.
