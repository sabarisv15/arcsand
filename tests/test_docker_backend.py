"""Docker backend tests that need no Docker daemon.

* ``DockerCommandGenerationTests`` mocks ``asyncio.create_subprocess_exec`` and asserts the exact
  docker argv the backend generates (hardening flags, /workspace, signals, readiness probes).
* ``DockerApiContractTests`` runs the real HTTP API against a fake ``docker`` CLI that executes
  ``docker exec`` as local child processes, proving that signals and timeouts reach the workload
  inside the container instead of only the local ``docker exec`` client.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from support import (
    LiveServer,
    fake_docker_calls,
    install_fake_docker,
    make_config,
    pid_alive,
)

from arcsand.runtime import docker_backend as docker_mod
from arcsand.runtime.base import ProcessHandle
from arcsand.runtime.docker_backend import DockerBackend, DockerCommandError
from arcsand_client import ArcSandClient


class _FakeProc:
    def __init__(self, returncode: int = 0, stdout: bytes = b"", stderr: bytes = b"") -> None:
        self.returncode: int | None = returncode
        self._stdout = stdout
        self._stderr = stderr
        self.pid = 4242
        self.killed = False
        self.terminated = False
        self.stdout = None
        self.stderr = None

    async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:  # noqa: A002
        self.input = input
        return self._stdout, self._stderr

    async def wait(self) -> int:
        return int(self.returncode or 0)

    def kill(self) -> None:
        self.killed = True

    def terminate(self) -> None:
        self.terminated = True


class _Recorder:
    """Stands in for asyncio.create_subprocess_exec and records every argv."""

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.responses: list[_FakeProc] = []
        self.default = lambda argv: _FakeProc()

    async def __call__(self, *argv: str, **_kwargs: object) -> _FakeProc:
        self.calls.append(list(argv))
        if self.responses:
            return self.responses.pop(0)
        return self.default(list(argv))


SANDBOX = {
    "sandbox_id": "sbx_0123456789abcdef01234567",
    "template": "arcsand-general:latest",
    "resources": {"vcpu": 3, "memory_mib": 1024, "disk_mib": None},
    "env": {"SBX_ENV": "one"},
    "mounts": [{"source": "/srv/skills", "target": "/home/user/.config/opencode/skills", "read_only": True}],
    "backend_ref": "arcsand-sbx_0123456789abcdef01234567",
}
CNAME = "arcsand-sbx_0123456789abcdef01234567"


class DockerCommandGenerationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="arcsand-docker-unit-")
        self.addCleanup(self.tmp.cleanup)
        self.rec = _Recorder()
        which = mock.patch.object(docker_mod.shutil, "which", return_value="/usr/bin/docker")
        spawn = mock.patch.object(docker_mod.asyncio, "create_subprocess_exec", self.rec)
        which.start()
        spawn.start()
        self.addCleanup(which.stop)
        self.addCleanup(spawn.stop)

    def _backend(self, **overrides: object) -> DockerBackend:
        return DockerBackend(make_config(Path(self.tmp.name), backend="docker", **overrides))

    def _handle(self, proc: _FakeProc | None = None) -> ProcessHandle:
        return ProcessHandle(
            process_id="proc_abc",
            sandbox_id=SANDBOX["sandbox_id"],
            proc=proc or _FakeProc(returncode=None),  # type: ignore[arg-type]
            pid=4242,
            backend_ref=CNAME,
            guest_pid_file="/tmp/.arcsand-proc_abc.pid",
        )

    async def test_missing_docker_binary_is_a_clear_error(self) -> None:
        with mock.patch.object(docker_mod.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "docker"):
                DockerBackend(make_config(Path(self.tmp.name), backend="docker"))

    async def test_create_sandbox_runs_a_hardened_local_only_container(self) -> None:
        backend = self._backend()
        ref = await backend.create_sandbox(SANDBOX)
        self.assertEqual(ref, CNAME)
        argv = self.rec.calls[0]
        self.assertEqual(argv[:3], ["/usr/bin/docker", "run", "-d"])
        for flag in (
            "--pull=never",
            "--init",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges:true",
            "--pids-limit=256",
            "--cpus=3",
            "--memory=1024m",
            "--network=none",
        ):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--workdir") + 1], "/workspace")
        self.assertEqual(argv[argv.index("--name") + 1], CNAME)
        self.assertEqual(argv[-3:], ["arcsand-general:latest", "sleep", "infinity"])
        self.assertIn("/srv/skills:/home/user/.config/opencode/skills:ro", argv)
        env = [argv[i + 1] for i, a in enumerate(argv) if a == "-e"]
        self.assertIn("SBX_ENV=one", env)
        self.assertIn("ARCSAND_OCR_SERVICE_URL=http://127.0.0.1:8119", env)
        self.assertIn("ARCSAND_VLM_FALLBACK_URL=http://127.0.0.1:8080/v1", env)
        self.assertIn("CYBERARC_PADDLEOCRVL_SERVICE_URL=http://127.0.0.1:8119", env)
        self.assertFalse([e for e in env if "FALLBACK_KEY" in e], "the VLM key must not be injected by default")
        self.assertNotIn("--privileged", argv)

    async def test_vlm_key_is_only_injected_on_explicit_opt_in(self) -> None:
        backend = self._backend(vlm_fallback_key="sk-secret")
        await backend.create_sandbox(SANDBOX)
        self.assertFalse([a for a in self.rec.calls[0] if "sk-secret" in a])

        self.rec.calls.clear()
        backend = self._backend(vlm_fallback_key="sk-secret", forward_vlm_key=True)
        await backend.create_sandbox(SANDBOX)
        self.assertIn("ARCSAND_VLM_FALLBACK_KEY=sk-secret", self.rec.calls[0])

        self.rec.calls.clear()
        backend = self._backend(legacy_env_aliases=False)
        await backend.create_sandbox(SANDBOX)
        self.assertFalse([a for a in self.rec.calls[0] if a.startswith("CYBERARC_")])

    async def test_network_policy(self) -> None:
        await self._backend(allow_network=True).create_sandbox(SANDBOX)
        self.assertIn("--network=bridge", self.rec.calls[0])

    async def test_restore_starts_the_snapshot_image_without_pulling(self) -> None:
        backend = self._backend()
        await backend.restore_sandbox(SANDBOX)
        argv = self.rec.calls[0]
        self.assertIn("--pull=never", argv)
        self.assertEqual(argv[-3], "arcsand-snap:sbx_0123456789abcdef01234567")

    async def test_start_process_records_the_in_container_pid(self) -> None:
        backend = self._backend()
        handle = await backend.start_process(SANDBOX, "proc_abc", ["python3", "-c", "print(1)"], None, {"K": "V"})
        argv = self.rec.calls[0]
        self.assertEqual(
            argv,
            [
                "/usr/bin/docker",
                "exec",
                "-w",
                "/workspace",
                "-e",
                "K=V",
                CNAME,
                "/bin/sh",
                "-c",
                'echo "$$" > "$0" && exec "$@"',
                "/tmp/.arcsand-proc_abc.pid",
                "python3",
                "-c",
                "print(1)",
            ],
        )
        self.assertEqual(handle.backend_ref, CNAME)
        self.assertEqual(handle.guest_pid_file, "/tmp/.arcsand-proc_abc.pid")

        self.rec.calls.clear()
        await backend.start_process(SANDBOX, "proc_abc", ["pwd"], "/tmp/build/../out", {})
        self.assertEqual(self.rec.calls[0][2:4], ["-w", "/tmp/out"])

    async def test_signal_targets_the_process_inside_the_container(self) -> None:
        backend = self._backend()
        handle = self._handle()
        await backend.signal_process(handle, "SIGKILL")
        argv = self.rec.calls[0]
        self.assertEqual(argv[:6], ["/usr/bin/docker", "exec", CNAME, "/bin/sh", "-c", docker_mod._SIGNAL_SCRIPT])
        self.assertEqual(argv[6:], ["/tmp/.arcsand-proc_abc.pid", "KILL"])
        self.assertFalse(handle.proc.killed, "the local docker exec client must not be the kill target")
        self.assertFalse(handle.proc.terminated)

        self.rec.calls.clear()
        await backend.signal_process(handle, "SIGTERM")
        self.assertEqual(self.rec.calls[0][-1], "TERM")
        self.assertFalse(handle.proc.terminated)

    async def test_signal_falls_back_to_the_local_client_only_if_the_container_is_unreachable(self) -> None:
        backend = self._backend()
        handle = self._handle()
        self.rec.responses.append(_FakeProc(returncode=1, stderr=b"No such container"))
        with self.assertLogs("arcsand.docker", level="WARNING") as logs:
            await backend.signal_process(handle, "SIGKILL")
        self.assertTrue(handle.proc.killed)
        self.assertIn("stopping the local exec client", logs.output[0])

        handle = self._handle()
        self.rec.responses.append(_FakeProc(returncode=1, stderr=b"No such container"))
        with self.assertLogs("arcsand.docker", level="WARNING"):
            await backend.signal_process(handle, "SIGTERM")
        self.assertTrue(handle.proc.terminated)
        self.assertFalse(handle.proc.killed)

    async def test_unknown_signal_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            await self._backend().signal_process(self._handle(), "SIGSEGV; rm -rf /")
        self.assertEqual(self.rec.calls, [])

    async def test_readiness_ok(self) -> None:
        backend = self._backend()

        def respond(argv: list[str]) -> _FakeProc:
            if argv[1] == "version":
                return _FakeProc(stdout=b"27.3.1\n")
            if argv[1:3] == ["image", "inspect"] and argv[-1] == "arcsand-general:latest":
                return _FakeProc(stdout=b"sha256:abc\n")
            return _FakeProc(returncode=1, stderr=b"No such image")

        self.rec.default = respond
        report = await backend.readiness(["arcsand-cyber:latest", "arcsand-general:latest"])
        self.assertTrue(report["ready"])
        self.assertEqual(report["reasons"], [])
        self.assertTrue(report["checks"]["daemon_reachable"])
        self.assertEqual(report["checks"]["server_version"], "27.3.1")
        self.assertEqual(report["checks"]["template_images_available"], ["arcsand-general:latest"])
        self.assertEqual(report["checks"]["template_images_missing"], ["arcsand-cyber:latest"])
        self.assertEqual(self.rec.calls[0], ["/usr/bin/docker", "version", "--format", "{{.Server.Version}}"])

    async def test_readiness_fails_when_the_daemon_is_unreachable(self) -> None:
        backend = self._backend()
        self.rec.default = lambda argv: _FakeProc(returncode=1, stderr=b"Cannot connect to the Docker daemon")
        report = await backend.readiness(["arcsand-general:latest"])
        self.assertFalse(report["ready"])
        self.assertFalse(report["checks"]["daemon_reachable"])
        self.assertIn("Cannot connect to the Docker daemon", report["reasons"][0])
        self.assertEqual(len(self.rec.calls), 1, "image probes are pointless without a daemon")

    async def test_readiness_fails_when_no_template_image_is_loaded(self) -> None:
        backend = self._backend()
        self.rec.default = lambda argv: (
            _FakeProc(stdout=b"27.3.1\n") if argv[1] == "version" else _FakeProc(returncode=1, stderr=b"No such image")
        )
        report = await backend.readiness(["arcsand-cyber:latest", "arcsand-general:latest"])
        self.assertFalse(report["ready"])
        self.assertTrue(report["checks"]["daemon_reachable"])
        self.assertIn("no ArcSand template image is loaded", report["reasons"][0])
        self.assertIn("build-templates.sh", report["reasons"][0])

    async def test_file_operations_use_the_same_roots_as_bubblewrap(self) -> None:
        backend = self._backend()
        await backend.write_file(SANDBOX, "notes/a.txt", b"hello", "644")
        argv = self.rec.calls[-1]
        self.assertEqual(argv[:4], ["/usr/bin/docker", "exec", "-i", CNAME])
        self.assertEqual(argv[-2:], ["/workspace/notes/a.txt", "644"])

        await backend.mkdir(SANDBOX, "/home/user/out")
        self.assertEqual(self.rec.calls[-1][-1], "/home/user/out")

        before = len(self.rec.calls)
        for bad in ("/etc/passwd", "/workspace/../etc/passwd", "../../etc/shadow", "/workspaces/x", "/var/run/docker.sock"):
            with self.subTest(path=bad):
                with self.assertRaises(PermissionError):
                    await backend.read_file(SANDBOX, bad)
                with self.assertRaises(PermissionError):
                    await backend.write_file(SANDBOX, bad, b"x")
                with self.assertRaises(PermissionError):
                    await backend.remove_path(SANDBOX, bad, recursive=True)
        for root in ("/workspace", "/tmp", "/home/user"):
            with self.assertRaises(PermissionError):
                await backend.remove_path(SANDBOX, root, recursive=True)
        self.assertEqual(len(self.rec.calls), before, "rejected paths must never reach docker")

    async def test_missing_files_map_to_file_not_found(self) -> None:
        backend = self._backend()
        self.rec.responses.append(_FakeProc(returncode=44))
        with self.assertRaises(FileNotFoundError):
            await backend.read_file(SANDBOX, "/workspace/missing.txt")
        self.rec.responses.append(_FakeProc(returncode=44))
        with self.assertRaises(FileNotFoundError):
            await backend.list_dir(SANDBOX, "/workspace/missing")
        self.rec.responses.append(_FakeProc(returncode=44))
        with self.assertRaises(FileNotFoundError):
            await backend.remove_path(SANDBOX, "/workspace/missing")
        self.rec.responses.append(_FakeProc(returncode=1, stderr=b"boom"))
        with self.assertRaises(DockerCommandError):
            await backend.read_file(SANDBOX, "/workspace/broken.txt")


class DockerApiContractTests(unittest.TestCase):
    """Full API flow over the Docker backend, with ``docker`` replaced by the fake CLI."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="arcsand-docker-api-")
        root = Path(cls.tmp.name)
        cls.state = root / "state"
        install_fake_docker(root / "bin", cls.state)
        (cls.state / "images").write_text("arcsand-general:latest\n", encoding="utf-8")
        cls._env = mock.patch.dict(
            os.environ,
            {"PATH": f"{root / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}", "FAKE_DOCKER_STATE": str(cls.state)},
        )
        cls._env.start()
        cls.server = LiveServer(make_config(root / "data", backend="docker")).start()
        cls.client = ArcSandClient(cls.server.base_url, cls.server.config.api_token)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.stop()
        cls._env.stop()
        cls.tmp.cleanup()

    def _reset_readiness_cache(self) -> None:
        self.server.service.backend._readiness_cache = None

    def _ws(self, name: str) -> Path:
        return self.state / "ws" / name

    def test_01_readyz_reflects_daemon_and_template_images(self) -> None:
        self._reset_readiness_cache()
        code, ready = self.server.http("GET", "/readyz")
        self.assertEqual(code, 200)
        self.assertEqual(ready["backend"], "docker")
        self.assertTrue(ready["checks"]["daemon_reachable"])
        self.assertEqual(ready["checks"]["template_images_available"], ["arcsand-general:latest"])
        self.assertEqual(ready["checks"]["template_images_missing"], ["arcsand-cyber:latest"])

        (self.state / "daemon_down").touch()
        try:
            self._reset_readiness_cache()
            code, ready = self.server.http("GET", "/readyz")
            self.assertEqual(code, 503)
            self.assertFalse(ready["ready"])
            self.assertFalse(ready["checks"]["daemon_reachable"])
            self.assertIn("docker daemon unreachable", ready["reasons"][0])
            code, _ = self.server.http("GET", "/healthz")
            self.assertEqual(code, 200)
        finally:
            (self.state / "daemon_down").unlink()

        images = (self.state / "images").read_text(encoding="utf-8")
        (self.state / "images").write_text("", encoding="utf-8")
        try:
            self._reset_readiness_cache()
            code, ready = self.server.http("GET", "/readyz")
            self.assertEqual(code, 503)
            self.assertIn("no ArcSand template image is loaded", ready["reasons"][0])
        finally:
            (self.state / "images").write_text(images, encoding="utf-8")
            self._reset_readiness_cache()

    def test_02_arbitrary_images_never_reach_docker_run(self) -> None:
        before = len(fake_docker_calls(self.state))
        for i, template in enumerate(("evil.example/whatever:latest", "ubuntu:latest", "arcsand-general:evil")):
            code, err = self.server.http(
                "POST", "/v1/sandboxes", body={"template": template}, auth=True, idem=f"docker-evil-{i}"
            )
            self.assertEqual(code, 400)
            self.assertEqual(err["error"]["code"], "invalid_request")
        time.sleep(0.2)
        new_calls = fake_docker_calls(self.state)[before:]
        self.assertFalse([c for c in new_calls if c and c[0] in {"run", "pull"}], new_calls)

    def test_03_commands_run_in_workspace_inside_the_container(self) -> None:
        sbx = self.client.create_sandbox(template="arcsand-general", name="docker-box")
        sbx_id = sbx["sandbox_id"]
        try:
            self.assertEqual(sbx["runtime"], "docker")
            self.assertEqual(sbx["template"], "arcsand-general:latest")
            run = next(c for c in fake_docker_calls(self.state) if c[:2] == ["run", "-d"] and f"arcsand-{sbx_id}" in c)
            self.assertIn("--pull=never", run)
            self.assertEqual(run[run.index("--workdir") + 1], "/workspace")
            self.assertEqual(run[-3:], ["arcsand-general:latest", "sleep", "infinity"])

            res = self.client.run_command(sbx_id, ["sh", "-c", 'printf "%s|%s" "$PWD" "$CMD_ENV"'], env={"CMD_ENV": "yes"})
            self.assertEqual(res.exit_code, 0, msg=res.stderr_text)
            self.assertEqual(res.stdout_text, f"{self.state / 'ws'}|yes")
            exec_call = next(c for c in reversed(fake_docker_calls(self.state)) if c[0] == "exec" and "CMD_ENV=yes" in c)
            self.assertEqual(exec_call[1:3], ["-w", "/workspace"])

            # Native file API goes through the container and the shared /workspace root.
            self.client.write_file(sbx_id, "report/out.txt", b"docker-file-ok")
            self.assertEqual(self._ws("report/out.txt").read_bytes(), b"docker-file-ok")
            self.assertEqual(self.client.read_file(sbx_id, "/workspace/report/out.txt"), b"docker-file-ok")
            names = [e["name"] for e in self.client.list_dir(sbx_id, "/workspace/report")]
            self.assertEqual(names, ["out.txt"])
            code, err = self.server.http(
                "POST", f"/v1/sandboxes/{sbx_id}/files:read", body={"path": "/etc/passwd"}, auth=True
            )
            self.assertEqual(code, 403)
            self.assertEqual(err["error"]["code"], "forbidden")
            code, err = self.server.http(
                "POST", f"/v1/sandboxes/{sbx_id}/files:read", body={"path": "/workspace/nope.txt"}, auth=True
            )
            self.assertEqual(code, 404)
        finally:
            self.client.delete_sandbox(sbx_id)

    def test_04_timeout_kills_the_workload_inside_the_container(self) -> None:
        sbx = self.client.create_sandbox(template="arcsand-general:latest", name="docker-timeout")
        sbx_id = sbx["sandbox_id"]
        try:
            # Relative paths: the fake CLI maps the /workspace working directory, not script text.
            script = (
                "sleep 300 & echo $! > child.pid; "
                "echo $$ > parent.pid; wait"
            )
            started = time.monotonic()
            res = self.client.run_command(sbx_id, ["/bin/sh", "-c", script], timeout="1s")
            self.assertLess(time.monotonic() - started, 20.0)
            self.assertEqual(res.exit_status, "timed_out")
            self.assertEqual(res.exit_code, 137)

            parent = int(self._ws("parent.pid").read_text().strip())
            child = int(self._ws("child.pid").read_text().strip())
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and (pid_alive(parent) or pid_alive(child)):
                time.sleep(0.05)
            self.assertFalse(pid_alive(parent), "workload survived the timeout kill")
            self.assertFalse(pid_alive(child), "workload child survived the timeout kill")

            kill_calls = [
                c for c in fake_docker_calls(self.state)
                if c[0] == "exec" and c[-1] == "KILL" and f"arcsand-{sbx_id}" in c
            ]
            self.assertEqual(len(kill_calls), 1)
            self.assertEqual(kill_calls[0][-2], f"/tmp/.arcsand-{res.process_id}.pid")
        finally:
            self.client.delete_sandbox(sbx_id)

    def test_05_signal_endpoint_reaches_the_workload(self) -> None:
        sbx = self.client.create_sandbox(template="arcsand-general:latest", name="docker-signal")
        sbx_id = sbx["sandbox_id"]
        result: dict[str, object] = {}

        def run() -> None:
            try:
                result["res"] = self.client.run_command(
                    sbx_id,
                    ["/bin/sh", "-c", "echo $$ > sig.pid; exec sleep 300"],
                    timeout="120s",
                )
            except Exception as exc:  # noqa: BLE001 - surfaced by the assertions below
                result["error"] = exc

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline and not self._ws("sig.pid").is_file():
                time.sleep(0.05)
            pid = int(self._ws("sig.pid").read_text().strip())
            self.assertTrue(pid_alive(pid))

            code, procs = self.server.http("GET", f"/v1/sandboxes/{sbx_id}/processes", auth=True)
            self.assertEqual(code, 200)
            running = [p for p in procs["data"] if p.get("state") == "running"]
            self.assertEqual(len(running), 1, procs)
            process_id = running[0]["process_id"]

            code, sent = self.server.http(
                "POST",
                f"/v1/sandboxes/{sbx_id}/processes/{process_id}:signal",
                body={"signal": "SIGTERM"},
                auth=True,
            )
            self.assertEqual(code, 200, sent)
            self.assertTrue(sent["sent"])

            worker.join(timeout=15)
            self.assertFalse(worker.is_alive(), "command did not finish after SIGTERM")
            self.assertNotIn("error", result, result.get("error"))
            self.assertEqual(result["res"].exit_code, 143)  # type: ignore[union-attr]
            self.assertFalse(pid_alive(pid))
        finally:
            self.client.delete_sandbox(sbx_id)


class DockerRunCommandErrorTests(unittest.IsolatedAsyncioTestCase):
    async def test_docker_cli_timeout_is_reported(self) -> None:
        with tempfile.TemporaryDirectory(prefix="arcsand-docker-timeout-") as tmp:
            class _Hang(_FakeProc):
                async def communicate(self, input: bytes | None = None) -> tuple[bytes, bytes]:  # noqa: A002
                    await asyncio.sleep(30)
                    return b"", b""

            hang = _Hang(returncode=None)

            async def spawn(*_argv: str, **_kw: object) -> _FakeProc:
                return hang

            with mock.patch.object(docker_mod.shutil, "which", return_value="/usr/bin/docker"), \
                    mock.patch.object(docker_mod.asyncio, "create_subprocess_exec", spawn):
                backend = DockerBackend(make_config(Path(tmp), backend="docker"))
                with self.assertRaisesRegex(DockerCommandError, "timed out"):
                    await backend._run_docker("version", timeout=0.05)
            self.assertTrue(hang.killed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
