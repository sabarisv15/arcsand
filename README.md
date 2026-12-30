<p align="center">
  <picture>
    <source srcset=".github/assets/logo-dark.png" media="(prefers-color-scheme: dark)">
    <source srcset=".github/assets/logo-light.png" media="(prefers-color-scheme: light)">
    <img src=".github/assets/logo-light.png" alt="arcnave: ArcSand" width="420">
  </picture>
</p>

<p align="center">
  Production-ready, model-agnostic isolated sandbox platform with HTTP + SSE API for AI agents.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache 2.0" src="https://img.shields.io/badge/License-Apache%202.0-184785?style=flat-square" /></a>
  <img alt="Backends: Bubblewrap &amp; Docker" src="https://img.shields.io/badge/Backends-Bubblewrap%20%7C%20Docker-0D9488?style=flat-square" />
  <img alt="OS: macOS, Windows, Linux" src="https://img.shields.io/badge/Platforms-macOS%20%7C%20Windows%20%7C%20Linux-0F172A?style=flat-square" />
</p>

<p align="center">
  <a href="#how-it-works">How it works</a> ·
  <a href="#installation">Installation</a> ·
  <a href="#skills-mounting-and-model-endpoints">Skills &amp; Models</a> ·
  <a href="#documentation">Documentation</a> ·
  <a href="#repository-layout">Layout</a>
</p>

---

**ArcSand** is a standalone, production-ready sandbox platform for running AI agent commands, document pipelines, and untrusted workloads in isolated per-session environments. Applications use its HTTP and Server-Sent Events (SSE) API to create Linux environments from versioned templates, mount read-only skills, execute commands, stream live output, and manage full sandbox lifecycles.

Use ArcSand when your AI application or agent harness needs strict execution isolation across **Linux / WSL2** (native zero-Docker Bubblewrap) or **macOS & Windows** (hardened offline-capable Docker containers) — completely independent of which LLM or Vision LLM provider you run.

## How it works

A **template** (`arcsand-general:latest` or `arcsand-cyber:latest`) defines the starting Ubuntu 26.04 environment. A **sandbox** (`sbx_...`) is an isolated instance with its own writable workspace, private `/tmp`, optional read-only host mounts, and independent lifecycle. Lifecycle transitions are asynchronous and tracked by **operations** (`op_...`). Command output streams over a separate **SSE connection** authorized by a short-lived session attachment token.

```text
Your Application / Arc Harness
    |
    +-- POST /v1/sandboxes ---------------------> Poll GET /v1/operations/{op_id}
    |   (template, resources, read-only mounts)   Wait for state: "running"
    |
    +-- POST /v1/sandboxes/{id}/commands -------> Returns proc_... + short-lived attach token
    |                                             GET /v1/sessions/{id}/events (SSE stream)
    |
    +-- POST /v1/sandboxes/{id}/files:* --------> Atomic, path-jailed file I/O
    |
    +-- :pause / :suspend / :wake --------------> Snapshot and restore sandbox state
    |
    +-- DELETE /v1/sandboxes/{id} --------------> Full teardown and cleanup
```

## Installation

### macOS & Windows (One-Click Installer)

| Platform | Installer | Stop Server |
| --- | --- | --- |
| macOS (Apple Silicon / Intel) | Double-click `installers/install-mac.command` | `installers/stop-mac.command` |
| Windows 10 / 11 | Double-click `installers/install-windows.bat` | `installers/stop-windows.bat` |
| Air-Gapped USB Bundle | Run `bash scripts/export-offline-bundle.sh cyber` on a builder PC, copy `dist/arcsand-offline-bundle/` to USB, and run the OS installer offline | Same stop scripts |

The installers write `ARCSAND_BACKEND=docker` to `.env`, build (online) or load (offline bundle) the API image and the sandbox template image (`arcsand-general:latest` by default; set `ARCSAND_INSTALL_TEMPLATES` or ship an `install-templates.txt`), start the Compose stack, and only report success after `GET /readyz` answers `200`.

### Linux / WSL2 (Native Zero-Docker Bubblewrap)

1. Install the pinned dependencies (Python 3.14) and verify host prerequisites:

```bash
python3 -m pip install --require-hashes -r requirements.lock
python3 -m pip install --no-deps -e .
bash scripts/check-host.sh
```

2. Configure secrets and start the API server:

```bash
cp .env.example .env
export ARCSAND_API_TOKEN="$(openssl rand -base64 32)"
export ARCSAND_TOKEN_SECRET="$(openssl rand -hex 32)"
bash scripts/run-server.sh --backend bwrap
```

