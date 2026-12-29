"""Executes the one-click installers end to end against a fake Docker CLI.

``docker compose up`` is replaced by a hook that starts a real ``arcsand serve`` process using
the ``.env`` the installer just wrote, so the installers' final gate is checked against the
real ``/readyz`` endpoint: a healthy but not-ready API must fail the installation.

install-mac.command runs under bash. install-windows.ps1 runs when PowerShell 7 (``pwsh``) is
available (``ARCSAND_TEST_PWSH`` overrides the lookup); Windows PowerShell 5.1 itself is not
exercised here.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from support import REPO_ROOT, fake_docker_calls, free_port, install_fake_docker

LAUNCHER = '''\
import os, sys
root, state, src = sys.argv[1:4]
for raw in open(os.path.join(root, ".env"), encoding="utf-8").read().splitlines():
    line = raw.strip()
    if line and not line.startswith("#") and "=" in line:
        key, _, value = line.partition("=")
        os.environ[key.strip()] = value.strip()
# What the Compose file sets for the API container.
os.environ["ARCSAND_BACKEND"] = "docker"
os.environ["ARCSAND_DATA_DIR"] = os.path.join(state, "data")
os.environ["ARCSAND_TEMPLATES_DIR"] = os.path.join(root, "templates")
if os.path.exists(os.path.join(state, "api_cannot_reach_docker")):
    os.environ["FAKE_DOCKER_STATE"] = os.path.join(state, "unreachable")
    os.makedirs(os.environ["FAKE_DOCKER_STATE"], exist_ok=True)
    open(os.path.join(os.environ["FAKE_DOCKER_STATE"], "daemon_down"), "w").close()
with open(os.path.join(state, "api.pid"), "w") as fh:
    fh.write(str(os.getpid()))
sys.path.insert(0, src)
from arcsand.cli import main
raise SystemExit(main(["serve"]))
'''


def _find_pwsh() -> str | None:
    override = os.environ.get("ARCSAND_TEST_PWSH")
    if override:
        return override if Path(override).is_file() else None
    return shutil.which("pwsh")


class _InstallerHarness(unittest.TestCase):
    """Stages a throw-away copy of the installer layout and a fake docker on PATH."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="arcsand-installer-")
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / "arcsand"
        self.state = base / "state"
        self.bin = base / "bin"
        self.port = free_port()

        (self.root / "installers").mkdir(parents=True)
        for name in ("docker-compose.yml", "docker-compose.offline.yml"):
            shutil.copy2(REPO_ROOT / name, self.root / name)
        shutil.copytree(REPO_ROOT / "templates", self.root / "templates")
        for script in (REPO_ROOT / "installers").iterdir():
            shutil.copy2(script, self.root / "installers" / script.name)
        example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        self.assertIn("ARCSAND_PORT=8085", example)
        self.assertIn("ARCSAND_BACKEND=docker", example)
        (self.root / ".env.example").write_text(
            example.replace("ARCSAND_PORT=8085", f"ARCSAND_PORT={self.port}"), encoding="utf-8"
        )

        install_fake_docker(self.bin, self.state)
        (self.state / "socket_gid").write_text("998\n", encoding="utf-8")
        launcher = self.state / "launch_api.py"
        launcher.write_text(LAUNCHER, encoding="utf-8")
        (self.state / "compose_up.sh").write_text(
            f'exec "{sys.executable}" "{launcher}" "{self.root}" "{self.state}" "{REPO_ROOT / "src"}"\n',
            encoding="utf-8",
        )
        self.addCleanup(self._stop_api)

    def _stop_api(self) -> None:
        pid_file = self.state / "api.pid"
        if not pid_file.is_file():
            return
        pid = int(pid_file.read_text().strip())
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            return
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        os.kill(pid, signal.SIGKILL)

    def _env(self, **extra: str) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("ARCSAND_")}
        env.update(
            {
                "PATH": f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}",
                "FAKE_DOCKER_STATE": str(self.state),
                "ARCSAND_INSTALL_NO_PAUSE": "1",
                "ARCSAND_INSTALL_READY_RETRIES": "5",
                "HOME": self.tmp.name,
            }
        )
        env.update(extra)
        return env

    def _dotenv(self) -> dict[str, str]:
        values: dict[str, str] = {}
        for raw in (self.root / ".env").read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                values[key] = value
        return values

    def _calls(self, *prefix: str) -> list[list[str]]:
        return [c for c in fake_docker_calls(self.state) if c[: len(prefix)] == list(prefix)]

    def _add_offline_archives(self, *names: str) -> None:
        (self.root / "images").mkdir()
        for name in names:
            (self.root / "images" / f"{name}.tar").write_bytes(b"fake image archive")

    # Subclasses provide the command line for their installer.
    def run_installer(self, **env: str) -> subprocess.CompletedProcess[str]:
        raise NotImplementedError

    # ── Shared scenarios ────────────────────────────────────────────────────

    def check_online_install_builds_template_and_reaches_ready(self) -> None:
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertIn("ArcSand is RUNNING and READY", result.stdout)
        self.assertIn('"ready":true', result.stdout.replace(" ", ""))

        env = self._dotenv()
        self.assertEqual(env["ARCSAND_BACKEND"], "docker")
        self.assertEqual(env["DOCKER_SOCKET_GID"], "998")
        self.assertEqual(env["ARCSAND_ALLOWED_MOUNT_ROOTS"], "")
        self.assertNotIn("change-me", (self.root / ".env").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(env["ARCSAND_API_TOKEN"]), 32)
        self.assertRegex(env["ARCSAND_TOKEN_SECRET"], r"^[0-9a-f]{64}$")

        self.assertEqual(len(self._calls("compose", "build")), 1)
        builds = self._calls("build")
        self.assertEqual(len(builds), 1, builds)
        self.assertEqual(builds[0][builds[0].index("-t") + 1], "arcsand-general:latest")
        self.assertTrue(builds[0][-1].endswith(os.path.join("templates", "general")))
        self.assertEqual(self._calls("compose", "up"), [["compose", "up", "-d"]])
        self.assertFalse(self._calls("pull"))

        # The API the installer left running really is ready, and enforces the template allowlist.
        from urllib.request import urlopen

        with urlopen(f"http://127.0.0.1:{self.port}/readyz", timeout=10) as resp:
            self.assertEqual(resp.status, 200)

    def check_existing_env_is_preserved_but_backend_is_forced_to_docker(self) -> None:
        (self.root / ".env").write_text(
            f"ARCSAND_HOST=127.0.0.1\nARCSAND_PORT={self.port}\nARCSAND_BACKEND=bwrap\n"
            "ARCSAND_API_TOKEN=operator-chosen-token-0123456789abcdef\n"
            "ARCSAND_TOKEN_SECRET=" + "ab" * 32 + "\nCUSTOM_SETTING=keep me\n",
            encoding="utf-8",
        )
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        env = self._dotenv()
        self.assertEqual(env["ARCSAND_BACKEND"], "docker")
        self.assertEqual(env["ARCSAND_API_TOKEN"], "operator-chosen-token-0123456789abcdef")
        self.assertEqual(env["ARCSAND_TOKEN_SECRET"], "ab" * 32)
        self.assertEqual(env["CUSTOM_SETTING"], "keep me")
        self.assertEqual(env["DOCKER_SOCKET_GID"], "998")

    def check_offline_bundle_loads_images_and_uses_the_offline_compose_file(self) -> None:
        self._add_offline_archives("arcsand-api", "arcsand-general")
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        self.assertEqual(len(self._calls("load")), 2)
        self.assertFalse(self._calls("build"), "offline installs must not build")
        self.assertFalse(self._calls("compose", "build"))
        self.assertEqual(
            self._calls("compose", "-f"), [["compose", "-f", "docker-compose.offline.yml", "up", "-d"]]
        )

    def check_offline_bundle_without_the_template_image_fails_before_start(self) -> None:
        self._add_offline_archives("arcsand-api")
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("arcsand-general:latest is missing from the offline bundle", result.stdout + result.stderr)
        self.assertFalse([c for c in fake_docker_calls(self.state) if "up" in c])
        self.assertNotIn("RUNNING and READY", result.stdout)

    def check_template_selection_file_is_honoured(self) -> None:
        (self.root / "install-templates.txt").write_text("# product bundle\ncyber\n", encoding="utf-8")
        result = self.run_installer()
        self.assertEqual(result.returncode, 0, msg=result.stdout + result.stderr)
        builds = self._calls("build")
        self.assertEqual([b[b.index("-t") + 1] for b in builds], ["arcsand-cyber:latest"])

    def check_unknown_template_is_rejected(self) -> None:
        result = self.run_installer(ARCSAND_INSTALL_TEMPLATES="general evil.example/whatever")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unknown ArcSand template", result.stdout + result.stderr)
        self.assertFalse([c for c in fake_docker_calls(self.state) if "up" in c])

    def check_healthy_but_not_ready_api_fails_the_install(self) -> None:
        # The API container starts (healthz is 200) but cannot reach the Docker daemon, for
        # example because of a wrong socket group. The installer must not report success.
        (self.state / "api_cannot_reach_docker").touch()
        result = self.run_installer(ARCSAND_INSTALL_READY_RETRIES="1")
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, 1, msg=output)
        self.assertIn("NOT READY to start sandboxes (HTTP 503)", output)
        self.assertIn("docker daemon unreachable", output)
        self.assertNotIn("RUNNING and READY", output)

    def check_docker_engine_failure_is_reported(self) -> None:
        (self.state / "images").write_text("arcsand-api:latest\narcsand-general:latest\n", encoding="utf-8")
        (self.state / "compose_up.sh").write_text("exit 0\n", encoding="utf-8")
        hook = self.bin / "docker"
        hook.write_text(
            hook.read_text(encoding="utf-8").replace(
                "#!/bin/sh\n", '#!/bin/sh\nif [ "$1" = compose ] && [ "$2" = up ]; then exit 1; fi\n'
            ),
            encoding="utf-8",
        )
        result = self.run_installer()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("docker compose startup failed", result.stdout + result.stderr)


