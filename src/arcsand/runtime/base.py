"""Abstract runtime backend interface and streaming process handle."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any


@dataclass
class ProcessHandle:
    process_id: str
    sandbox_id: str
    proc: asyncio.subprocess.Process
    pid: int


class RuntimeBackend(ABC):
    name: str = "base"

    @abstractmethod
    async def create_sandbox(self, sandbox: dict[str, Any]) -> str:
        """Provision isolated sandbox runtime and return backend_ref."""

    @abstractmethod
    async def start_process(
        self,
        sandbox: dict[str, Any],
        process_id: str,
        command: list[str],
        cwd: str | None,
        env: dict[str, str],
    ) -> ProcessHandle:
        """Spawn a process inside the sandbox with piped stdout and stderr."""

    @abstractmethod
    async def signal_process(self, handle: ProcessHandle, sig: str) -> None:
        """Deliver a POSIX signal to a running process."""

    @abstractmethod
    async def pause_sandbox(self, sandbox: dict[str, Any]) -> None:
        """Pause sandbox execution while keeping state resident."""

    @abstractmethod
    async def resume_sandbox(self, sandbox: dict[str, Any]) -> None:
        """Resume a paused sandbox."""

    @abstractmethod
    async def suspend_sandbox(self, sandbox: dict[str, Any]) -> str:
        """Persist sandbox filesystem snapshot and release active runtime resources."""

    @abstractmethod
    async def restore_sandbox(self, sandbox: dict[str, Any]) -> str:
        """Restore a suspended sandbox from its durable snapshot."""

    @abstractmethod
    async def delete_sandbox(self, sandbox: dict[str, Any]) -> None:
        """Terminate processes and remove all sandbox state and snapshots."""

    @abstractmethod
    async def write_file(self, sandbox: dict[str, Any], guest_path: str, data: bytes, mode: str | None = None) -> int:
        """Write raw bytes to a path inside the sandbox."""

    @abstractmethod
    async def read_file(self, sandbox: dict[str, Any], guest_path: str) -> bytes:
        """Read raw bytes from a path inside the sandbox."""

    @abstractmethod
    async def list_dir(self, sandbox: dict[str, Any], guest_path: str) -> list[dict[str, Any]]:
        """List directory entries inside the sandbox."""

    @abstractmethod
    async def mkdir(self, sandbox: dict[str, Any], guest_path: str) -> None:
        """Create a directory inside the sandbox."""

    @abstractmethod
    async def remove_path(self, sandbox: dict[str, Any], guest_path: str, recursive: bool = False) -> None:
        """Remove a file or directory inside the sandbox."""
