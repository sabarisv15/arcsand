"""Pydantic v2 domain models and strict request validation for ArcSand API."""

from __future__ import annotations

import re
from typing import Any, Literal
from pydantic import BaseModel, Field, field_validator, model_validator

from .config import (
    MAX_DISK_MIB,
    MAX_ENV_ENTRIES,
    MAX_ENV_KEY_BYTES,
    MAX_ENV_TOTAL_BYTES,
    MAX_ENV_VALUE_BYTES,
    MAX_MEMORY_MIB,
    MAX_METADATA_ENTRIES,
    MAX_METADATA_KEY_BYTES,
    MAX_METADATA_TOTAL_BYTES,
    MAX_METADATA_VALUE_BYTES,
    MAX_MOUNTS,
    MAX_NAME_BYTES,
    MAX_VCPU,
    MIN_DISK_MIB,
    MIN_MEMORY_MIB,
    MIN_VCPU,
)

DURATION_RE = re.compile(r"^([1-9][0-9]*)(s|m|h|d)$")
ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
IDEMPOTENCY_KEY_RE = re.compile(r"^[\x20-\x7e\t]{1,1024}$")

SandboxState = Literal[
    "creating",
    "running",
    "paused",
    "suspended",
    "deleting",
    "deleted",
    "failed",
]

OperationState = Literal[
    "queued",
    "running",
    "succeeded",
    "failed",
    "canceled",
    "expired",
]


def _check_no_nul(value: str, field_name: str) -> None:
    if "\x00" in value:
        raise ValueError(f"{field_name} must not contain NUL bytes")


