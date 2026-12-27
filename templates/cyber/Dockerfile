FROM ubuntu:26.04

ARG OPENCODE_INSTALL_MODE=online
ARG NODE_VERSION=v20.20.2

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
    CYBERARC_PADDLEOCRVL_SERVICE_URL=http://127.0.0.1:8119 \
    CYBERARC_VLM_FALLBACK_URL=http://127.0.0.1:8080/v1 \
    CYBERARC_VLM_FALLBACK_KEY=arcnave-local \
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
      x86_64) NODE_ARCH="x64" ;; \
      aarch64) NODE_ARCH="arm64" ;; \
      *) echo "Unsupported arch: $(uname -m)" >&2; exit 1 ;; \
    esac; \
    curl -fsSL "https://nodejs.org/dist/${NODE_VERSION}/node-${NODE_VERSION}-linux-${NODE_ARCH}.tar.xz" -o /tmp/node.tar.xz; \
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
      /home/user/workspace \
    && chown -R user:user /home/user

# 4. Latest verified Python document, PaddleOCR-VL-1.8, and PostgreSQL stack
COPY requirements.txt /tmp/requirements.txt
RUN pip3 install --no-cache-dir --break-system-packages -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt

COPY init-postgres.sh /usr/local/bin/arcsand-init-postgres
RUN chmod +x /usr/local/bin/arcsand-init-postgres

USER user
WORKDIR /home/user/workspace

# 5. Arc Harness v2.6.7 runtime CLI (pass --build-arg OPENCODE_INSTALL_MODE=offline for air-gapped builds)
RUN if [ "$OPENCODE_INSTALL_MODE" = "online" ]; then \
      curl -fsSL https://opencode.ai/v2/install | bash; \
    else \
      test -x /home/user/.opencode/bin/opencode || (echo "ERROR: Place offline opencode binary at /home/user/.opencode/bin/opencode" >&2 && exit 1); \
    fi

# 6. Pre-initialize dedicated loopback PostgreSQL cluster (stopped cleanly after init)
RUN /usr/local/bin/arcsand-init-postgres --init-only

CMD ["/bin/bash"]
