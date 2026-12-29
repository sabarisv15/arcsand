"""Hardened Docker container backend for macOS (Mac Studio), Windows Docker Desktop, and Linux."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import posixpath
import shutil
import time
from typing import Any

from ..config import SANDBOX_WORKDIR, SANDBOX_WRITABLE_ROOTS, ArcSandConfig
from .base import ProcessHandle, RuntimeBackend

_log = logging.getLogger("arcsand.docker")

_DOCKER_PROBE_TIMEOUT_SECS = 8.0
_SIGNAL_TIMEOUT_SECS = 10.0
_READINESS_TTL_SECS = 10.0
_GUEST_PID_DIR = "/tmp"
_EXIT_NOT_FOUND = 44

# Records the in-container PID of the workload, then replaces the shell with it so the PID
# stays valid for the lifetime of the command.
_EXEC_WRAPPER = 'echo "$$" > "$0" && exec "$@"'

# Delivers a signal to the recorded workload and all of its descendants inside the container.
# $0 = pid file, $1 = signal name without the SIG prefix.
_SIGNAL_SCRIPT = (
    'pid="$(cat "$0" 2>/dev/null)"; [ -n "$pid" ] || exit 3; '
    'tree() { for c in $(cat "/proc/$1/task/$1/children" 2>/dev/null); do tree "$c"; done; echo "$1"; }; '
    'kill -s "$1" $(tree "$pid") 2>/dev/null; '
    'kill -s "$1" "$pid" 2>/dev/null; exit 0'
)

_SIGNALS = {"SIGTERM": "TERM", "SIGKILL": "KILL", "SIGINT": "INT", "SIGHUP": "HUP", "SIGQUIT": "QUIT"}


class DockerCommandError(RuntimeError):
    """A docker CLI invocation exited non-zero (``returncode`` is the CLI / in-container exit code)."""

    def __init__(self, message: str, returncode: int | None = None) -> None:
        super().__init__(message)
        self.returncode = returncode


def _is_within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


class DockerBackend(RuntimeBackend):
    """Provisions one isolated hardened container per sandbox using built ArcSand templates."""

    name = "docker"

    def __init__(self, config: ArcSandConfig) -> None:
        self._config = config
        self._docker = shutil.which("docker")
        if not self._docker:
            raise RuntimeError("`docker` binary not found in PATH")
        self._readiness_cache: tuple[float, dict[str, Any]] | None = None

    async def _run_docker(
        self,
        *args: str,
        input_bytes: bytes | None = None,
        timeout: float | None = None,
    ) -> bytes:
        proc = await asyncio.create_subprocess_exec(
            self._docker,
            *args,
            stdin=asyncio.subprocess.PIPE if input_bytes is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(input=input_bytes), timeout=timeout)
        except asyncio.TimeoutError as exc:
            proc.kill()
            await proc.wait()
            raise DockerCommandError(f"docker {' '.join(args[:3])} timed out after {timeout}s") from exc
        if proc.returncode != 0:
            raise DockerCommandError(
                f"docker {' '.join(args[:3])} failed: {stderr.decode('utf-8', 'replace').strip()}",
                proc.returncode,
            )
        return stdout

    def _container_name(self, sandbox_id: str) -> str:
        return f"arcsand-{sandbox_id}"

    def _snapshot_image(self, sandbox_id: str) -> str:
        return f"arcsand-snap:{sandbox_id.lower()}"

    async def readiness(self, template_images: list[str] | None = None) -> dict[str, Any]:
        """Ready when the Docker daemon answers and at least one template image is loaded."""
        now = time.monotonic()
        if self._readiness_cache and now - self._readiness_cache[0] < _READINESS_TTL_SECS:
            return self._readiness_cache[1]

        reasons: list[str] = []
        server_version = ""
        daemon_ok = False
        try:
            out = await self._run_docker(
                "version", "--format", "{{.Server.Version}}", timeout=_DOCKER_PROBE_TIMEOUT_SECS
            )
            server_version = out.decode("utf-8", "replace").strip()
            daemon_ok = bool(server_version)
            if not daemon_ok:
                reasons.append("docker daemon returned no server version")
        except Exception as exc:  # noqa: BLE001 - reported as a readiness diagnostic
            reasons.append(f"docker daemon unreachable: {exc}")

        available: list[str] = []
        missing: list[str] = []
        wanted = list(template_images or [])
        if daemon_ok:
            for image in wanted:
                try:
                    await self._run_docker("image", "inspect", "--format", "{{.Id}}", image, timeout=_DOCKER_PROBE_TIMEOUT_SECS)
                    available.append(image)
                except Exception:  # noqa: BLE001 - a missing image is the diagnostic
                    missing.append(image)
            if wanted and not available:
                reasons.append(
                    "no ArcSand template image is loaded "
                    f"(missing: {', '.join(missing)}); run scripts/build-templates.sh or load the offline image archives"
                )

        report = {
            "ready": not reasons,
            "checks": {
                "docker_path": self._docker,
                "daemon_reachable": daemon_ok,
                "server_version": server_version,
                "template_images_available": available,
                "template_images_missing": missing,
            },
            "reasons": reasons,
        }
        self._readiness_cache = (time.monotonic(), report)
        return report

    def _run_args(self, sandbox: dict[str, Any], image: str) -> list[str]:
        cname = self._container_name(sandbox["sandbox_id"])
        res = sandbox.get("resources") or {}
        vcpu = str(res.get("vcpu") or 2)
        mem_mib = str(res.get("memory_mib") or 2048)
        net = "bridge" if self._config.allow_network else self._config.docker_network

        args = [
            "run",
            "-d",
            # Images are always local (built templates or committed snapshots); never pull.
            "--pull=never",
            "--init",
            "--name",
            cname,
            "--hostname",
            sandbox["sandbox_id"][:63],
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--pids-limit=256",
            f"--cpus={vcpu}",
            f"--memory={mem_mib}m",
            f"--network={net}",
            "--workdir",
            SANDBOX_WORKDIR,
            "-e",
            f"ARCSAND_SANDBOX_ID={sandbox['sandbox_id']}",
            "-e",
            f"ARCSAND_TEMPLATE={sandbox['template']}",
        ]
        for k, v in self._config.sandbox_service_env().items():
            args.extend(["-e", f"{k}={v}"])
        for k, v in sandbox.get("env", {}).items():
            args.extend(["-e", f"{k}={v}"])
        for m in sandbox.get("mounts", []):
            mode = "ro" if m.get("read_only", True) else "rw"
            args.extend(["-v", f"{m['source']}:{m['target']}:{mode}"])
        args.extend([image, "sleep", "infinity"])
        return args

    async def _start_container(self, sandbox: dict[str, Any], image: str) -> str:
        await self._run_docker(*self._run_args(sandbox, image))
        return self._container_name(sandbox["sandbox_id"])

    async def create_sandbox(self, sandbox: dict[str, Any]) -> str:
        return await self._start_container(sandbox, sandbox["template"])

    def _guest_pid_file(self, process_id: str) -> str:
        return f"{_GUEST_PID_DIR}/.arcsand-{process_id}.pid"

    def _exec_args(
        self,
        cname: str,
        process_id: str,
        command: list[str],
        cwd: str | None,
        env: dict[str, str],
    ) -> list[str]:
        args = ["exec", "-w", posixpath.normpath(cwd) if cwd else SANDBOX_WORKDIR]
        for k, v in env.items():
            args.extend(["-e", f"{k}={v}"])
        args.append(cname)
        args.extend(["/bin/sh", "-c", _EXEC_WRAPPER, self._guest_pid_file(process_id)])
        args.extend(command)
        return args

    async def start_process(
        self,
        sandbox: dict[str, Any],
        process_id: str,
        command: list[str],
        cwd: str | None,
        env: dict[str, str],
    ) -> ProcessHandle:
        cname = sandbox.get("backend_ref") or self._container_name(sandbox["sandbox_id"])
        proc = await asyncio.create_subprocess_exec(
            self._docker,
            *self._exec_args(cname, process_id, command, cwd, env),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        return ProcessHandle(
            process_id=process_id,
            sandbox_id=sandbox["sandbox_id"],
            proc=proc,
            pid=proc.pid,
            backend_ref=cname,
            guest_pid_file=self._guest_pid_file(process_id),
        )

    def _signal_args(self, handle: ProcessHandle, sig: str) -> list[str]:
        if sig not in _SIGNALS:
            raise ValueError(f"Unsupported signal {sig!r}")
        if not handle.backend_ref or not handle.guest_pid_file:
            raise RuntimeError("process handle has no container reference")
        return ["exec", handle.backend_ref, "/bin/sh", "-c", _SIGNAL_SCRIPT, handle.guest_pid_file, _SIGNALS[sig]]

    async def signal_process(self, handle: ProcessHandle, sig: str) -> None:
        """Signal the workload inside the container.

        Killing only the local `docker exec` client would leave the in-container process running,
        so the signal is delivered to the recorded in-container PID and its descendants. The local
        client is only torn down when the container cannot be reached at all.
        """
        args = self._signal_args(handle, sig)
        try:
            await self._run_docker(*args, timeout=_SIGNAL_TIMEOUT_SECS)
        except RuntimeError as exc:
            _log.warning("in-container %s for %s failed (%s); stopping the local exec client", sig, handle.process_id, exc)
            if handle.proc.returncode is None:
                if sig == "SIGKILL":
                    handle.proc.kill()
                else:
                    handle.proc.terminate()

    def unregister_process(self, sandbox_id: str, process_id: str) -> None:
        """Best-effort removal of the in-container PID file once the command has exited."""
        cname = self._container_name(sandbox_id)
        pid_file = self._guest_pid_file(process_id)

        async def _cleanup() -> None:
            try:
                await self._run_docker("exec", cname, "rm", "-f", pid_file, timeout=_SIGNAL_TIMEOUT_SECS)
            except RuntimeError:
                pass

        try:
            asyncio.get_running_loop().create_task(_cleanup())
        except RuntimeError:
            pass

    async def pause_sandbox(self, sandbox: dict[str, Any]) -> None:
        cname = sandbox.get("backend_ref") or self._container_name(sandbox["sandbox_id"])
        await self._run_docker("pause", cname)

    async def resume_sandbox(self, sandbox: dict[str, Any]) -> None:
        cname = sandbox.get("backend_ref") or self._container_name(sandbox["sandbox_id"])
        await self._run_docker("unpause", cname)

    async def suspend_sandbox(self, sandbox: dict[str, Any]) -> str:
        cname = sandbox.get("backend_ref") or self._container_name(sandbox["sandbox_id"])
        snap_img = self._snapshot_image(sandbox["sandbox_id"])
        await self._run_docker("commit", cname, snap_img)
        await self._run_docker("rm", "-f", cname)
        return snap_img

    async def restore_sandbox(self, sandbox: dict[str, Any]) -> str:
        snap_img = self._snapshot_image(sandbox["sandbox_id"])
        return await self._start_container(sandbox, snap_img)

    async def delete_sandbox(self, sandbox: dict[str, Any]) -> None:
        cname = self._container_name(sandbox["sandbox_id"])
        snap_img = self._snapshot_image(sandbox["sandbox_id"])
        for cmd in (("rm", "-f", cname), ("rmi", "-f", snap_img)):
            try:
                await self._run_docker(*cmd)
            except RuntimeError:
                pass

    def _guest_path(self, guest_path: str) -> str:
        """Normalize a guest path to the same writable roots the Bubblewrap backend exposes."""
        raw = guest_path.strip()
        if not raw:
            raise ValueError("Empty path")
        resolved = posixpath.normpath(raw if raw.startswith("/") else posixpath.join(SANDBOX_WORKDIR, raw))
        if not any(_is_within(resolved, root) for root in SANDBOX_WRITABLE_ROOTS):
            raise PermissionError(
                f"Path {guest_path!r} is outside writable sandbox roots ({', '.join(SANDBOX_WRITABLE_ROOTS)})"
            )
        return resolved

    async def write_file(self, sandbox: dict[str, Any], guest_path: str, data: bytes, mode: str | None = None) -> int:
        cname = sandbox.get("backend_ref") or self._container_name(sandbox["sandbox_id"])
        path = self._guest_path(guest_path)
        b64 = base64.b64encode(data).decode("ascii")
        py = (
            "import base64, os, pathlib, sys; "
            "p = pathlib.Path(sys.argv[1]); p.parent.mkdir(parents=True, exist_ok=True); "
            "p.write_bytes(base64.b64decode(sys.stdin.read())); "
            "os.chmod(p, int(sys.argv[2], 8)) if sys.argv[2] else None"
        )
        await self._run_docker("exec", "-i", cname, "python3", "-c", py, path, mode or "", input_bytes=b64.encode())
        return len(data)

    async def read_file(self, sandbox: dict[str, Any], guest_path: str) -> bytes:
        cname = sandbox.get("backend_ref") or self._container_name(sandbox["sandbox_id"])
        path = self._guest_path(guest_path)
        py = (
            "import pathlib, sys; p = pathlib.Path(sys.argv[1]); "
            f"sys.exit({_EXIT_NOT_FOUND}) if not p.is_file() else sys.stdout.buffer.write(p.read_bytes())"
        )
        try:
            return await self._run_docker("exec", cname, "python3", "-c", py, path)
        except DockerCommandError as exc:
            if exc.returncode == _EXIT_NOT_FOUND:
                raise FileNotFoundError(guest_path) from exc
            raise

    async def list_dir(self, sandbox: dict[str, Any], guest_path: str) -> list[dict[str, Any]]:
        cname = sandbox.get("backend_ref") or self._container_name(sandbox["sandbox_id"])
        path = self._guest_path(guest_path)
        py = (
            "import json, pathlib, sys; p = pathlib.Path(sys.argv[1]); "
            f"p.is_dir() or sys.exit({_EXIT_NOT_FOUND}); "
            "print(json.dumps([{'name': c.name, "
            "'type': 'dir' if c.is_dir() else ('symlink' if c.is_symlink() else 'file'), "
            "'size': c.lstat().st_size, 'mode': oct(c.lstat().st_mode & 0o777)} "
            "for c in sorted(p.iterdir(), key=lambda x: x.name)]))"
        )
        try:
            raw = await self._run_docker("exec", cname, "python3", "-c", py, path)
        except DockerCommandError as exc:
            if exc.returncode == _EXIT_NOT_FOUND:
                raise FileNotFoundError(guest_path) from exc
            raise
        return json.loads(raw.decode("utf-8"))

    async def mkdir(self, sandbox: dict[str, Any], guest_path: str) -> None:
        cname = sandbox.get("backend_ref") or self._container_name(sandbox["sandbox_id"])
        await self._run_docker("exec", cname, "mkdir", "-p", "--", self._guest_path(guest_path))

    async def remove_path(self, sandbox: dict[str, Any], guest_path: str, recursive: bool = False) -> None:
        cname = sandbox.get("backend_ref") or self._container_name(sandbox["sandbox_id"])
        path = self._guest_path(guest_path)
        if path in SANDBOX_WRITABLE_ROOTS:
            raise PermissionError("Cannot remove sandbox root directory")
        script = (
            f'[ -e "$0" ] || [ -L "$0" ] || exit {_EXIT_NOT_FOUND}; '
            'if [ -d "$0" ] && [ ! -L "$0" ]; then '
            'if [ "$1" = 1 ]; then rm -rf -- "$0"; else rmdir -- "$0"; fi; '
            'else rm -f -- "$0"; fi'
        )
        try:
            await self._run_docker("exec", cname, "/bin/sh", "-c", script, path, "1" if recursive else "0")
        except DockerCommandError as exc:
            if exc.returncode == _EXIT_NOT_FOUND:
                raise FileNotFoundError(guest_path) from exc
            raise