def parse_duration_secs(raw: str | None) -> int | None:
    if raw is None:
        return None
    m = DURATION_RE.fullmatch(raw.strip())
    if not m:
        raise ValueError(f"Invalid duration {raw!r}; expected e.g. '30s', '5m', '6h', '1d'")
    qty = int(m.group(1))
    unit = m.group(2)
    mult = {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
    return qty * mult


def validate_idempotency_key(key: str | None) -> str:
    if key is None or key == "":
        raise ValueError("Missing required Idempotency-Key header")
    if not IDEMPOTENCY_KEY_RE.fullmatch(key):
        raise ValueError(
            "Invalid Idempotency-Key header: must be 1 to 1024 printable ASCII characters or tabs"
        )
    return key


class ResourceRequest(BaseModel):
    vcpu: int | None = None
    memory_mib: int | None = None
    disk_mib: int | None = None

    @field_validator("vcpu")
    @classmethod
    def _val_vcpu(cls, v: int | None) -> int | None:
        if v is not None and not (MIN_VCPU <= v <= MAX_VCPU):
            raise ValueError(f"resources.vcpu must be between {MIN_VCPU} and {MAX_VCPU}")
        return v

    @field_validator("memory_mib")
    @classmethod
    def _val_mem(cls, v: int | None) -> int | None:
        if v is not None and not (MIN_MEMORY_MIB <= v <= MAX_MEMORY_MIB):
            raise ValueError(f"resources.memory_mib must be between {MIN_MEMORY_MIB} and {MAX_MEMORY_MIB}")
        return v

    @field_validator("disk_mib")
    @classmethod
    def _val_disk(cls, v: int | None) -> int | None:
        if v is not None and not (MIN_DISK_MIB <= v <= MAX_DISK_MIB):
            raise ValueError(f"resources.disk_mib must be between {MIN_DISK_MIB} and {MAX_DISK_MIB}")
        return v


_FORBIDDEN_MOUNT_TARGETS = {
    "/",
    "/bin",
    "/sbin",
    "/usr",
    "/lib",
    "/lib64",
    "/etc",
    "/proc",
    "/dev",
    "/sys",
    "/root",
    "/var",
}


class MountSpec(BaseModel):
    source: str
    target: str
    read_only: bool = True

    @field_validator("source")
    @classmethod
    def _val_source(cls, v: str) -> str:
        _check_no_nul(v, "mounts.source")
        v = v.strip()
        if not v or not v.startswith("/"):
            raise ValueError("mounts.source must be an absolute host directory path")
        return v

    @field_validator("target")
    @classmethod
    def _val_target(cls, v: str) -> str:
        _check_no_nul(v, "mounts.target")
        v = v.strip().rstrip("/") or "/"
        if not v.startswith("/"):
            raise ValueError("mounts.target must be an absolute path inside the sandbox")
        parts = [p for p in v.split("/") if p]
        if any(p in {".", ".."} for p in parts):
            raise ValueError("mounts.target must not contain '.' or '..' segments")
        if v in _FORBIDDEN_MOUNT_TARGETS or any(v.startswith(f"{p}/") for p in ("/etc", "/proc", "/dev", "/sys", "/usr", "/bin", "/sbin", "/lib", "/lib64")):
            raise ValueError(f"mounts.target {v!r} targets a protected system path")
        return v


class CreateSandboxRequest(BaseModel):
    template: str = "arcsand-general:latest"
    runtime: Literal["auto", "bwrap", "docker"] | None = None
    name: str | None = None
    metadata: dict[str, str] = Field(default_factory=dict)
    env: dict[str, str] = Field(default_factory=dict)
    mounts: list[MountSpec] = Field(default_factory=list)
    resources: ResourceRequest | None = None
    idle_timeout: str | None = None

    @field_validator("mounts")
    @classmethod
    def _val_mounts(cls, v: list[MountSpec]) -> list[MountSpec]:
        if len(v) > MAX_MOUNTS:
            raise ValueError(f"mounts supports at most {MAX_MOUNTS} entries")
        seen_targets: set[str] = set()
        for m in v:
            if m.target in seen_targets:
                raise ValueError(f"Duplicate mount target {m.target!r}")
            seen_targets.add(m.target)
        return v

    @field_validator("template")
    @classmethod
    def _val_template(cls, v: str) -> str:
        _check_no_nul(v, "template")
        v = v.strip()
        if not v or len(v.encode("utf-8")) > 256:
            raise ValueError("template must be a non-empty string up to 256 bytes")
        return v

    @field_validator("name")
    @classmethod
    def _val_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        _check_no_nul(v, "name")
        if len(v.encode("utf-8")) > MAX_NAME_BYTES:
            raise ValueError(f"name must be at most {MAX_NAME_BYTES} UTF-8 bytes")
        return v

    @field_validator("metadata")
    @classmethod
    def _val_metadata(cls, v: dict[str, str]) -> dict[str, str]:
        if len(v) > MAX_METADATA_ENTRIES:
            raise ValueError(f"metadata supports at most {MAX_METADATA_ENTRIES} entries")
        total = 0
        for k, val in v.items():
            _check_no_nul(k, "metadata key")
            _check_no_nul(val, "metadata value")
            kb = len(k.encode("utf-8"))
            vb = len(val.encode("utf-8"))
            if kb == 0 or kb > MAX_METADATA_KEY_BYTES:
                raise ValueError(f"metadata key length must be 1..{MAX_METADATA_KEY_BYTES} bytes")
            if vb > MAX_METADATA_VALUE_BYTES:
                raise ValueError(f"metadata value length must be <= {MAX_METADATA_VALUE_BYTES} bytes")
            total += kb + vb
        if total > MAX_METADATA_TOTAL_BYTES:
            raise ValueError(f"metadata total size must be <= {MAX_METADATA_TOTAL_BYTES} bytes")
        return v

    @field_validator("env")
    @classmethod
    def _val_env(cls, v: dict[str, str]) -> dict[str, str]:
        if len(v) > MAX_ENV_ENTRIES:
            raise ValueError(f"env supports at most {MAX_ENV_ENTRIES} entries")
        total = 0
        for k, val in v.items():
            _check_no_nul(k, "env key")
            _check_no_nul(val, "env value")
            if not ENV_KEY_RE.fullmatch(k) or len(k.encode("utf-8")) > MAX_ENV_KEY_BYTES:
                raise ValueError(f"Invalid env key {k!r}")
            vb = len(val.encode("utf-8"))
            if vb > MAX_ENV_VALUE_BYTES:
                raise ValueError(f"env value length must be <= {MAX_ENV_VALUE_BYTES} bytes")
            total += len(k.encode("utf-8")) + vb
        if total > MAX_ENV_TOTAL_BYTES:
            raise ValueError(f"env total size must be <= {MAX_ENV_TOTAL_BYTES} bytes")
        return v

    @field_validator("idle_timeout")
    @classmethod
    def _val_idle(cls, v: str | None) -> str | None:
        if v is not None:
            parse_duration_secs(v)
        return v


class UpdateSandboxRequest(BaseModel):
    name: str | None = None
    metadata: dict[str, str] | None = None
    idle_timeout: str | None = None

    @field_validator("name")
    @classmethod
    def _val_name(cls, v: str | None) -> str | None:
        if v is not None:
            _check_no_nul(v, "name")
            if len(v.encode("utf-8")) > MAX_NAME_BYTES:
                raise ValueError(f"name must be at most {MAX_NAME_BYTES} UTF-8 bytes")
        return v

    @field_validator("metadata")
    @classmethod
    def _val_metadata(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        if v is None:
            return None
        return CreateSandboxRequest._val_metadata(v)

    @field_validator("idle_timeout")
    @classmethod
    def _val_idle(cls, v: str | None) -> str | None:
        if v is not None:
            parse_duration_secs(v)
        return v


class CreateCommandRequest(BaseModel):
    command: list[str]
    cwd: str | None = None
    env: dict[str, str] = Field(default_factory=dict)
    timeout: str | None = None

    @field_validator("command")
    @classmethod
    def _val_cmd(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("command must be a non-empty argument array")
        for arg in v:
            _check_no_nul(arg, "command argument")
        return v

    @field_validator("cwd")
    @classmethod
    def _val_cwd(cls, v: str | None) -> str | None:
        if v is not None:
            _check_no_nul(v, "cwd")
            if not v.startswith("/"):
                raise ValueError("cwd must be an absolute path inside the sandbox")
        return v

    @field_validator("env")
    @classmethod
    def _val_env(cls, v: dict[str, str]) -> dict[str, str]:
        return CreateSandboxRequest._val_env(v)

    @field_validator("timeout")
    @classmethod
    def _val_timeout(cls, v: str | None) -> str | None:
        if v is not None:
            parse_duration_secs(v)
        return v


class SignalProcessRequest(BaseModel):
    signal: Literal["SIGTERM", "SIGKILL", "SIGINT", "SIGHUP"] = "SIGTERM"


class FileWriteRequest(BaseModel):
    path: str
    content_base64: str
    mode: str | None = None

    @field_validator("path")
    @classmethod
    def _val_path(cls, v: str) -> str:
        _check_no_nul(v, "path")
        if not v.strip():
            raise ValueError("path must not be empty")
        return v


class FilePathRequest(BaseModel):
    path: str
    recursive: bool = False

    @field_validator("path")
    @classmethod
    def _val_path(cls, v: str) -> str:
        _check_no_nul(v, "path")
        if not v.strip():
            raise ValueError("path must not be empty")
        return v


class AuthSessionRequest(BaseModel):
    email: str
    password: str


class ApiErrorBody(BaseModel):
    code: str
    message: str
    retryable: bool = False
    details: list[dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="after")
    def _non_empty(self) -> "ApiErrorBody":
        if not self.code:
            self.code = "internal_error"
        return self
