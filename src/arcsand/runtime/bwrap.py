"""Bubblewrap (`bwrap`) per-sandbox namespace isolation backend for Linux & WSL2."""

from __future__ import annotations

import asyncio
import os
import posixpath
import shutil
import signal
import subprocess
import tarfile
import time
from pathlib import Path
from typing import Any

from ..config import SANDBOX_WORKDIR, SANDBOX_WRITABLE_ROOTS, ArcSandConfig
from .base import ProcessHandle, RuntimeBackend

_SIGNAL_MAP = {
    "SIGTERM": signal.SIGTERM,
    "SIGKILL": signal.SIGKILL,
    "SIGINT": signal.SIGINT,
    "SIGHUP": signal.SIGHUP,
}


# Read-only OS runtime directories every sandbox needs to execute binaries.
_OS_RO_DIRS = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/libx32")

# Non-secret /etc entries bound read-only. The rest of /etc (shadow, sudoers, ssh host keys,
# service credentials, ...) is never visible; passwd and group are synthesized per sandbox.
_ETC_RO_PATHS = (
    "/etc/alternatives",
    "/etc/bash.bashrc",
    "/etc/ca-certificates",
    "/etc/ca-certificates.conf",
    "/etc/fonts",
    "/etc/host.conf",
    "/etc/hosts",
    "/etc/ld.so.cache",
    "/etc/ld.so.conf",
    "/etc/ld.so.conf.d",
    "/etc/libreoffice",
    "/etc/localtime",
    "/etc/mime.types",
    "/etc/nsswitch.conf",
    "/etc/os-release",
    "/etc/pki",
    "/etc/profile",
    "/etc/profile.d",
    "/etc/python3",
    "/etc/resolv.conf",
    "/etc/ssl",
    "/etc/timezone",
)

# Host locations that may never be exposed through ARCSAND_BWRAP_RO_BINDS.
_FORBIDDEN_RO_BIND_ROOTS = ("/etc", "/root", "/proc", "/sys", "/dev", "/run", "/var/run", "/boot")

_READINESS_TTL_SECS = 10.0


class BwrapIsolationError(RuntimeError):
    """Raised when Bubblewrap cannot provide the required namespace isolation."""


