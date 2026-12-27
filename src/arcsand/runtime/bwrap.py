"""Bubblewrap (`bwrap`) per-sandbox namespace isolation backend for Linux & WSL2."""

from __future__ import annotations

import asyncio
import os
import shutil
import signal
import subprocess
import tarfile
from pathlib import Path
from typing import Any

from ..config import ArcSandConfig
from .base import ProcessHandle, RuntimeBackend

_SIGNAL_MAP = {
    "SIGTERM": signal.SIGTERM,
    "SIGKILL": signal.SIGKILL,
    "SIGINT": signal.SIGINT,
    "SIGHUP": signal.SIGHUP,
}


class BwrapBackend(RuntimeBackend):
    """Runs each sandbox inside private Bubblewrap namespaces and isolated directories."""

    name = "bwrap"

    def __init__(self, config: ArcSandConfig) -> None:
        self._config = config
        self._bwrap = shutil.which("bwrap")
        if not self._bwrap:
            raise RuntimeError("bubblewrap (`bwrap`) binary not found in PATH")
        self._config.sandboxes_dir().mkdir(parents=True, exist_ok=True)
        self._config.snapshots_dir().mkdir(parents=True, exist_ok=True)
        self._active_handles: dict[str, dict[str, ProcessHandle]] = {}
        self._can_unshare_pid = self._probe_flag(["--unshare-pid"])
        self._can_unshare_ipc = self._probe_flag(["--unshare-ipc"])
        self._can_unshare_uts = self._probe_flag(["--unshare-uts"])
        self._can_unshare_net = self._probe_flag(["--unshare-net"])

    def _probe_flag(self, extra_flags: list[str]) -> bool:
        try:
            res = subprocess.run(
                [self._bwrap, "--ro-bind", "/", "/", *extra_flags, "/bin/true"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
            return res.returncode == 0
        except Exception:
            return False

    def _sbx_root(self, sandbox_id: str) -> Path:
        return self._config.sandboxes_dir() / sandbox_id

    def _snapshot_path(self, sandbox_id: str) -> Path:
        return self._config.snapshots_dir() / f"{sandbox_id}.tar.gz"

    def _ensure_dirs(self, sandbox_id: str) -> tuple[Path, Path, Path]:
        root = self._sbx_root(sandbox_id)
        work = root / "workspace"
        tmp = root / "tmp"
        home = root / "home"
        for d in (work, tmp, home):
            d.mkdir(parents=True, exist_ok=True)
        os.chmod(tmp, 0o1777)
        return work, tmp, home

    def _resolve_guest_path(self, sandbox_id: str, guest_path: str) -> Path:
        """Map guest virtual paths (/workspace, /tmp, /home/user, or relative) safely onto host."""
        work, tmp, home = self._ensure_dirs(sandbox_id)
        raw = guest_path.strip()
        if not raw:
            raise ValueError("Empty path")

        if raw == "/workspace" or raw.startswith("/workspace/"):
            base = work
            rel = raw[len("/workspace"):].lstrip("/")
        elif raw == "/tmp" or raw.startswith("/tmp/"):
            base = tmp
            rel = raw[len("/tmp"):].lstrip("/")
        elif raw == "/home/user" or raw.startswith("/home/user/"):
            base = home
            rel = raw[len("/home/user"):].lstrip("/")
        elif not raw.startswith("/"):
            base = work
            rel = raw
        else:
            raise PermissionError(
                f"Path {guest_path!r} is outside writable sandbox roots (/workspace, /tmp, /home/user)"
            )

        base_real = base.resolve()
        target = (base_real / rel).resolve() if rel else base_real
        if target != base_real and base_real not in target.parents:
            raise PermissionError(f"Path traversal blocked for {guest_path!r}")
        return target

    async def create_sandbox(self, sandbox: dict[str, Any]) -> str:
        sandbox_id = sandbox["sandbox_id"]
        self._ensure_dirs(sandbox_id)
        self._active_handles.setdefault(sandbox_id, {})
        return str(self._sbx_root(sandbox_id))

    def _build_bwrap_argv(
        self,
        sandbox: dict[str, Any],
        command: list[str],
        cwd: str | None,
        env: dict[str, str],
    ) -> list[str]:
        sandbox_id = sandbox["sandbox_id"]
        work, tmp, home = self._ensure_dirs(sandbox_id)

        argv: list[str] = [self._bwrap, "--die-with-parent", "--new-session"]
        if self._can_unshare_pid:
            argv.append("--unshare-pid")
        if self._can_unshare_ipc:
            argv.append("--unshare-ipc")
        if self._can_unshare_uts:
            argv.extend(["--unshare-uts", "--hostname", sandbox_id[:63]])
        if not self._config.allow_network and self._can_unshare_net:
            argv.append("--unshare-net")

        # Read-only OS root + device/proc views, then isolate writable sandbox mounts.
        for ro_dir in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc", "/opt"):
            if os.path.exists(ro_dir):
                if os.path.islink(ro_dir):
                    argv.extend(["--symlink", os.readlink(ro_dir), ro_dir])
                else:
                    argv.extend(["--ro-bind", ro_dir, ro_dir])

        argv.extend(["--proc", "/proc", "--dev", "/dev"])
        argv.extend(["--bind", str(tmp), "/tmp"])
        argv.extend(["--bind", str(home), "/home/user"])
        argv.extend(["--bind", str(work), "/workspace"])

        # Attach session-scoped host mounts (e.g., read-only skills directory).
        for m in sandbox.get("mounts", []):
            src = m["source"]
            dst = m["target"]
            flag = "--ro-bind" if m.get("read_only", True) else "--bind"
            argv.extend([flag, src, dst])

        guest_cwd = cwd or "/workspace"
        if guest_cwd.startswith("/workspace") or guest_cwd.startswith("/tmp") or guest_cwd.startswith("/home/user"):
            argv.extend(["--chdir", guest_cwd])
        else:
            argv.extend(["--chdir", "/workspace"])

        # Strict clean environment: only safe baseline + ArcNave OCR/VLM endpoints + sandbox/command env.
        argv.append("--clearenv")
        merged_env: dict[str, str] = {
            "HOME": "/home/user",
            "USER": "user",
            "PATH": "/home/user/.opencode/bin:/home/user/.local/bin:/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "TMPDIR": "/tmp",
            "PYTHONUNBUFFERED": "1",
            "ARCSAND_SANDBOX_ID": sandbox_id,
            "ARCSAND_TEMPLATE": sandbox["template"],
            "CYBERARC_PADDLEOCRVL_SERVICE_URL": self._config.paddleocr_service_url,
            "CYBERARC_VLM_FALLBACK_URL": self._config.vlm_fallback_url,
            "CYBERARC_VLM_FALLBACK_KEY": self._config.vlm_fallback_key,
            "CYBERARC_VLM_FALLBACK_MODEL": self._config.vlm_fallback_model,
        }
        merged_env.update(sandbox.get("env", {}))
        merged_env.update(env)
        for k, v in merged_env.items():
            argv.extend(["--setenv", k, v])

        argv.append("--")
        argv.extend(command)
        return argv

    async def start_process(
        self,
        sandbox: dict[str, Any],
        process_id: str,
        command: list[str],
        cwd: str | None,
        env: dict[str, str],
    ) -> ProcessHandle:
        argv = self._build_bwrap_argv(sandbox, command, cwd, env)
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        handle = ProcessHandle(
            process_id=process_id,
            sandbox_id=sandbox["sandbox_id"],
            proc=proc,
            pid=proc.pid,
        )
        self._active_handles.setdefault(sandbox["sandbox_id"], {})[process_id] = handle
        return handle

    def unregister_process(self, sandbox_id: str, process_id: str) -> None:
        self._active_handles.get(sandbox_id, {}).pop(process_id, None)

    async def signal_process(self, handle: ProcessHandle, sig: str) -> None:
        signum = _SIGNAL_MAP.get(sig, signal.SIGTERM)
        try:
            os.killpg(handle.pid, signum)
        except ProcessLookupError:
            try:
                handle.proc.send_signal(signum)
            except ProcessLookupError:
                pass

    async def pause_sandbox(self, sandbox: dict[str, Any]) -> None:
        for handle in list(self._active_handles.get(sandbox["sandbox_id"], {}).values()):
            try:
                os.killpg(handle.pid, signal.SIGSTOP)
            except ProcessLookupError:
                pass

    async def resume_sandbox(self, sandbox: dict[str, Any]) -> None:
        for handle in list(self._active_handles.get(sandbox["sandbox_id"], {}).values()):
            try:
                os.killpg(handle.pid, signal.SIGCONT)
            except ProcessLookupError:
                pass

    async def suspend_sandbox(self, sandbox: dict[str, Any]) -> str:
        sandbox_id = sandbox["sandbox_id"]
        for handle in list(self._active_handles.get(sandbox_id, {}).values()):
            await self.signal_process(handle, "SIGKILL")
        self._active_handles.pop(sandbox_id, None)

        root = self._sbx_root(sandbox_id)
        snap = self._snapshot_path(sandbox_id)

        def _pack() -> None:
            tmp_snap = snap.with_suffix(".tar.gz.tmp")
            with tarfile.open(tmp_snap, "w:gz") as tf:
                for sub in ("workspace", "home"):
                    p = root / sub
                    if p.exists():
                        tf.add(p, arcname=sub)
            tmp_snap.replace(snap)
            if root.exists():
                shutil.rmtree(root, ignore_errors=True)

        await asyncio.to_thread(_pack)
        return str(snap)

    async def restore_sandbox(self, sandbox: dict[str, Any]) -> str:
        sandbox_id = sandbox["sandbox_id"]
        snap = self._snapshot_path(sandbox_id)
        root = self._sbx_root(sandbox_id)

        def _unpack() -> None:
            self._ensure_dirs(sandbox_id)
            if snap.exists():
                with tarfile.open(snap, "r:gz") as tf:
                    tf.extractall(path=root, filter="data")

        await asyncio.to_thread(_unpack)
        self._active_handles.setdefault(sandbox_id, {})
        return str(root)

    async def delete_sandbox(self, sandbox: dict[str, Any]) -> None:
        sandbox_id = sandbox["sandbox_id"]
        for handle in list(self._active_handles.get(sandbox_id, {}).values()):
            await self.signal_process(handle, "SIGKILL")
        self._active_handles.pop(sandbox_id, None)

        root = self._sbx_root(sandbox_id)
        snap = self._snapshot_path(sandbox_id)

        def _cleanup() -> None:
            if root.exists():
                shutil.rmtree(root, ignore_errors=True)
            snap.unlink(missing_ok=True)

        await asyncio.to_thread(_cleanup)

    async def write_file(self, sandbox: dict[str, Any], guest_path: str, data: bytes, mode: str | None = None) -> int:
        target = self._resolve_guest_path(sandbox["sandbox_id"], guest_path)

        def _write() -> int:
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_file = target.with_name(f".{target.name}.arcsand.tmp")
            tmp_file.write_bytes(data)
            if mode:
                os.chmod(tmp_file, int(mode, 8))
            tmp_file.replace(target)
            return len(data)

        return await asyncio.to_thread(_write)

    async def read_file(self, sandbox: dict[str, Any], guest_path: str) -> bytes:
        target = self._resolve_guest_path(sandbox["sandbox_id"], guest_path)
        if not target.is_file():
            raise FileNotFoundError(guest_path)
        return await asyncio.to_thread(target.read_bytes)

    async def list_dir(self, sandbox: dict[str, Any], guest_path: str) -> list[dict[str, Any]]:
        target = self._resolve_guest_path(sandbox["sandbox_id"], guest_path)
        if not target.is_dir():
            raise FileNotFoundError(guest_path)

        def _list() -> list[dict[str, Any]]:
            entries: list[dict[str, Any]] = []
            for item in sorted(target.iterdir(), key=lambda p: p.name):
                st = item.lstat()
                entries.append(
                    {
                        "name": item.name,
                        "type": "dir" if item.is_dir() else ("symlink" if item.is_symlink() else "file"),
                        "size": st.st_size,
                        "mode": oct(st.st_mode & 0o777),
                    }
                )
            return entries

        return await asyncio.to_thread(_list)

    async def mkdir(self, sandbox: dict[str, Any], guest_path: str) -> None:
        target = self._resolve_guest_path(sandbox["sandbox_id"], guest_path)
        await asyncio.to_thread(target.mkdir, parents=True, exist_ok=True)

    async def remove_path(self, sandbox: dict[str, Any], guest_path: str, recursive: bool = False) -> None:
        target = self._resolve_guest_path(sandbox["sandbox_id"], guest_path)
        work, tmp, home = self._ensure_dirs(sandbox["sandbox_id"])
        if target in {work.resolve(), tmp.resolve(), home.resolve()}:
            raise PermissionError("Cannot remove sandbox root directory")

        def _rm() -> None:
            if not target.exists() and not target.is_symlink():
                raise FileNotFoundError(guest_path)
            if target.is_dir() and not target.is_symlink():
                if recursive:
                    shutil.rmtree(target)
                else:
                    target.rmdir()
            else:
                target.unlink()

        await asyncio.to_thread(_rm)
