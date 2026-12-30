# Third-Party Open-Source Licenses and Attribution

ArcSand is licensed under the Apache License, Version 2.0 (see [LICENSE](LICENSE)).

The ArcSand server, templates, and documentation incorporate or interoperate with the following upstream open-source projects, each governed by its respective license.

## Core Runtime and API Stack

| Component | Version / Baseline | License | Upstream Source |
| --- | --- | --- | --- |
| FastAPI | >= 0.168.0 | MIT License | https://github.com/fastapi/fastapi |
| Uvicorn | >= 0.56.0 | BSD-3-Clause License | https://github.com/encode/uvicorn |
| Pydantic | >= 2.14.0 | MIT License | https://github.com/pydantic/pydantic |
| Bubblewrap (`bwrap`) | OS package (0.11+) | LGPL-2.0-or-later | https://github.com/containers/bubblewrap |
| Ubuntu Base OS | 26.04 | Various (Ubuntu Main/Universe) | https://ubuntu.com/legal/intellectual-property-policy |
| Python | 3.12–3.14 | PSF License 2.0 | https://www.python.org/psf/license/ |
| Node.js | v20.20.2 | MIT License | https://github.com/nodejs/node |
| Arc Harness Runtime (upstream OpenCode) | v2.7.0 | MIT License | https://github.com/anomalyco/opencode |

## Document Intelligence, OCR, and Database Stack (Templates)

| Component | Version / Baseline | License | Upstream Source |
| --- | --- | --- | --- |
| PaddleOCR / PaddleOCR-VL | >= 3.8.0 (1.8) | Apache License 2.0 | https://github.com/PaddlePaddle/PaddleOCR |
| PyMuPDF / `pymupdf-layout` | >= 2.3 | GNU AGPL-3.0 (or commercial license) | https://github.com/pymupdf/PyMuPDF |
| `pdfplumber` | >= 0.11.11 | MIT License | https://github.com/jsvine/pdfplumber |
| `pypdf` | >= 7.4.2 | BSD-3-Clause License | https://github.com/py-pdf/pypdf |
| `pypdfium2` | >= 5.16.1 | Apache-2.0 / BSD-3-Clause | https://github.com/pypdfium2-team/pypdfium2 |
| WeasyPrint | >= 70.0 | BSD-3-Clause License | https://github.com/Kozea/WeasyPrint |
| ReportLab | >= 5.2.0 | BSD License | https://www.reportlab.com/ |
| LibreOffice | OS package | MPL-2.0 | https://www.libreoffice.org/about-us/licenses/ |
| Poppler | OS package | GPL-2.0 / GPL-3.0 | https://poppler.freedesktop.org/ |
| Google Noto Fonts (Tamil & Latin) | OS package | SIL Open Font License 1.1 | https://github.com/notofonts |
| PostgreSQL (`arcsand-cyber`) | OS package | PostgreSQL License | https://www.postgresql.org/about/licence/ |
| `psycopg` | >= 3.3.11 | LGPL-3.0-or-later | https://github.com/psycopg/psycopg |
| `bcrypt` | >= 5.1.0 | Apache License 2.0 | https://github.com/pyca/bcrypt |
| `pandas` / `openpyxl` / `rapidfuzz` | Pinned in `requirements.txt` | BSD-3-Clause / MIT | https://pypi.org/ |
| `onnxruntime` / `opencv-python` | Pinned in `requirements.txt` | MIT / Apache-2.0 | https://pypi.org/ |

## Architecture Reference Attribution

The ArcSand HTTP + SSE lifecycle model (separate sandbox, operation, and command session lifetimes; idempotency keys; and separate management vs short-lived stream attachment tokens) is independently implemented in standalone Python inspired by public sandbox API design patterns documented by Perplexity SPACE (Apache-2.0, https://github.com/perplexityai/SPACE). No third-party source code from SPACE is bundled in this repository.
