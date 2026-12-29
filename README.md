<p align="center">
  <picture>
    <source srcset=".github/assets/logo-dark.svg" media="(prefers-color-scheme: dark)">
    <source srcset=".github/assets/logo-light.svg" media="(prefers-color-scheme: light)">
    <img src=".github/assets/logo-light.svg" alt="ArcSand logo" width="320">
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

### Linux / WSL2 (Native Zero-Docker Bubblewrap)

1. Verify host prerequisites:

```bash
bash scripts/check-host.sh
```

2. Configure secrets and start the API server:

```bash
cp .env.example .env
export ARCSAND_API_TOKEN="$(openssl rand -base64 32)"
export ARCSAND_TOKEN_SECRET="$(openssl rand -hex 32)"
bash scripts/run-server.sh
```

3. Run the end-to-end walkthrough (standard-library Python, no external SDK dependencies):

```bash
export ARCSAND_API_URL="http://127.0.0.1:8085"
python3 examples/first_sandbox.py
```

## Skills mounting and model endpoints

ArcSand separates **runtime dependencies** (baked into templates) from **agent skills** (mounted read-only from your harness repository at session start) and **model inference** (model-agnostic local or hosted endpoints):

- **Read-Only Skills Mounts:** Pass `mounts` to `POST /v1/sandboxes` (up to 8 entries, read-only enforced by default) or configure `ARCSAND_DEFAULT_SKILLS_DIR` in `.env` to auto-attach skills read-only at `/home/user/.config/opencode/skills`.
- **Model-Agnostic Endpoints:** Forward any local or hosted OpenAI-compatible Vision/LLM server URL (`http://127.0.0.1:8080/v1` or remote) and local **PaddleOCR-VL-1.8** OCR service (`http://127.0.0.1:8119`) via environment configuration without rebuilding templates.

### Pinned Template Baseline

| Component | Baseline Configuration |
| --- | --- |
| Guest OS | Ubuntu 26.04 |
| Runtime Harness | Arc Harness v2.6.7 |
| Languages | Python 3.12–3.14, Node.js v20.20.2 |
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

Run the repository integrity check and live end-to-end test suite (covers installer contracts, manifests, auth, limits, idempotency, Bubblewrap isolation, SSE streaming, file jail, pause/suspend/wake, and read-only skills mount isolation):

```bash
bash scripts/verify-arcsand.sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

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
scripts/             Integrity verifier (`verify-arcsand.sh`), host check, template builder, offline USB exporter, server launcher
examples/            Runnable end-to-end API walkthrough without external dependencies
tests/               Live end-to-end isolation and API contract test suite
docs/                Installation, architecture, API reference, and template documentation
.github/workflows/   Automated integrity verifier and live Bubblewrap + SSE CI pipeline
```

## License

ArcSand is licensed under the [Apache License, Version 2.0](LICENSE). See [LICENSE](LICENSE) and [THIRD-PARTY-LICENSES.md](THIRD-PARTY-LICENSES.md).