`.env.example` selects the Docker backend (the Windows/macOS default); `--backend bwrap` or `ARCSAND_BACKEND=bwrap` selects native Bubblewrap.

3. Run the end-to-end walkthrough (standard-library Python, no external SDK dependencies):

```bash
export ARCSAND_API_URL="http://127.0.0.1:8085"
python3 examples/first_sandbox.py
```

## Skills mounting and model endpoints

ArcSand separates **runtime dependencies** (baked into templates) from **agent skills** (mounted read-only from your harness repository at session start) and **model inference** (model-agnostic local or hosted endpoints):

- **Read-Only Skills Mounts:** Configure `ARCSAND_DEFAULT_SKILLS_DIR` in `.env` to auto-attach skills read-only at `/home/user/.config/opencode/skills`, or pass `mounts` to `POST /v1/sandboxes` (up to 8 entries, read-only enforced by default). Caller-supplied host mounts are **denied by default**: they are only accepted from directories listed in `ARCSAND_ALLOWED_MOUNT_ROOTS`.
- **Model-Agnostic Endpoints:** Forward any local or hosted OpenAI-compatible Vision/LLM server URL (`ARCSAND_VLM_FALLBACK_URL`, for example `http://127.0.0.1:8080/v1`) and local **PaddleOCR-VL-1.8** OCR service (`ARCSAND_OCR_SERVICE_URL`, `http://127.0.0.1:8119`) via environment configuration without rebuilding templates. The VLM API key is a credential and is not passed to sandboxed code unless `ARCSAND_FORWARD_VLM_KEY=1`.

## Security defaults

| Control | Default | Opt-out / configuration |
| --- | --- | --- |
| Template allowlist | `template` must name a template discovered in `templates/` (`arcsand-general`, `arcsand-general:latest`, or its digest). Anything else, including arbitrary registry images, is rejected with `400` and never reaches `docker run`; containers start with `--pull=never`. | Add a template directory with a `template.toml`. |
| Host mounts | Denied (`403`) | `ARCSAND_ALLOWED_MOUNT_ROOTS=/srv/skills:/data/cases` |
| Bubblewrap isolation | Fail closed: sandboxes do not start and `/readyz` answers `503` if the PID, IPC, UTS or (when networking is disabled) network namespace is unavailable. | `ARCSAND_ALLOW_DEGRADED_BWRAP=1` |
| Bubblewrap host view | Only `/usr`, `/bin`, `/sbin`, `/lib*` and a short allowlist of `/etc` files (no `/etc/shadow`, no `/opt`, no host account database) are visible, read-only. | `ARCSAND_BWRAP_RO_BINDS=/opt/tools` |
| Network | Disabled (`--unshare-net` / `--network=none`) | `ARCSAND_ALLOW_NETWORK=1` |
| Signals and timeouts | Delivered to the process inside the sandbox on both backends (Docker: in-container `kill` of the recorded PID and its descendants). | n/a |
| Working directory | `/workspace` on both backends | `cwd` per command |
| API container user | Non-root (`arcsand`, uid 10001); Docker socket access through `DOCKER_SOCKET_GID` | n/a |

`GET /healthz` is a liveness probe. `GET /readyz` is a real readiness probe: it answers `200` only when the active backend can start a sandbox right now (Bubblewrap executes with the required namespaces, or the Docker daemon is reachable and at least one template image is loaded) and `503` with a `reasons` list otherwise.

### Pinned Template Baseline

| Component | Baseline Configuration |
| --- | --- |
| Guest OS | Ubuntu 26.04 |
| Runtime Harness | Arc Harness v2.7.0 (release archive pinned by SHA-256, no `curl | bash`) |
| Languages | Python 3.12–3.14 (inside the sandbox images), Node.js v20.20.2 (SHA-256 pinned) |
| Document & PDF Stack | PyMuPDF 2.3, `pymupdf-layout` 2.3, `pdfplumber` 0.11.11, `pypdf` 7.4.2, `pdf2image` 1.17.1, `markdown` 3.11.5, WeasyPrint 70.0, LibreOffice, Poppler, Noto Tamil & Latin fonts |
| Default Local OCR | PaddleOCR 3.8.0 (PaddleOCR-VL-1.8 service integration) |
| Vision / LLM Integration | Model-agnostic — any OpenAI-compatible local or cloud `/v1` endpoint |
| Cyber Template Extras (`arcsand-cyber`) | Pre-initialized loopback PostgreSQL (`arcsand-init-postgres`), `psycopg` 3.3.11, `bcrypt` 5.1.0 |
| Isolation Backends | Bubblewrap (`bwrap`) on Linux/WSL2; hardened Docker (`cap-drop=ALL`, `no-new-privileges`, `network=none`) on macOS/Windows/Linux |

