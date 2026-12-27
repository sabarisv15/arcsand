"""Hardened Docker container backend for macOS (Mac Studio), Windows Docker Desktop, and Linux."""

from __future__ import annotations

import asyncio
import base64
import json
import shutil
from typing import Any

from ..config import ArcSandConfig
from .base import ProcessHandle, RuntimeBackend


class DockerBackend(RuntimeBackend):
    """Provisions one isolated hardened container per sandbox using built ArcSand templates."""

    name = "docker"

    def __init__(self, config: ArcSandConfig) -> None:
        self._config = config
        self._docker = shutil.which("docker")
        if not self._docker:
            raise RuntimeError("`docker` binary not found in PATH")

    async def _run_docker(self, *args: str, input_bytes: bytes | None = None) -> bytes:
        proc = await asyncio.create_subprocess_exec(
            self._docker,
            *args,
            stdin=asyncio.subprocess.PIPE if input_bytes is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate(input=input_bytes)
        if proc.returncode != 0:
            raise RuntimeError(f"docker {' '.join(args[:3])} failed: {stderr.decode('utf-8', 'replace').strip()}")
        return stdout

    def _container_name(self, sandbox_id: str) -> str:
        return f"arcsand-{sandbox_id}"

    def _snapshot_image(self, sandbox_id: str) -> str:
        return f"arcsand-snap:{sandbox_id.lower()}"

    async def _start_container(self, sandbox: dict[str, Any], image: str) -> str:
        cname = self._container_name(sandbox["sandbox_id"])
        res = sandbox.get("resources") or {}
        vcpu = str(res.get("vcpu") or 2)
        mem_mib = str(res.get("memory_mib") or 2048)
        net = "bridge" if self._config.allow_network else self._config.docker_network

        args = [
            "run",
            "-d",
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
            "/home/user/workspace",
            "-e",
            f"ARCSAND_SANDBOX_ID={sandbox['sandbox_id']}",
            "-e",
            f"CYBERARC_PADDLEOCRVL_SERVICE_URL={self._config.paddleocr_service_url}",
            "-e",
            f"CYBERARC_VLM_FALLBACK_URL={self._config.vlm_fallback_url}",
            "-e",
            f"CYBERARC_VLM_FALLBACK_KEY={self._config.vlm_fallback_key}",
            "-e",
            f"CYBERARC_VLM_FALLBACK_MODEL={self._config.vlm_fallback_model}",
        ]
        for k, v in sandbox.get("env", {}).items():
            args.extend(["-e", f"{k}={v}"])
        for m in sandbox.get("mounts", []):
            mode = "ro" if m.get("read_only", True) else "rw"
            args.extend(["-v", f"{m['source']}:{m['target']}:{mode}"])
        args.extend([image, "sleep", "infinity"])
        await self._run_docker(*args)
        return cname

    async def create_sandbox(self, sandbox: dict[str, Any]) -> str:
        return await self._start_container(sandbox, sandbox["template"])

    async def start_process(
        self,
        sandbox: dict[str, Any],
        process_id: str,
        command: list[str],
        cwd: str | None,
        env: dict[str, str],
    ) -> ProcessHandle:
        cname = sandbox.get("backend_ref") or self._container_name(sandbox["sandbox_id"])
        args = [self._docker, "exec", "-i"]
        if cwd:
            args.extend(["-w", cwd])
        for k, v in env.items():
            args.extend(["-e", f"{k}={v}"])
        args.append(cname)
        args.extend(command)
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        return ProcessHandle(
            process_id=process_id,
            sandbox_id=sandbox["sandbox_id"],
            proc=proc,
            pid=proc.pid,
        )

    async def signal_process(self, handle: ProcessHandle, sig: str) -> None:
        if sig == "SIGKILL":
            handle.proc.kill()
        else:
            handle.proc.terminate()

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

    async def write_file(self, sandbox: dict[str, Any], guest_path: str, data: bytes, mode: str | None = None) -> int:
        cname = sandbox.get("backend_ref") or self._container_name(sandbox["sandbox_id"])
        b64 = base64.b64encode(data).decode("ascii")
        py = (
            "import base64, os, pathlib, sys; "
            "p = pathlib.Path(sys.argv[1]); p.parent.mkdir(parents=True, exist_ok=True); "
            "p.write_bytes(base64.b64decode(sys.stdin.read())); "
            "os.chmod(p, int(sys.argv[2], 8)) if sys.argv[2] else None"
        )
        await self._run_docker("exec", "-i", cname, "python3", "-c", py, guest_path, mode or "", input_bytes=b64.encode())
        return len(data)

    async def read_file(self, sandbox: dict[str, Any], guest_path: str) -> bytes:
        cname = sandbox.get("backend_ref") or self._container_name(sandbox["sandbox_id"])
        py = "import pathlib, sys; sys.stdout.buffer.write(pathlib.Path(sys.argv[1]).read_bytes())"
        return await self._run_docker("exec", cname, "python3", "-c", py, guest_path)

    async def list_dir(self, sandbox: dict[str, Any], guest_path: str) -> list[dict[str, Any]]:
        cname = sandbox.get("backend_ref") or self._container_name(sandbox["sandbox_id"])
        py = (
            "import json, pathlib, sys; p = pathlib.Path(sys.argv[1]); "
            "print(json.dumps([{'name': c.name, 'type': 'dir' if c.is_dir() else 'file', "
            "'size': c.lstat().st_size, 'mode': oct(c.lstat().st_mode & 0o777)} "
            "for c in sorted(p.iterdir(), key=lambda x: x.name)]))"
        )
        raw = await self._run_docker("exec", cname, "python3", "-c", py, guest_path)
        return json.loads(raw.decode("utf-8"))

    async def mkdir(self, sandbox: dict[str, Any], guest_path: str) -> None:
        cname = sandbox.get("backend_ref") or self._container_name(sandbox["sandbox_id"])
        await self._run_docker("exec", cname, "mkdir", "-p", guest_path)

    async def remove_path(self, sandbox: dict[str, Any], guest_path: str, recursive: bool = False) -> None:
        cname = sandbox.get("backend_ref") or self._container_name(sandbox["sandbox_id"])
        flag = "-rf" if recursive else "-f"
        await self._run_docker("exec", cname, "rm", flag, guest_path)
