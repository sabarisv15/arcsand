FROM ubuntu:26.04

ARG OPENCODE_INSTALL_MODE=online
# Arc Harness runtime CLI: fixed release + SHA-256 of the official release archives
# (https://github.com/anomalyco/opencode/releases). Never installed from a piped script.
ARG OPENCODE_VERSION=v2.6.7
ARG OPENCODE_SHA256_X64=528ca8f31e1260ac12e3a1898227637fec5254fd0286f0b56dbe740b8ba87217
ARG OPENCODE_SHA256_ARM64=0dfa90d9c80b232d017b6d14432306e47ed491eb9e99efdf2a8c2b4e261ee184
# Node.js LTS: fixed release + SHA-256 from https://nodejs.org/dist/v20.20.2/SHASUMS256.txt
ARG NODE_VERSION=v20.20.2
ARG NODE_SHA256_X64=df770b2a6f130ed8627c9782c988fda9669fa23898329a61a871e32f965e007d
ARG NODE_SHA256_ARM64=73093db209e4e9e09dd7d15a47aeaab1b74833830df03efa5f942a1122c5fa71

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    OMP_NUM_THREADS=4 \
    OPENBLAS_NUM_THREADS=4 \
    OPENCODE_LOG_LEVEL=ERROR \
    OPENCODE_SESSION_ROOT=/tmp/opencode-sessions \
    OPENCODE_SESSION_BWRAP=auto \
    CYBERARC_PG_HOST=127.0.0.1 \
    CYBERARC_PG_PORT=5432 \
    CYBERARC_PG_DB=cyberarc \
    CYBERARC_PG_LOCAL_CLUSTER=1 \
    CYBERARC_PG_DATA_DIR=/home/user/.local/share/cyberarc/pgdata \
    CYBERARC_PG_SOCKET_DIR=/home/user/.local/share/cyberarc/pgrun \
    CYBERARC_OUTPUT_ROOT=/home/user/.local/share/cyberarc/outputs \
    CYBERARC_ENV_FILE=/home/user/.config/opencode/cyberarc-pg.env \
    ARCSAND_OCR_SERVICE_URL=http://127.0.0.1:8119 \
    ARCSAND_VLM_FALLBACK_URL=http://127.0.0.1:8080/v1 \
    ARCSAND_VLM_FALLBACK_MODEL=muse-glimmer-1.5 \
    CYBERARC_PADDLEOCRVL_SERVICE_URL=http://127.0.0.1:8119 \
    CYBERARC_VLM_FALLBACK_URL=http://127.0.0.1:8080/v1 \
    CYBERARC_VLM_FALLBACK_MODEL=muse-glimmer-1.5 \
    HOME=/home/user \
    PATH="/home/user/.opencode/bin:/home/user/.local/bin:/usr/local/bin:/usr/bin:/bin"

# 1. System packages: Bubblewrap, PostgreSQL (loopback), PDF/Office toolchain, Tamil & Latin Noto fonts
RUN apt-get update && apt-get install -y --no-install-recommends \
    bubblewrap \
    ca-certificates \
    curl \
    fonts-noto-core \
    fonts-noto-extra \
    ghostscript \
    git \
    jq \
    libcairo2 \
    libgl1 \
    libglib2.0-0 \
    libpango-1.0-0 \
    libpangocairo-1.0-0 \
    libreoffice-calc \
    libreoffice-core \
    libreoffice-writer \
    pandoc \
    poppler-utils \
    postgresql \
    postgresql-client \
    procps \
    python3 \
    python3-pip \
    python3-venv \
    qpdf \
    ripgrep \
    sqlite3 \
    unzip \
    xz-utils \
    && rm -rf /var/lib/apt/lists/*

# 2. Pinned Node.js v20.20.2 LTS (x64 / arm64)
RUN set -eu; \
    case "$(uname -m)" in \
      x86_64) NODE_ARCH="x64"; NODE_SHA256="${NODE_SHA256_X64}" ;; \
      aarch64) NODE_ARCH="arm64"; NODE_SHA256="${NODE_SHA256_ARM64}" ;; \
      *) echo "Unsupported arch: $(uname -m)" >&2; exit 1 ;; \
    esac; \
    curl -fsSL "https://nodejs.org/dist/${NODE_VERSION}/node-${NODE_VERSION}-linux-${NODE_ARCH}.tar.xz" -o /tmp/node.tar.xz; \
    echo "${NODE_SHA256}  /tmp/node.tar.xz" | sha256sum -c -; \
    tar -xJf /tmp/node.tar.xz -C /usr/local --strip-components=1; \
    rm -f /tmp/node.tar.xz

# 3. Non-root sandbox user + Cyber-Arc local PostgreSQL & output directories
RUN useradd -m -s /bin/bash user \
    && mkdir -p \
      /home/user/.config/opencode/commands \
      /home/user/.config/opencode/db \
      /home/user/.config/opencode/plugins \
      /home/user/.config/opencode/skills \
      /home/user/.local/share/cyberarc/pgdata \
      /home/user/.local/share/cyberarc/pgrun \
      /home/user/.local/share/cyberarc/outputs \
      /home/user/.opencode/bin \
      /workspace \
    && ln -s /workspace /home/user/workspace \
    && chown -R user:user /home/user /workspace

# 4. Latest verified Python document, PaddleOCR-VL-1.8, and PostgreSQL stack
COPY requirements.txt /tmp/requirements.txt
RUN pip3 install --no-cache-dir --break-system-packages -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt

COPY init-postgres.sh /usr/local/bin/arcsand-init-postgres
RUN chmod +x /usr/local/bin/arcsand-init-postgres

USER user
# /workspace is the working directory on every ArcSand backend (Docker and Bubblewrap);
# /home/user/workspace remains as a compatibility symlink.
WORKDIR /workspace

# 5. Arc Harness runtime CLI: pinned release archive verified against its SHA-256.
#    Air-gapped builds pass --build-arg OPENCODE_INSTALL_MODE=offline and provide the binary
#    at /home/user/.opencode/bin/opencode in a derived image.
RUN set -eu; \
    if [ "$OPENCODE_INSTALL_MODE" = "online" ]; then \
      case "$(uname -m)" in \
        x86_64) OC_ASSET="opencode-linux-x64.tar.gz"; OC_SHA256="${OPENCODE_SHA256_X64}" ;; \
        aarch64) OC_ASSET="opencode-linux-arm64.tar.gz"; OC_SHA256="${OPENCODE_SHA256_ARM64}" ;; \
        *) echo "Unsupported arch: $(uname -m)" >&2; exit 1 ;; \
      esac; \
      curl -fsSL "https://github.com/anomalyco/opencode/releases/download/${OPENCODE_VERSION}/${OC_ASSET}" -o /tmp/opencode.tar.gz; \
      echo "${OC_SHA256}  /tmp/opencode.tar.gz" | sha256sum -c -; \
      tar -xzf /tmp/opencode.tar.gz -C /home/user/.opencode/bin opencode; \
      rm -f /tmp/opencode.tar.gz; \
      chmod 0755 /home/user/.opencode/bin/opencode; \
      /home/user/.opencode/bin/opencode --version; \
    else \
      test -x /home/user/.opencode/bin/opencode || (echo "ERROR: Place offline opencode binary at /home/user/.opencode/bin/opencode" >&2 && exit 1); \
    fi

# 6. Pre-initialize dedicated loopback PostgreSQL cluster (stopped cleanly after init)
RUN /usr/local/bin/arcsand-init-postgres --init-only

CMD ["/bin/bash"]
