"""Typed operator configuration and request-limit constants for ArcSand."""

from __future__ import annotations

import os
import secrets
import shutil
from dataclasses import dataclass, field
from pathlib import Path

# Request limits aligned with modern agent-sandbox API contracts.
MAX_NAME_BYTES = 256
MAX_METADATA_ENTRIES = 64
MAX_METADATA_KEY_BYTES = 128
MAX_METADATA_VALUE_BYTES = 1024
MAX_METADATA_TOTAL_BYTES = 16 * 1024
MAX_ENV_ENTRIES = 256
MAX_ENV_KEY_BYTES = 128
MAX_ENV_VALUE_BYTES = 8192
MAX_ENV_TOTAL_BYTES = 64 * 1024
MAX_MOUNTS = 8
DEFAULT_SKILLS_TARGET = "/home/user/.config/opencode/skills"
MIN_VCPU = 1
MAX_VCPU = 32
MIN_MEMORY_MIB = 512
MAX_MEMORY_MIB = 65536
MIN_DISK_MIB = 1
MAX_DISK_MIB = 131072
IDEMPOTENCY_TTL_SECS = 24 * 3600
PROCESS_RETENTION_SECS = 15 * 60
MAX_STREAM_RETAINED_EVENTS = 4096
DEFAULT_IDLE_SUSPEND_SECS = 6 * 3600


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    return int(raw)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on", "enabled"}


def detect_backend(requested: str) -> str:
    req = (requested or "auto").strip().lower()
    if req in {"bwrap", "docker"}:
        return req
    if req != "auto":
        raise ValueError(f"Unsupported ARCSAND_BACKEND={requested!r}; expected auto, bwrap, or docker")
    if shutil.which("bwrap"):
        return "bwrap"
    if shutil.which("docker"):
        return "docker"
    raise RuntimeError(
        "No supported sandbox backend found. Install bubblewrap (`bwrap`) on Linux/WSL2 "
        "or Docker on macOS/Windows/Linux."
    )


@dataclass(frozen=True)
class ArcSandConfig:
    host: str = field(default_factory=lambda: os.environ.get("ARCSAND_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: _env_int("ARCSAND_PORT", 8085))
    backend: str = field(default_factory=lambda: os.environ.get("ARCSAND_BACKEND", "auto"))
    data_dir: Path = field(
        default_factory=lambda: Path(os.environ.get("ARCSAND_DATA_DIR", "/tmp/arcsand-data")).resolve()
    )
    templates_dir: Path = field(
        default_factory=lambda: Path(
            os.environ.get(
                "ARCSAND_TEMPLATES_DIR",
                str(Path(__file__).resolve().parents[2] / "templates"),
            )
        ).resolve()
    )
    api_token: str = field(
        default_factory=lambda: os.environ.get("ARCSAND_API_TOKEN", "").strip()
        or secrets.token_urlsafe(32)
    )
    token_secret: str = field(
        default_factory=lambda: os.environ.get("ARCSAND_TOKEN_SECRET", "").strip()
        or secrets.token_hex(32)
    )
    admin_email: str = field(default_factory=lambda: os.environ.get("ARCSAND_ADMIN_EMAIL", "root@local"))
    admin_password: str = field(default_factory=lambda: os.environ.get("ARCSAND_ADMIN_PASSWORD", ""))
    max_memory_mib: int = field(default_factory=lambda: min(_env_int("ARCSAND_MAX_MEMORY_MIB", MAX_MEMORY_MIB), MAX_MEMORY_MIB))
    max_vcpu: int = field(default_factory=lambda: min(_env_int("ARCSAND_MAX_VCPU", MAX_VCPU), MAX_VCPU))
    max_disk_mib: int = field(default_factory=lambda: min(_env_int("ARCSAND_MAX_DISK_MIB", MAX_DISK_MIB), MAX_DISK_MIB))
    default_idle_suspend_secs: int = field(
        default_factory=lambda: _env_int("ARCSAND_DEFAULT_IDLE_SUSPEND_SECS", DEFAULT_IDLE_SUSPEND_SECS)
    )
    attach_token_ttl_secs: int = field(default_factory=lambda: _env_int("ARCSAND_ATTACH_TOKEN_TTL_SECS", 900))
    allow_network: bool = field(default_factory=lambda: _env_bool("ARCSAND_ALLOW_NETWORK", False))
    docker_network: str = field(default_factory=lambda: os.environ.get("ARCSAND_DOCKER_NETWORK", "none"))
    allow_rw_mounts: bool = field(default_factory=lambda: _env_bool("ARCSAND_ALLOW_RW_MOUNTS", False))
    allowed_mount_roots: tuple[Path, ...] = field(
        default_factory=lambda: tuple(
            Path(p.strip()).resolve()
            for p in os.environ.get("ARCSAND_ALLOWED_MOUNT_ROOTS", "").split(os.pathsep)
            if p.strip()
        )
    )
    default_skills_dir: Path | None = field(
        default_factory=lambda: (
            Path(os.environ["ARCSAND_DEFAULT_SKILLS_DIR"].strip()).resolve()
            if os.environ.get("ARCSAND_DEFAULT_SKILLS_DIR", "").strip()
            else None
        )
    )
    paddleocr_service_url: str = field(
        default_factory=lambda: os.environ.get("CYBERARC_PADDLEOCRVL_SERVICE_URL", "http://127.0.0.1:8119")
    )
    vlm_fallback_url: str = field(
        default_factory=lambda: os.environ.get("CYBERARC_VLM_FALLBACK_URL", "http://127.0.0.1:8080/v1")
    )
    vlm_fallback_key: str = field(
        default_factory=lambda: os.environ.get("CYBERARC_VLM_FALLBACK_KEY", "arcnave-local")
    )
    vlm_fallback_model: str = field(
        default_factory=lambda: os.environ.get("CYBERARC_VLM_FALLBACK_MODEL", "muse-glimmer-1.5")
    )

    def resolved_backend(self) -> str:
        return detect_backend(self.backend)

    def db_path(self) -> Path:
        return self.data_dir / "arcsand.sqlite3"

    def sandboxes_dir(self) -> Path:
        return self.data_dir / "sandboxes"

    def snapshots_dir(self) -> Path:
        return self.data_dir / "snapshots"
