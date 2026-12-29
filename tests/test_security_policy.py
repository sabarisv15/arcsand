"""Live security probes against a real ArcSand server running real Bubblewrap sandboxes.

Covers the template allowlist, default-deny host mounts, the restricted read-only host view,
credential forwarding, timeout kill, fail-closed isolation and the real /readyz contract.
"""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from support import LiveServer, have_bwrap, make_config

from arcsand.runtime.bwrap import BwrapBackend, BwrapIsolationError
from arcsand_client import ArcSandClient


def _host_cmdlines_containing(marker: str) -> list[str]:
    found: list[str] = []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/cmdline", "rb") as fh:
                cmdline = fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if marker in cmdline:
            found.append(cmdline)
    return found


@unittest.skipUnless(have_bwrap(), "bubblewrap is required for the live security probes")
class DefaultPolicyLiveTests(unittest.TestCase):
    """Server with the shipped defaults: no mount roots, no degraded mode, no key forwarding."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="arcsand-sec-")
        cls.server = LiveServer(make_config(Path(cls.tmp.name) / "data")).start()
        cls.client = ArcSandClient(cls.server.base_url, cls.server.config.api_token)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.stop()
        cls.tmp.cleanup()

    def test_readyz_reports_a_real_probe(self) -> None:
        code, ready = self.server.http("GET", "/readyz")
        self.assertEqual(code, 200)
        self.assertTrue(ready["ready"])
        self.assertEqual(ready["backend"], "bwrap")
        self.assertEqual(ready["reasons"], [])
        self.assertTrue(ready["checks"]["bwrap_executes"])
        self.assertEqual(ready["checks"]["missing_isolation"], [])
        self.assertTrue(ready["checks"]["state_store"])
        self.assertEqual(
            ready["checks"]["namespaces"], {"pid": True, "ipc": True, "uts": True, "net": True}
        )
        code, alias = self.server.http("GET", "/v1/ready")
        self.assertEqual(code, 200)
        self.assertTrue(alias["ready"])

    def test_unknown_templates_are_rejected_before_anything_runs(self) -> None:
        rejected = [
            "evil.example/whatever:latest",
            "docker.io/library/ubuntu:latest",
            "arcsand-general:evil",
            "arcsand-general@sha256:" + "0" * 64,
            "../general",
            "ubuntu",
        ]
        for i, template in enumerate(rejected):
            with self.subTest(template=template):
                code, err = self.server.http(
                    "POST", "/v1/sandboxes", body={"template": template}, auth=True, idem=f"evil-template-{i}"
                )
                self.assertEqual(code, 400)
                self.assertEqual(err["error"]["code"], "invalid_request")
                self.assertIn("Unknown template", err["error"]["message"])
        code, listing = self.server.http("GET", "/v1/sandboxes", auth=True)
        self.assertEqual(code, 200)
        self.assertEqual(listing["data"], [], "a rejected template must not create a sandbox record")

    def test_known_template_aliases_resolve_to_the_canonical_reference(self) -> None:
        code, templates = self.server.http("GET", "/v1/templates", auth=True)
        self.assertEqual(code, 200)
        general = next(t for t in templates["data"] if t["name"] == "arcsand-general")
        for i, alias in enumerate(("arcsand-general", "arcsand-general:latest", general["digest"])):
            with self.subTest(alias=alias):
                code, created = self.server.http(
                    "POST", "/v1/sandboxes", body={"template": alias}, auth=True, idem=f"alias-template-{i}"
                )
                self.assertEqual(code, 202)
                self.assertEqual(created["template"], "arcsand-general:latest")
                self.assertEqual(created["template_digest"], general["digest"])
                self.client.wait_operation(created["operation_id"])
                self.client.delete_sandbox(created["sandbox_id"])

    def test_runtime_mismatch_is_rejected(self) -> None:
        code, err = self.server.http(
            "POST",
            "/v1/sandboxes",
            body={"template": "arcsand-general:latest", "runtime": "docker"},
            auth=True,
            idem="runtime-mismatch-1",
        )
        self.assertEqual(code, 400)
        self.assertIn("runtime", err["error"]["message"])

    def test_host_mounts_are_denied_by_default(self) -> None:
        sources = ["/home/user", "/", "/etc", self.tmp.name, "/definitely/not/a/real/path"]
        for i, source in enumerate(sources):
            with self.subTest(source=source):
                code, err = self.server.http(
                    "POST",
                    "/v1/sandboxes",
                    body={
                        "template": "arcsand-general:latest",
                        "mounts": [{"source": source, "target": "/mnt/host", "read_only": True}],
                    },
                    auth=True,
                    idem=f"default-deny-mount-{i}",
                )
                self.assertEqual(code, 403)
                self.assertEqual(err["error"]["code"], "forbidden")
                self.assertIn("ARCSAND_ALLOWED_MOUNT_ROOTS", err["error"]["message"])

    def test_sandbox_sees_no_host_secrets_and_runs_in_workspace(self) -> None:
        sbx = self.client.create_sandbox(template="arcsand-general:latest", name="host-view")
        sbx_id = sbx["sandbox_id"]
        try:
            res = self.client.run_command(sbx_id, ["sh", "-c", "pwd; id -un"])
            self.assertEqual(res.exit_code, 0, msg=res.stderr_text)
            self.assertEqual(res.stdout_text.split(), ["/workspace", "user"])

            # Secret-bearing and unrelated host paths are simply not part of the sandbox.
            for path in ("/etc/shadow", "/etc/sudoers", "/etc/ssh", "/opt", "/root", "/var", "/srv", "/mnt"):
                with self.subTest(path=path):
                    probe = self.client.run_command(sbx_id, ["sh", "-c", f"test ! -e {path}"])
                    self.assertEqual(probe.exit_code, 0, msg=f"{path} is visible inside the sandbox")

            res = self.client.run_command(sbx_id, ["sh", "-c", "cat /etc/shadow"])
            self.assertNotEqual(res.exit_code, 0)

            # The account database is synthesized, never the host's.
            res = self.client.run_command(sbx_id, ["cat", "/etc/passwd"])
            self.assertEqual(res.exit_code, 0)
            names = [line.split(":")[0] for line in res.stdout_text.splitlines() if line]
            self.assertEqual(names, ["root", "user", "nobody"])

            res = self.client.run_command(sbx_id, ["sh", "-c", "ls /home"])
            self.assertEqual(res.stdout_text.split(), ["user"])

            # OS runtime stays read-only.
            res = self.client.run_command(sbx_id, ["sh", "-c", "touch /usr/arcsand-probe"])
            self.assertNotEqual(res.exit_code, 0)

            # No network namespace leak: only loopback exists.
            res = self.client.run_command(sbx_id, ["sh", "-c", "ls /sys/class/net 2>/dev/null || cat /proc/net/dev"])
            self.assertNotIn("eth0", res.stdout_text)
        finally:
            self.client.delete_sandbox(sbx_id)

    def test_vlm_key_is_not_forwarded_by_default(self) -> None:
        sbx = self.client.create_sandbox(template="arcsand-general:latest", name="env-view")
        try:
            res = self.client.run_command(sbx["sandbox_id"], ["env"])
            self.assertEqual(res.exit_code, 0)
            env = dict(line.split("=", 1) for line in res.stdout_text.splitlines() if "=" in line)
            self.assertNotIn("ARCSAND_VLM_FALLBACK_KEY", env)
            self.assertNotIn("CYBERARC_VLM_FALLBACK_KEY", env)
            self.assertNotIn("ARCSAND_API_TOKEN", env)
            self.assertNotIn("ARCSAND_TOKEN_SECRET", env)
            self.assertEqual(env["ARCSAND_OCR_SERVICE_URL"], "http://127.0.0.1:8119")
            self.assertEqual(env["ARCSAND_VLM_FALLBACK_URL"], "http://127.0.0.1:8080/v1")
            self.assertEqual(env["CYBERARC_PADDLEOCRVL_SERVICE_URL"], "http://127.0.0.1:8119")
            self.assertEqual(env["ARCSAND_TEMPLATE"], "arcsand-general:latest")
        finally:
            self.client.delete_sandbox(sbx["sandbox_id"])

    def test_timeout_kills_the_whole_process_tree(self) -> None:
        marker = "31337.25"
        sbx = self.client.create_sandbox(template="arcsand-general:latest", name="timeout-box")
        try:
            started = time.monotonic()
            res = self.client.run_command(
                sbx["sandbox_id"],
                ["sh", "-c", f"sleep {marker} & sleep {marker} & wait"],
                timeout="1s",
            )
            elapsed = time.monotonic() - started
            self.assertEqual(res.exit_status, "timed_out")
            self.assertNotEqual(res.exit_code, 0)
            self.assertLess(elapsed, 15.0)
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and _host_cmdlines_containing(f"sleep {marker}"):
                time.sleep(0.1)
            self.assertEqual(_host_cmdlines_containing(f"sleep {marker}"), [])
        finally:
            self.client.delete_sandbox(sbx["sandbox_id"])


@unittest.skipUnless(have_bwrap(), "bubblewrap is required for the live security probes")
class OperatorOptInLiveTests(unittest.TestCase):
    """Server where the operator allowed one mount root and opted in to key forwarding."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="arcsand-optin-")
        root = Path(cls.tmp.name).resolve()
        cls.allowed = root / "allowed"
        cls.outside = root / "outside"
        cls.tools = root / "tools"
        for d in (cls.allowed / "data", cls.outside, cls.tools):
            d.mkdir(parents=True)
        (cls.allowed / "data" / "note.txt").write_text("mounted-ok", encoding="utf-8")
        (cls.outside / "secret.txt").write_text("host-secret", encoding="utf-8")
        (cls.tools / "tool.txt").write_text("tool-ok", encoding="utf-8")
        (cls.allowed / "escape").symlink_to(cls.outside)
        cls.server = LiveServer(
            make_config(
                root / "data",
                allowed_mount_roots=(cls.allowed,),
                bwrap_ro_binds=(cls.tools,),
                vlm_fallback_key="sk-operator-vlm-key",
                forward_vlm_key=True,
            )
        ).start()
        cls.client = ArcSandClient(cls.server.base_url, cls.server.config.api_token)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.stop()
        cls.tmp.cleanup()

    def _create(self, source: Path, idem: str) -> tuple[int, dict]:
        return self.server.http(
            "POST",
            "/v1/sandboxes",
            body={
                "template": "arcsand-general:latest",
                "mounts": [{"source": str(source), "target": "/mnt/data", "read_only": True}],
            },
            auth=True,
            idem=idem,
        )

    def test_mounts_outside_the_allowed_root_are_forbidden(self) -> None:
        for i, source in enumerate((self.outside, Path("/home/user"), Path("/etc"))):
            with self.subTest(source=str(source)):
                code, err = self._create(source, f"outside-root-{i}")
                self.assertEqual(code, 403)
                self.assertEqual(err["error"]["code"], "forbidden")

    def test_symlink_escape_from_the_allowed_root_is_forbidden(self) -> None:
        code, err = self._create(self.allowed / "escape", "symlink-escape-1")
        self.assertEqual(code, 403)
        self.assertEqual(err["error"]["code"], "forbidden")

    def test_mount_inside_the_allowed_root_is_read_only(self) -> None:
        code, created = self._create(self.allowed / "data", "inside-root-1")
        self.assertEqual(code, 202)
        self.client.wait_operation(created["operation_id"])
        sbx_id = created["sandbox_id"]
        try:
            res = self.client.run_command(sbx_id, ["cat", "/mnt/data/note.txt"])
            self.assertEqual(res.stdout_text, "mounted-ok")
            res = self.client.run_command(sbx_id, ["sh", "-c", "echo x > /mnt/data/note.txt"])
            self.assertNotEqual(res.exit_code, 0)
            self.assertEqual((self.allowed / "data" / "note.txt").read_text(encoding="utf-8"), "mounted-ok")
            # A mount target is a valid working directory.
            res = self.client.run_command(sbx_id, ["pwd"], cwd="/mnt/data")
            self.assertEqual(res.stdout_text.strip(), "/mnt/data")
        finally:
            self.client.delete_sandbox(sbx_id)

    def test_operator_ro_bind_and_opt_in_key_forwarding(self) -> None:
        sbx = self.client.create_sandbox(template="arcsand-general:latest", name="optin")
        try:
            res = self.client.run_command(sbx["sandbox_id"], ["cat", str(self.tools / "tool.txt")])
            self.assertEqual(res.stdout_text, "tool-ok")
            res = self.client.run_command(sbx["sandbox_id"], ["sh", "-c", f"echo x > {self.tools}/tool.txt"])
            self.assertNotEqual(res.exit_code, 0)
            res = self.client.run_command(
                sbx["sandbox_id"], ["sh", "-c", 'printf "%s|%s" "$ARCSAND_VLM_FALLBACK_KEY" "$CYBERARC_VLM_FALLBACK_KEY"']
            )
            self.assertEqual(res.stdout_text, "sk-operator-vlm-key|sk-operator-vlm-key")
        finally:
            self.client.delete_sandbox(sbx["sandbox_id"])