## Documentation

| Guide | What you will learn |
| --- | --- |
| [Installation Guide](docs/installation.md) | One-click macOS/Windows setup, offline USB bundle deployment, and native Linux configuration. |
| [Architecture](docs/architecture.md) | Separate resource lifetimes, state machine, isolation boundaries, and Bubblewrap vs. Docker backends. |
| [API Reference](docs/api-reference.md) | Endpoints, validation limits, idempotency, read-only mounts, token separation, and SSE event schema. |
| [Templates](docs/templates.md) | `arcsand-general` and `arcsand-cyber` package matrices, skills attachment, and air-gapped image builds. |
| [Third-Party Licenses](THIRD-PARTY-LICENSES.md) | Complete open-source license and upstream attribution table. |

## Development and testing

The control plane targets **Python 3.14** everywhere (`pyproject.toml`, `.python-version`, `Dockerfile.api`, CI). Dependencies are pinned with hashes in `requirements.lock`; regenerate it with `bash scripts/update-lock.sh` (needs `pip-tools`).

Run the repository integrity check and the full test suite:

```bash
bash scripts/verify-arcsand.sh
python3 -m unittest discover -s tests -p "test_*.py" -v
```

| Suite | What it proves |
| --- | --- |
| `tests/test_arcsand_e2e.py` | Live Bubblewrap API flow: auth, limits, idempotency, SSE streaming, file jail, pause/suspend/wake, read-only mounts. |
| `tests/test_security_policy.py` | Live probes: template allowlist, default-deny mounts, restricted host view, key forwarding, timeout kill, fail-closed Bubblewrap, real `/readyz`. |
| `tests/test_docker_backend.py` | Docker backend without a daemon: exact `docker` command generation and an API contract run against a fake `docker` CLI (in-container signal and timeout, `/workspace`, readiness). |
| `tests/test_idle_reconciler.py` | Idle auto-suspend pagination and error handling. |
| `tests/test_installers.py` | Executes `install-mac.command` (and `install-windows.ps1` when `pwsh` is installed) against the fake `docker` CLI and a real ArcSand API process. |

The Docker suites do not need a Docker daemon; they do not replace a run against real Docker Desktop.

`bash scripts/security-probe.sh` starts a real server and attacks it with `curl` (arbitrary template image, host mounts, `/etc/shadow`, missing network namespace); it exits non-zero if any control fails.

## Unified downstream integration

ArcSand stays a standalone Apache-2.0 repository and is bundled automatically at installer build time into both downstream desktop products:

- [ArcNave (`sabarisv15/arcnave`)](https://github.com/sabarisv15/arcnave) — General AI document intelligence desktop & harness bundle
- [Cyber-Arc (`sabarisv15/cyber-arc`)](https://github.com/sabarisv15/cyber-arc) — Offline Tamil/English cybercrime investigation bundle

## Repository layout

```text
src/arcsand/         FastAPI v1 control & SSE server, SQLite WAL store, auth, Bubblewrap & Docker backends
installers/          One-click macOS (.command) and Windows (.bat/.ps1) installers and stoppers
sdk/python/          Zero-dependency Python client SDK
sdk/ts/              Zero-dependency TypeScript / Node 20+ client SDK for harness plugins
templates/           Ubuntu 26.04 Dockerfiles, template.toml manifests, Postgres init, and pinned requirements
scripts/             Integrity verifier (`verify-arcsand.sh`), live security probe, host check, template builder, offline USB exporter, lock updater, server launcher
examples/            Runnable end-to-end API walkthrough without external dependencies
tests/               Live Bubblewrap E2E and security probes, Docker backend contract tests, installer tests
requirements.lock    Hash-pinned Python dependency set used by Dockerfile.api and CI
docs/                Installation, architecture, API reference, and template documentation
.github/workflows/   Automated integrity verifier and live Bubblewrap + SSE CI pipeline
```

## License

ArcSand is licensed under the [Apache License, Version 2.0](LICENSE). See [LICENSE](LICENSE), [NOTICE](NOTICE) and [THIRD-PARTY-LICENSES.md](THIRD-PARTY-LICENSES.md).
