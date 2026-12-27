# ArcSand

**ArcSand** is a standalone, production-ready sandbox platform built for ArcNave and Cyber-Arc. It provides isolated per-session execution environments over a clean HTTP and Server-Sent Events (SSE) API, supporting native Linux/WSL2 Bubblewrap isolation and hardened Docker containers across macOS (including Apple Silicon Mac Studio), Windows Docker Desktop, and Linux servers.

## How ArcSand Works

A **template** defines the starting environment (`arcsand-general:latest` or `arcsand-cyber:latest`). A **sandbox** (`sbx_...`) is an isolated instance with its own writable workspace, private `/tmp`, and lifecycle. Lifecycle changes are asynchronous and tracked by **operations** (`op_...`). Command output is delivered over a live **SSE event stream** authorized by a separate short-lived session attachment token.

```text
Application / Arc Harness
    |
    +-- POST /v1/sandboxes ---------------------> Poll /v1/operations/{op_id}
    |                                             Wait for state: "running"
    |
    +-- POST /v1/sandboxes/{id}/commands -------> Returns proc_... + attach token
    |                                             GET /v1/sessions/{id}/events (SSE)
    |
    +-- POST /v1/sandboxes/{id}/files:* --------> Atomic jailed file I/O
    |
    +-- :pause / :suspend / :wake --------------> Snapshot and restore state
    |
    +-- DELETE /v1/sandboxes/{id} --------------> Teardown and cleanup
```

## Pinned Production Baseline (December 2026)

| Component | Version / Configuration |
| --- | --- |
| Guest OS | Ubuntu 26.04 |
| Runtime Harness | Arc Harness v2.6.7 |
| Python / Node.js | Python 3.12–3.14 / Node.js v20.20.2 |
| Tier-1 Digital PDF | PyMuPDF 2.3, pymupdf-layout 2.3, pdfplumber 0.11.11, pypdf 7.4.2 |
| Tier-2 OCR (Sole Default) | PaddleOCR 3.8.0 (PaddleOCR-VL-1.8 at `http://127.0.0.1:8119`) |
| Tier-3 Vision Fallback | Muse Glimmer 1.5 (`http://127.0.0.1:8080/v1`) |
| Cyber Database (`arcsand-cyber`) | Local loopback PostgreSQL, psycopg 3.3.11, bcrypt 5.1.0 |
| Isolation Backends | Bubblewrap (`bwrap`) on Linux/WSL2; hardened Docker (`cap-drop=ALL`, `no-new-privileges`, `network=none`) everywhere |

## Quickstart

### macOS & Windows (One-Click Installer)

- **macOS (Mac Studio / MacBook):** Double-click `installers/install-mac.command`
- **Windows 10 / 11:** Double-click `installers/install-windows.bat`
- **Offline USB Bundle:** Run `bash scripts/export-offline-bundle.sh cyber` on a builder machine, copy `dist/arcsand-offline-bundle/` to USB, and double-click the installer on any air-gapped Mac or Windows PC (zero internet required).

### Linux / WSL2 (Native Zero-Docker Bubblewrap)

1. Verify host readiness:

```bash
bash scripts/check-host.sh
```

2. Start the ArcSand API server:

```bash
cp .env.example .env
export ARCSAND_API_TOKEN="$(openssl rand -base64 32)"
export ARCSAND_TOKEN_SECRET="$(openssl rand -hex 32)"
bash scripts/run-server.sh
```

3. Run the first-sandbox walkthrough:

```bash
export ARCSAND_API_URL="http://127.0.0.1:8085"
python3 examples/first_sandbox.py
```

## Documentation

| Document | Contents |
| --- | --- |
| [Installation Guide](docs/installation.md) | One-click macOS/Windows install, offline USB bundle deployment, and native Linux setup |
| [Architecture](docs/architecture.md) | Separate lifetimes, state machine, isolation boundaries, and backend comparison |
| [API Reference](docs/api-reference.md) | Endpoints, limits, idempotency, token separation, and SSE event schema |
| [Templates](docs/templates.md) | `arcsand-general` and `arcsand-cyber` package matrices and air-gapped build guide |
| [Third-Party Licenses](THIRD-PARTY-LICENSES.md) | Complete open-source license and upstream attribution table |

## Repository Layout

```text
src/arcsand/       FastAPI v1 control & SSE server, SQLite WAL store, auth, Bubblewrap & Docker backends
installers/        One-click macOS (.command) and Windows (.bat/.ps1) installers and stoppers
sdk/python/        Zero-dependency Python client SDK
sdk/ts/            Zero-dependency TypeScript/Node 20+ client SDK for Arc Harness plugins
templates/         Ubuntu 26.04 Dockerfiles, template.toml manifests, and pinned requirements
scripts/           Host check, template builder, offline USB bundle exporter, and server launcher
examples/          End-to-end walkthrough script
tests/             Live end-to-end test suite
```

## License

Apache License, Version 2.0. See [LICENSE](LICENSE) and [THIRD-PARTY-LICENSES.md](THIRD-PARTY-LICENSES.md).
