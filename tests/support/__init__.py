"""Shared helpers for the ArcSand test suites (live servers and a fake Docker CLI)."""

from __future__ import annotations

import json
import os
import shutil
import socket
import stat
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import uvicorn

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "sdk" / "python"))

from arcsand.api.app import create_app  # noqa: E402
from arcsand.config import ArcSandConfig  # noqa: E402

TEST_TOKEN = "test-mgmt-token-arcsand-2026"
TEST_SECRET = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
FAKE_DOCKER_SOURCE = Path(__file__).with_name("fake_docker.py")


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def make_config(data_dir: Path, **overrides: Any) -> ArcSandConfig:
    """Explicit test configuration that never inherits ARCSAND_* variables from the host."""
    fields: dict[str, Any] = {
        "host": "127.0.0.1",
        "port": free_port(),
        "backend": "bwrap",
        "data_dir": Path(data_dir),
        "templates_dir": REPO_ROOT / "templates",
        "api_token": TEST_TOKEN,
        "token_secret": TEST_SECRET,
        "admin_email": "root@local",
        "admin_password": "test-password-123",
        "allow_network": False,
        "allow_rw_mounts": False,
        "allowed_mount_roots": (),
        "default_skills_dir": None,
        "allow_degraded_bwrap": False,
        "bwrap_ro_binds": (),
        "ocr_service_url": "http://127.0.0.1:8119",
        "vlm_fallback_url": "http://127.0.0.1:8080/v1",
        "vlm_fallback_model": "muse-glimmer-1.5",
        "vlm_fallback_key": "",
        "forward_vlm_key": False,
        "legacy_env_aliases": True,
    }
    fields.update(overrides)
    return ArcSandConfig(**fields)


class LiveServer:
    """Runs the real ArcSand ASGI app under uvicorn on a loopback port in a background thread."""

    def __init__(self, config: ArcSandConfig) -> None:
        self.config = config
        self.app = create_app(config)
        self.service = self.app.state.service
        self.base_url = f"http://127.0.0.1:{config.port}"
        self._server = uvicorn.Server(
            uvicorn.Config(self.app, host="127.0.0.1", port=config.port, log_level="warning")
        )
        self._thread = threading.Thread(target=self._server.run, daemon=True)

    def start(self) -> "LiveServer":
        self._thread.start()
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            try:
                with urlopen(f"{self.base_url}/healthz", timeout=1) as r:
                    if r.status == 200:
                        return self
            except Exception:  # noqa: BLE001 - server still starting
                time.sleep(0.05)
        raise RuntimeError("ArcSand test server failed to start")

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=10)

    def http(
        self,
        method: str,
        path: str,
        *,
        body: dict | None = None,
        headers: dict[str, str] | None = None,
        auth: bool = False,
        idem: str | None = None,
    ) -> tuple[int, dict]:
        hdrs = {"Accept": "application/json", **(headers or {})}
        if auth:
            hdrs["Authorization"] = f"Bearer {self.config.api_token}"
        if idem:
            hdrs["Idempotency-Key"] = idem
        data = None
        if body is not None:
            hdrs["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        req = Request(self.base_url + path, data=data, headers=hdrs, method=method)
        try:
            with urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            with err:
                return err.code, json.loads(err.read().decode("utf-8"))


def install_fake_docker(bin_dir: Path, state_dir: Path) -> Path:
    """Install the fake ``docker`` CLI into ``bin_dir`` and reset its state directory."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    target = bin_dir / "docker"
    target.write_text(
        f"#!/bin/sh\nexec {sys.executable!s} {str(FAKE_DOCKER_SOURCE)!s} \"$@\"\n", encoding="utf-8"
    )
    target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return target


def fake_docker_calls(state_dir: Path) -> list[list[str]]:
    log = state_dir / "calls.jsonl"
    if not log.is_file():
        return []
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A zombie still answers kill(0); treat it as gone.
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
            return fh.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def have_bwrap() -> bool:
    return shutil.which("bwrap") is not None