def _is_within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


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
        self._readiness_cache: tuple[float, dict[str, Any]] | None = None
        self._extra_ro_binds = self._validate_extra_ro_binds(config.bwrap_ro_binds)
        self._probe_namespaces()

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

    def _probe_namespaces(self) -> None:
        self._can_unshare_pid = self._probe_flag(["--unshare-pid"])
        self._can_unshare_ipc = self._probe_flag(["--unshare-ipc"])
        self._can_unshare_uts = self._probe_flag(["--unshare-uts"])
        self._can_unshare_net = self._probe_flag(["--unshare-net"])
        self._readiness_cache = None

    def _validate_extra_ro_binds(self, paths: tuple[Path, ...]) -> tuple[str, ...]:
        accepted: list[str] = []
        data_dir = str(self._config.data_dir)
        for p in paths:
            real = str(p)
            if real == "/" or any(_is_within(real, root) for root in _FORBIDDEN_RO_BIND_ROOTS):
                raise ValueError(f"ARCSAND_BWRAP_RO_BINDS entry {real!r} exposes a protected host path")
            if _is_within(real, data_dir) or _is_within(data_dir, real):
                raise ValueError(f"ARCSAND_BWRAP_RO_BINDS entry {real!r} overlaps the ArcSand data directory")
            if any(_is_within(root, real) for root in SANDBOX_WRITABLE_ROOTS):
                raise ValueError(
                    f"ARCSAND_BWRAP_RO_BINDS entry {real!r} would shadow a writable sandbox root "
                    f"({', '.join(SANDBOX_WRITABLE_ROOTS)})"
                )
            if not p.is_dir():
                raise ValueError(f"ARCSAND_BWRAP_RO_BINDS entry {real!r} is not an existing directory")
            accepted.append(real)
        return tuple(accepted)

    def missing_isolation(self) -> list[str]:
        """Namespaces this host cannot create but the configured policy requires."""
        missing: list[str] = []
        if not self._can_unshare_pid:
            missing.append("pid")
        if not self._can_unshare_ipc:
            missing.append("ipc")
        if not self._can_unshare_uts:
            missing.append("uts")
        if not self._config.allow_network and not self._can_unshare_net:
            missing.append("net")
        return missing

    def _require_isolation(self) -> None:
        missing = self.missing_isolation()
        if missing and not self._config.allow_degraded_bwrap:
            raise BwrapIsolationError(
                "Bubblewrap cannot create the required namespaces on this host "
                f"(missing: {', '.join(missing)}). Refusing to run with weaker isolation; fix the host "
                "(unprivileged user namespaces) or set ARCSAND_ALLOW_DEGRADED_BWRAP=1 to accept the risk."
            )

    async def readiness(self) -> dict[str, Any]:
        now = time.monotonic()
        if self._readiness_cache and now - self._readiness_cache[0] < _READINESS_TTL_SECS:
            return self._readiness_cache[1]

        def _probe() -> dict[str, Any]:
            self._probe_namespaces()
            missing = self.missing_isolation()
            reasons: list[str] = []
            executes = False
            detail = ""
            try:
                argv = self._isolation_argv("readyz")
                argv.extend(self._os_bind_argv())
                argv.extend(["--proc", "/proc", "--dev", "/dev", "--clearenv", "--", "/bin/true"])
                res = subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=10, check=False)
                executes = res.returncode == 0
                detail = res.stderr.decode("utf-8", "replace").strip()[:500]
            except Exception as exc:  # noqa: BLE001 - reported as a readiness diagnostic
                detail = str(exc)
            if not executes:
                reasons.append(f"bwrap could not start an isolated process: {detail or 'unknown error'}")
            if missing and not self._config.allow_degraded_bwrap:
                reasons.append(
                    f"required namespaces unavailable: {', '.join(missing)} "
                    "(set ARCSAND_ALLOW_DEGRADED_BWRAP=1 to accept weaker isolation)"
                )
            return {
                "ready": not reasons,
                "checks": {
                    "bwrap_path": self._bwrap,
                    "bwrap_executes": executes,
                    "namespaces": {
                        "pid": self._can_unshare_pid,
                        "ipc": self._can_unshare_ipc,
                        "uts": self._can_unshare_uts,
                        "net": self._can_unshare_net,
                    },
                    "missing_isolation": missing,
                    "degraded_allowed": self._config.allow_degraded_bwrap,
                    "network_allowed": self._config.allow_network,
                },
                "reasons": reasons,
            }

        report = await asyncio.to_thread(_probe)
        self._readiness_cache = (time.monotonic(), report)
        return report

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

    def _identity_files(self, sandbox_id: str) -> tuple[Path, Path]:
        """Synthesized passwd/group so the sandbox never sees the host's account database."""
        etc = self._sbx_root(sandbox_id) / "etc"
        etc.mkdir(parents=True, exist_ok=True)
        uid, gid = os.getuid(), os.getgid()
        passwd = etc / "passwd"
        group = etc / "group"
        passwd_text = (
            "root:x:0:0:root:/root:/usr/sbin/nologin\n"
            f"user:x:{uid}:{gid}:ArcSand sandbox user:/home/user:/bin/bash\n"
            "nobody:x:65534:65534:nobody:/nonexistent:/usr/sbin/nologin\n"
        )
        group_text = f"root:x:0:\nuser:x:{gid}:\nnogroup:x:65534:\n"
        if not passwd.is_file() or passwd.read_text(encoding="utf-8") != passwd_text:
            passwd.write_text(passwd_text, encoding="utf-8")
        if not group.is_file() or group.read_text(encoding="utf-8") != group_text:
            group.write_text(group_text, encoding="utf-8")
        return passwd, group

    def _isolation_argv(self, hostname: str) -> list[str]:
        argv: list[str] = [self._bwrap, "--die-with-parent", "--new-session"]
        if self._can_unshare_pid:
            argv.append("--unshare-pid")
        if self._can_unshare_ipc:
            argv.append("--unshare-ipc")
        if self._can_unshare_uts:
            argv.extend(["--unshare-uts", "--hostname", hostname[:63]])
        if not self._config.allow_network and self._can_unshare_net:
            argv.append("--unshare-net")
        return argv

    def _os_bind_argv(self) -> list[str]:
        argv: list[str] = []
        for ro_dir in _OS_RO_DIRS:
            if os.path.islink(ro_dir):
                argv.extend(["--symlink", os.readlink(ro_dir), ro_dir])
            elif os.path.isdir(ro_dir):
                argv.extend(["--ro-bind", ro_dir, ro_dir])
        for etc_path in _ETC_RO_PATHS:
            if os.path.exists(etc_path):
                argv.extend(["--ro-bind", etc_path, etc_path])
        return argv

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
        self._require_isolation()
        sandbox_id = sandbox["sandbox_id"]
        self._ensure_dirs(sandbox_id)
        self._identity_files(sandbox_id)
        self._active_handles.setdefault(sandbox_id, {})
        return str(self._sbx_root(sandbox_id))

    def _build_bwrap_argv(
        self,
        sandbox: dict[str, Any],
        command: list[str],
        cwd: str | None,
        env: dict[str, str],
    ) -> list[str]:
        self._require_isolation()
        sandbox_id = sandbox["sandbox_id"]
        work, tmp, home = self._ensure_dirs(sandbox_id)
        passwd, group = self._identity_files(sandbox_id)

        argv = self._isolation_argv(sandbox_id)

        # Read-only OS runtime + an allowlist of non-secret /etc entries, then device/proc views
        # and the isolated writable sandbox mounts. /etc/shadow, /opt, /home, /root and /var are
        # never bound.
        argv.extend(self._os_bind_argv())
        argv.extend(["--ro-bind", str(passwd), "/etc/passwd", "--ro-bind", str(group), "/etc/group"])

        argv.extend(["--proc", "/proc", "--dev", "/dev"])
        argv.extend(["--bind", str(tmp), "/tmp"])
        argv.extend(["--bind", str(home), "/home/user"])
        argv.extend(["--bind", str(work), SANDBOX_WORKDIR])

        # Operator-approved read-only tool directories (ARCSAND_BWRAP_RO_BINDS), layered after
        # the writable roots so entries below them stay visible.
        for extra in self._extra_ro_binds:
            argv.extend(["--ro-bind", extra, extra])

        # Attach session-scoped host mounts (e.g., read-only skills directory).
        for m in sandbox.get("mounts", []):
            src = m["source"]
            dst = m["target"]
            flag = "--ro-bind" if m.get("read_only", True) else "--bind"
            argv.extend([flag, src, dst])

        # The working directory must live under a writable root or an attached mount.
        cwd_roots = (*SANDBOX_WRITABLE_ROOTS, *(m["target"] for m in sandbox.get("mounts", [])))
        guest_cwd = posixpath.normpath(cwd) if cwd else SANDBOX_WORKDIR
        if not any(_is_within(guest_cwd, root) for root in cwd_roots):
            guest_cwd = SANDBOX_WORKDIR
        argv.extend(["--chdir", guest_cwd])

        # Strict clean environment: only safe baseline + OCR/VLM endpoints + sandbox/command env.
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
        }
        merged_env.update(self._config.sandbox_service_env())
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
