# ArcSand Templates

ArcSand ships two production templates matched to Arc Harness (General) and Cyber-Arc Investigation Harness, both built on Ubuntu 26.04 with Arc Harness (OpenCode v2.6.7) and PaddleOCR-VL-1.8 as the sole default Tier-2 OCR engine.

## Template Matrix

| Template | Default Resources | Stack Highlights |
| --- | --- | --- |
| `arcsand-general:latest` | 2 vCPU, 2048 MiB RAM, 8192 MiB disk | Ubuntu 26.04, Python 3.12–3.14, Node.js v20.20.2, Arc Harness (OpenCode v2.6.7), PyMuPDF 2.3 + pymupdf-layout 2.3, pdfplumber 0.11.11, PaddleOCR 3.8.0 (PaddleOCR-VL-1.8), WeasyPrint 70.0, LibreOffice, Poppler, Noto Tamil & Latin fonts, Bubblewrap |
| `arcsand-cyber:latest` | 4 vCPU, 4096 MiB RAM, 16384 MiB disk | Everything in `arcsand-general` plus local loopback PostgreSQL, `psycopg[binary]` 3.3.11, `bcrypt` 5.1.0, and Cyber-Arc environment defaults |

## Forwarded Local Model Endpoints

Both templates and both runtime backends forward the local 3-tier document intelligence service URLs:

- `CYBERARC_PADDLEOCRVL_SERVICE_URL=http://127.0.0.1:8119` (Tier-2 PaddleOCR-VL-1.8)
- `CYBERARC_VLM_FALLBACK_URL=http://127.0.0.1:8080/v1` (Tier-3 Muse Glimmer 1.5)
- `CYBERARC_VLM_FALLBACK_MODEL=muse-glimmer-1.5`

PaddleOCR-VL-1.8 is configured as the sole default Tier-2 OCR engine across both templates.

## Building Templates

Online build:

```bash
bash scripts/build-templates.sh all
```

Air-gapped build (with pre-staged offline Arc Harness / OpenCode binary):

```bash
OPENCODE_INSTALL_MODE=offline bash scripts/build-templates.sh cyber
```