class BwrapRoBindValidationTests(unittest.TestCase):
    def test_protected_host_paths_cannot_be_exposed(self) -> None:
        if not have_bwrap():
            self.skipTest("bubblewrap is required")
        with tempfile.TemporaryDirectory(prefix="arcsand-robind-") as tmp:
            data = Path(tmp).resolve() / "data"
            data.mkdir()
            bad_paths = (
                Path("/"), Path("/etc"), Path("/etc/ssh"), Path("/root"), Path("/proc"),
                Path("/tmp"), Path("/home"), Path("/home/user"), data, data.parent,
            )
            for bad in bad_paths:
                with self.subTest(path=str(bad)):
                    with self.assertRaises(ValueError):
                        BwrapBackend(make_config(data, bwrap_ro_binds=(bad,)))
            with self.assertRaises(ValueError):
                BwrapBackend(make_config(data, bwrap_ro_binds=(Path(tmp) / "missing",)))


def _without_namespace(flag: str):
    """Patch BwrapBackend so the host appears unable to create one namespace type."""
    real = BwrapBackend._probe_flag

    def fake(self: BwrapBackend, extra_flags: list[str]) -> bool:
        if flag in extra_flags:
            return False
        return real(self, extra_flags)

    return mock.patch.object(BwrapBackend, "_probe_flag", fake)


