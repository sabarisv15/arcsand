# ArcSand Templates

ArcSand ships two production templates matched to Arc Harness (General) and Cyber-Arc Investigation Harness, both built on Ubuntu 26.04 with Arc Harness v2.6.7 and PaddleOCR-VL-1.8 as the sole default Tier-2 OCR engine.

## Template Matrix

| Template | Default Resources | Stack Highlights |
| --- | --- | --- |
| `arcsand-general:latest` | 2 vCPU, 2048 MiB RAM, 8192 MiB disk | Ubuntu 26.04, Python 3.12–3.14, Node.js v20.20.2, Arc Harness v2.6.7, PyMuPDF 2.3 + pymupdf-layout 2.3, pdfplumber 0.11.11, `pdf2image` 1.17.1, `markdown` 3.11.5, PaddleOCR 3.8.0 (PaddleOCR-VL-1.8), WeasyPrint 70.0, LibreOffice, Poppler, Noto Tamil & Latin fonts, Bubblewrap |
| `arcsand-cyber:latest` | 4 vCPU, 4096 MiB RAM, 16384 MiB disk | Everything in `arcsand-general` plus pre-initialized local loopback PostgreSQL (`arcsand-init-postgres`), `psycopg[binary]` 3.3.11, `bcrypt` 5.1.0, and Cyber-Arc environment defaults |

## Skills Attachment (Read-Only Mounts)

Skills remain in the harness repository as the single source of truth and are attached read-only at sandbox creation time:

- **Operator default:** Set `ARCSAND_DEFAULT_SKILLS_DIR=/path/to/harness/skills` in `.env` to auto-attach skills read-only in every new sandbox.
- **Per-sandbox API mount:** Pass `mounts: [{"source": "/path/to/harness/skills", "target": "/home/user/.config/opencode/skills", "read_only": true}]` to `POST /v1/sandboxes`. The source must be inside `ARCSAND_ALLOWED_MOUNT_ROOTS`; without that setting every caller-supplied mount is rejected.

Only templates in this directory can be started. `POST /v1/sandboxes` rejects any other `template` value, so a caller cannot make ArcSand run an arbitrary image.

## Forwarded Local Model Endpoints

Both templates and both runtime backends forward configurable local document-intelligence and model service URLs (model-agnostic — compatible with any OpenAI-compatible Vision/LLM server):

- `ARCSAND_OCR_SERVICE_URL=http://127.0.0.1:8119` (Tier-2 PaddleOCR-VL-1.8)
- `ARCSAND_VLM_FALLBACK_URL=http://127.0.0.1:8080/v1` (Tier-3 OpenAI-compatible Vision LLM endpoint)
- `ARCSAND_VLM_FALLBACK_MODEL=<your-vlm-model-id>` (Operator-configured model identifier)

Inside sandboxes the same values are also exported under the former names (`CYBERARC_PADDLEOCRVL_SERVICE_URL`, `CYBERARC_VLM_FALLBACK_URL`, `CYBERARC_VLM_FALLBACK_MODEL`) for existing harness skills; disable that with `ARCSAND_LEGACY_ENV_ALIASES=0`. The VLM API key (`ARCSAND_VLM_FALLBACK_KEY`) is never exported unless the operator sets `ARCSAND_FORWARD_VLM_KEY=1`.

PaddleOCR-VL-1.8 is configured as the sole default Tier-2 OCR engine across both templates.

## Supply Chain

Template builds do not pipe remote scripts into a shell. The Arc Harness (OpenCode v2.6.7) release archive and the Node.js v20.20.2 tarball are downloaded from fixed versioned URLs and verified against SHA-256 values pinned in the Dockerfiles (`OPENCODE_SHA256_X64`, `OPENCODE_SHA256_ARM64`, `NODE_SHA256_X64`, `NODE_SHA256_ARM64`); a mismatch fails the build. Commands start in `/workspace` (`/home/user/workspace` remains as a symlink).

## Building Templates

Online build:

```bash
bash scripts/build-templates.sh all
```

Air-gapped build (with pre-staged offline Arc Harness binary):

```bash
OPENCODE_INSTALL_MODE=offline bash scripts/build-templates.sh cyber
```