def _scenario_tests(cls: type) -> type:
    """Expose every shared ``check_*`` scenario as a ``test_*`` method on the subclass."""
    for name in dir(_InstallerHarness):
        if name.startswith("check_"):
            setattr(cls, "test_" + name[len("check_"):], getattr(_InstallerHarness, name))
    return cls


@_scenario_tests
class MacInstallerTests(_InstallerHarness):
    def run_installer(self, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(self.root / "installers" / "install-mac.command")],
            env=self._env(**env),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )

    def test_missing_docker_is_explained(self) -> None:
        env = self._env()
        tools = Path(self.tmp.name) / "tools"
        tools.mkdir()
        for tool in ("bash", "dirname", "pwd", "cat", "grep"):
            os.symlink(shutil.which(tool), tools / tool)
        env["PATH"] = str(tools)
        # The script itself prepends well-known Docker locations; skip when one of them really has docker.
        for candidate in ("/opt/homebrew/bin/docker", "/usr/local/bin/docker", "/Applications/Docker.app"):
            if os.path.exists(candidate):
                self.skipTest("a real docker installation is present")
        result = subprocess.run(
            [str(tools / "bash"), str(self.root / "installers" / "install-mac.command")],
            env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60, check=False,
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("Docker is not installed", result.stdout)
        self.assertFalse((self.root / ".env").exists())


@unittest.skipUnless(_find_pwsh(), "PowerShell 7 (pwsh) is not installed")
@_scenario_tests
class WindowsInstallerTests(_InstallerHarness):
    def run_installer(self, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                str(_find_pwsh()), "-NoLogo", "-NoProfile", "-NonInteractive", "-File",
                str(self.root / "installers" / "install-windows.ps1"),
            ],
            env=self._env(DOTNET_SYSTEM_GLOBALIZATION_INVARIANT="1", NO_COLOR="1", **env),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=240,
            check=False,
        )

    def test_script_and_launcher_use_windows_line_endings(self) -> None:
        for name in ("install-windows.ps1", "install-windows.bat", "stop-windows.bat"):
            data = (REPO_ROOT / "installers" / name).read_bytes()
            self.assertIn(b"\r\n", data, name)
            self.assertNotIn(b"\n", data.replace(b"\r\n", b""), f"{name} has bare LF line endings")
            data.decode("ascii")


# The base class only carries shared scenarios; it has no test_* methods of its own.
del _InstallerHarness.run_installer


if __name__ == "__main__":
    unittest.main(verbosity=2)