@unittest.skipUnless(have_bwrap(), "bubblewrap is required for the live security probes")
class BwrapFailClosedLiveTests(unittest.TestCase):
    """Host that cannot create a network namespace: ArcSand must refuse, not silently degrade."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="arcsand-failclosed-")
        cls.patcher = _without_namespace("--unshare-net")
        cls.patcher.start()
        cls.strict = LiveServer(make_config(Path(cls.tmp.name) / "strict")).start()
        cls.degraded = LiveServer(
            make_config(Path(cls.tmp.name) / "degraded", allow_degraded_bwrap=True)
        ).start()
        cls.networked = LiveServer(make_config(Path(cls.tmp.name) / "networked", allow_network=True)).start()

    @classmethod
    def tearDownClass(cls) -> None:
        for server in (cls.strict, cls.degraded, cls.networked):
            server.stop()
        cls.patcher.stop()
        cls.tmp.cleanup()

    def test_readyz_is_503_with_diagnostics_but_healthz_stays_200(self) -> None:
        code, health = self.strict.http("GET", "/healthz")
        self.assertEqual(code, 200)
        self.assertEqual(health["status"], "ok")

        code, ready = self.strict.http("GET", "/readyz")
        self.assertEqual(code, 503)
        self.assertFalse(ready["ready"])
        self.assertEqual(ready["checks"]["missing_isolation"], ["net"])
        self.assertFalse(ready["checks"]["namespaces"]["net"])
        self.assertTrue(any("ARCSAND_ALLOW_DEGRADED_BWRAP" in r for r in ready["reasons"]), ready["reasons"])

    def test_sandbox_creation_fails_closed(self) -> None:
        code, created = self.strict.http(
            "POST", "/v1/sandboxes", body={"template": "arcsand-general:latest"}, auth=True, idem="fail-closed-1"
        )
        self.assertEqual(code, 202)
        deadline = time.monotonic() + 10.0
        op: dict = {}
        while time.monotonic() < deadline:
            code, op = self.strict.http("GET", f"/v1/operations/{created['operation_id']}", auth=True)
            self.assertEqual(code, 200)
            if op["state"] in {"succeeded", "failed"}:
                break
            time.sleep(0.05)
        self.assertEqual(op["state"], "failed", op)
        self.assertIn("missing: net", str(op))
        self.assertIn("ARCSAND_ALLOW_DEGRADED_BWRAP", str(op))
        code, sbx = self.strict.http("GET", f"/v1/sandboxes/{created['sandbox_id']}", auth=True)
        self.assertEqual(code, 200)
        self.assertEqual(sbx["state"], "failed")

    def test_command_argv_is_never_built_without_isolation(self) -> None:
        backend = self.strict.service.backend
        sandbox = {"sandbox_id": "sbx_failclosed", "template": "arcsand-general:latest", "mounts": [], "env": {}}
        with self.assertRaises(BwrapIsolationError):
            backend._build_bwrap_argv(sandbox, ["true"], None, {})

    def test_explicit_degraded_opt_in_runs_and_reports_the_gap(self) -> None:
        code, ready = self.degraded.http("GET", "/readyz")
        self.assertEqual(code, 200)
        self.assertTrue(ready["ready"])
        self.assertEqual(ready["checks"]["missing_isolation"], ["net"])
        self.assertTrue(ready["checks"]["degraded_allowed"])
        client = ArcSandClient(self.degraded.base_url, self.degraded.config.api_token)
        sbx = client.create_sandbox(template="arcsand-general:latest", name="degraded")
        try:
            res = client.run_command(sbx["sandbox_id"], ["sh", "-c", "printf degraded-ok"])
            self.assertEqual(res.stdout_text, "degraded-ok")
        finally:
            client.delete_sandbox(sbx["sandbox_id"])

    def test_net_namespace_is_not_required_when_network_is_allowed(self) -> None:
        code, ready = self.networked.http("GET", "/readyz")
        self.assertEqual(code, 200)
        self.assertEqual(ready["checks"]["missing_isolation"], [])


@unittest.skipUnless(have_bwrap(), "bubblewrap is required for the live security probes")
class BwrapPidNamespaceFailClosedTests(unittest.TestCase):
    def test_missing_pid_namespace_blocks_even_with_network_allowed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="arcsand-nopid-") as tmp, _without_namespace("--unshare-pid"):
            server = LiveServer(make_config(Path(tmp) / "data", allow_network=True)).start()
            try:
                code, ready = server.http("GET", "/readyz")
                self.assertEqual(code, 503)
                self.assertEqual(ready["checks"]["missing_isolation"], ["pid"])
            finally:
                server.stop()


if __name__ == "__main__":
    unittest.main(verbosity=2)
