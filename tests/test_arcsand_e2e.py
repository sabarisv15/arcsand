"""Live end-to-end verification suite for ArcSand v1 HTTP + SSE API and Bubblewrap isolation."""

from __future__ import annotations

import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import uvicorn

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT / "sdk" / "python"))

from arcsand.api.app import create_app  # noqa: E402
from arcsand.config import ArcSandConfig  # noqa: E402
from arcsand_client import ArcSandClient  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class ArcSandEndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmpdir = tempfile.TemporaryDirectory(prefix="arcsand-e2e-")
        cls.port = _free_port()
        cls.token = "test-mgmt-token-arcsand-2026"
        cls.secret = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
        cls.config = ArcSandConfig(
            host="127.0.0.1",
            port=cls.port,
            backend="bwrap",
            data_dir=Path(cls.tmpdir.name),
            templates_dir=REPO_ROOT / "templates",
            api_token=cls.token,
            token_secret=cls.secret,
            admin_email="root@local",
            admin_password="test-password-123",
            # Host mounts are denied by default; this suite mounts fixtures from its temp dir.
            allowed_mount_roots=(Path(cls.tmpdir.name).resolve(),),
        )
        app = create_app(cls.config)
        uv_cfg = uvicorn.Config(app, host="127.0.0.1", port=cls.port, log_level="warning")
        cls.server = uvicorn.Server(uv_cfg)
        cls.thread = threading.Thread(target=cls.server.run, daemon=True)
        cls.thread.start()

        cls.base_url = f"http://127.0.0.1:{cls.port}"
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                with urlopen(f"{cls.base_url}/healthz", timeout=1) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(0.05)
        else:
            raise RuntimeError("ArcSand test server failed to start")

        cls.client = ArcSandClient(cls.base_url, cls.token)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.should_exit = True
        cls.thread.join(timeout=5)
        cls.tmpdir.cleanup()

    def _raw_http(
        self,
        method: str,
        path: str,
        *,
        body: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict]:
        hdrs = {"Accept": "application/json", **(headers or {})}
        data = None
        if body is not None:
            hdrs["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        req = Request(self.base_url + path, data=data, headers=hdrs, method=method)
        try:
            with urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            with err:
                return err.code, json.loads(err.read().decode("utf-8"))

    def test_01_health_ready_templates_and_auth(self) -> None:
        code, health = self._raw_http("GET", "/healthz")
        self.assertEqual(code, 200)
        self.assertEqual(health["backend"], "bwrap")

        code, ready = self._raw_http("GET", "/readyz")
        self.assertEqual(code, 200)
        self.assertTrue(ready["ready"])
        self.assertEqual(ready["reasons"], [])
        self.assertTrue(ready["checks"]["bwrap_executes"])
        self.assertIn("arcsand-general:latest", ready["templates"])
        self.assertIn("arcsand-cyber:latest", ready["templates"])

        # Missing token rejected
        code, _ = self._raw_http("GET", "/v1/sandboxes")
        self.assertEqual(code, 401)

        # Password login returns management token
        code, sess = self._raw_http(
            "POST",
            "/auth/v1/sessions",
            body={"email": "root@local", "password": "test-password-123"},
        )
        self.assertEqual(code, 200)
        self.assertEqual(sess["token"], self.token)

    def test_02_limits_and_idempotency_contract(self) -> None:
        auth = {"Authorization": f"Bearer {self.token}"}
        # Missing Idempotency-Key -> 400
        code, err = self._raw_http("POST", "/v1/sandboxes", body={"template": "arcsand-general:latest"}, headers=auth)
        self.assertEqual(code, 400)
        self.assertEqual(err["error"]["code"], "invalid_request")

        # vCPU out of bounds -> 400
        code, _ = self._raw_http(
            "POST",
            "/v1/sandboxes",
            body={"template": "arcsand-general:latest", "resources": {"vcpu": 99}},
            headers={**auth, "Idempotency-Key": "limit-check-1"},
        )
        self.assertEqual(code, 400)

        # Idempotent replay returns exact same sandbox_id
        key = "idem-create-replay-1"
        c1, b1 = self._raw_http(
            "POST",
            "/v1/sandboxes",
            body={"template": "arcsand-general:latest", "name": "idem-box"},
            headers={**auth, "Idempotency-Key": key},
        )
        self.assertEqual(c1, 202)
        c2, b2 = self._raw_http(
            "POST",
            "/v1/sandboxes",
            body={"template": "arcsand-general:latest", "name": "idem-box"},
            headers={**auth, "Idempotency-Key": key},
        )
        self.assertEqual(c2, 202)
        self.assertEqual(b1["sandbox_id"], b2["sandbox_id"])

        # Same key with different body -> 409 idempotency_conflict
        c3, b3 = self._raw_http(
            "POST",
            "/v1/sandboxes",
            body={"template": "arcsand-cyber:latest", "name": "different"},
            headers={**auth, "Idempotency-Key": key},
        )
        self.assertEqual(c3, 409)
        self.assertEqual(b3["error"]["code"], "idempotency_conflict")

        self.client.wait_operation(b1["operation_id"])
        self.client.delete_sandbox(b1["sandbox_id"])

    def test_03_bwrap_isolation_and_sse_streaming(self) -> None:
        sbx_a = self.client.create_sandbox(
            template="arcsand-general:latest",
            name="box-a",
            env={"SECRET_TAG": "ALPHA_ONLY"},
        )
        sbx_b = self.client.create_sandbox(
            template="arcsand-general:latest",
            name="box-b",
            env={"SECRET_TAG": "BETA_ONLY"},
        )
        try:
            self.client.write_file(sbx_a["sandbox_id"], "/workspace/secret.txt", b"top-secret-alpha")

            # Box A reads its own file, env, and forwarded PaddleOCR endpoint
            res_a = self.client.run_command(
                sbx_a["sandbox_id"],
                [
                    "sh",
                    "-c",
                    'cat /workspace/secret.txt; printf "|%s|%s|%s" "$SECRET_TAG" "$ARCSAND_OCR_SERVICE_URL" '
                    '"$CYBERARC_PADDLEOCRVL_SERVICE_URL"',
                ],
            )
            self.assertEqual(res_a.exit_code, 0)
            self.assertEqual(
                res_a.stdout_text,
                "top-secret-alpha|ALPHA_ONLY|http://127.0.0.1:8119|http://127.0.0.1:8119",
            )

            # Box B MUST NOT see Box A's file or env
            res_b = self.client.run_command(
                sbx_b["sandbox_id"],
                ["sh", "-c", 'test ! -e /workspace/secret.txt && printf "%s" "$SECRET_TAG"'],
            )
            self.assertEqual(res_b.exit_code, 0)
            self.assertEqual(res_b.stdout_text, "BETA_ONLY")

            # Management token MUST be rejected on SSE event stream endpoint
            code, err = self._raw_http(
                "GET",
                f"/v1/sessions/{res_a.session_id}/events",
                headers={"Authorization": f"Bearer {self.token}"},
            )
            self.assertEqual(code, 401)
            self.assertEqual(err["error"]["code"], "unauthorized")

            # Single-shot create+attach with Accept: text/event-stream
            req = Request(
                f"{self.base_url}/v1/sandboxes/{sbx_a['sandbox_id']}/commands",
                data=json.dumps({"command": ["sh", "-c", 'printf "stream-ok"; printf "err-ok" >&2']}).encode(),
                headers={
                    "Authorization": f"Bearer {self.token}",
                    "Idempotency-Key": "single-shot-sse-1",
                    "Content-Type": "application/json",
                    "Accept": "text/event-stream",
                },
                method="POST",
            )
            with urlopen(req, timeout=15) as resp:
                raw_sse = resp.read().decode("utf-8")
            self.assertIn('"type":"command"', raw_sse)
            self.assertIn(base64.b64encode(b"stream-ok").decode(), raw_sse)
            self.assertIn(base64.b64encode(b"err-ok").decode(), raw_sse)
            self.assertIn('"type":"process_exited","exit_code":0', raw_sse)
        finally:
            self.client.delete_sandbox(sbx_a["sandbox_id"])
            self.client.delete_sandbox(sbx_b["sandbox_id"])

    def test_04_files_jail_and_lifecycle_pause_suspend_wake(self) -> None:
        sbx = self.client.create_sandbox(template="arcsand-cyber:latest", name="lifecycle-box")
        sbx_id = sbx["sandbox_id"]
        auth = {"Authorization": f"Bearer {self.token}"}
        try:
            # Traversal outside sandbox roots must fail with 403
            code, err = self._raw_http(
                "POST",
                f"/v1/sandboxes/{sbx_id}/files:read",
                body={"path": "/etc/passwd"},
                headers=auth,
            )
            self.assertEqual(code, 403)
            self.assertEqual(err["error"]["code"], "forbidden")

            code, _ = self._raw_http(
                "POST",
                f"/v1/sandboxes/{sbx_id}/files:write",
                body={"path": "/workspace/../../escape.txt", "content_base64": base64.b64encode(b"x").decode()},
                headers={**auth, "Idempotency-Key": "escape-1"},
            )
            self.assertEqual(code, 403)

            # Valid file write -> pause -> command gets 409 conflict -> wake -> suspend -> wake -> file intact
            self.client.write_file(sbx_id, "/workspace/ledger.csv", b"date,amount\n2026-12-27,5000\n")
            entries = self.client.list_dir(sbx_id, "/workspace")
            self.assertTrue(any(e["name"] == "ledger.csv" for e in entries))

            self.client.pause(sbx_id)
            self.assertEqual(self.client.get_sandbox(sbx_id)["state"], "paused")

            code, conflict = self._raw_http(
                "POST",
                f"/v1/sandboxes/{sbx_id}/commands",
                body={"command": ["echo", "hi"]},
                headers={**auth, "Idempotency-Key": "paused-cmd-1"},
            )
            self.assertEqual(code, 409)
            self.assertEqual(conflict["error"]["code"], "conflict")

            self.client.wake(sbx_id)
            self.assertEqual(self.client.get_sandbox(sbx_id)["state"], "running")

            # Suspend snapshots workspace and removes live directory; wake restores exact bytes
            self.client.suspend(sbx_id)
            self.assertEqual(self.client.get_sandbox(sbx_id)["state"], "suspended")
            self.assertFalse((Path(self.tmpdir.name) / "sandboxes" / sbx_id).exists())

            self.client.wake(sbx_id)
            self.assertEqual(self.client.get_sandbox(sbx_id)["state"], "running")
            restored = self.client.read_file(sbx_id, "/workspace/ledger.csv")
            self.assertEqual(restored, b"date,amount\n2026-12-27,5000\n")

            # Walkthrough script runs cleanly end-to-end
            env = {**os.environ, "ARCSAND_API_URL": self.base_url, "ARCSAND_API_TOKEN": self.token}
            proc = subprocess.run(
                [sys.executable, str(REPO_ROOT / "examples" / "first_sandbox.py")],
                env=env,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stdout + proc.stderr)
            self.assertIn("Hello from ArcSand", proc.stdout)
            self.assertIn("Restored after wake: 'ArcSand persistent note'", proc.stdout)
        finally:
            self.client.delete_sandbox(sbx_id)

        # Deleted sandbox returns 404
        code, _ = self._raw_http("GET", f"/v1/sandboxes/{sbx_id}", headers=auth)
        self.assertEqual(code, 404)

    def test_05_readonly_skills_mount_isolation(self) -> None:
        auth = {"Authorization": f"Bearer {self.token}"}
        skills_dir = Path(self.tmpdir.name) / "host_skills"
        sample_skill = skills_dir / "pdf"
        sample_skill.mkdir(parents=True)
        skill_md = sample_skill / "SKILL.md"
        skill_md.write_text("# PDF Skill\nUse PaddleOCR-VL-1.8.\n", encoding="utf-8")
        helper_py = sample_skill / "helper.py"
        helper_py.write_text("print('SKILL_HELPER_OK')\n", encoding="utf-8")

        # Read-write mount rejected by default (ARCSAND_ALLOW_RW_MOUNTS=0)
        code, rw_err = self._raw_http(
            "POST",
            "/v1/sandboxes",
            body={
                "template": "arcsand-general:latest",
                "mounts": [
                    {
                        "source": str(skills_dir),
                        "target": "/home/user/.config/opencode/skills",
                        "read_only": False,
                    }
                ],
            },
            headers={**auth, "Idempotency-Key": "rw-mount-reject-1"},
        )
        self.assertEqual(code, 400)
        self.assertEqual(rw_err["error"]["code"], "invalid_request")

        # Protected target path (/etc) rejected with 400
        code, prot_err = self._raw_http(
            "POST",
            "/v1/sandboxes",
            body={
                "template": "arcsand-general:latest",
                "mounts": [{"source": str(skills_dir), "target": "/etc/skills", "read_only": True}],
            },
            headers={**auth, "Idempotency-Key": "prot-mount-reject-1"},
        )
        self.assertEqual(code, 400)
        self.assertEqual(prot_err["error"]["code"], "invalid_request")

        # Valid read-only skills mount works: sandbox can read & execute, cannot modify host
        sbx = self.client.create_sandbox(
            template="arcsand-general:latest",
            name="skills-mount-test",
            mounts=[
                {
                    "source": str(skills_dir),
                    "target": "/home/user/.config/opencode/skills",
                    "read_only": True,
                }
            ],
        )
        sbx_id = sbx["sandbox_id"]
        try:
            self.assertEqual(len(sbx["mounts"]), 1)
            self.assertEqual(sbx["mounts"][0]["target"], "/home/user/.config/opencode/skills")
            self.assertTrue(sbx["mounts"][0]["read_only"])

            read_res = self.client.run_command(
                sbx_id,
                [
                    "python3",
                    "-c",
                    (
                        "from pathlib import Path; "
                        "print(Path('/home/user/.config/opencode/skills/pdf/SKILL.md').read_text().strip())"
                    ),
                ],
            )
            self.assertEqual(read_res.exit_code, 0, msg=read_res.stderr.decode("utf-8", "replace"))
            self.assertIn("PaddleOCR-VL-1.8", read_res.stdout.decode("utf-8"))

            exec_res = self.client.run_command(
                sbx_id,
                ["python3", "/home/user/.config/opencode/skills/pdf/helper.py"],
            )
            self.assertEqual(exec_res.exit_code, 0)
            self.assertEqual(exec_res.stdout.decode("utf-8").strip(), "SKILL_HELPER_OK")

            # Attempt to mutate read-only mount inside sandbox must fail
            tamper_res = self.client.run_command(
                sbx_id,
                [
                    "python3",
                    "-c",
                    "open('/home/user/.config/opencode/skills/pdf/SKILL.md', 'w').write('TAMPERED')",
                ],
            )
            self.assertNotEqual(tamper_res.exit_code, 0)
            self.assertEqual(skill_md.read_text(encoding="utf-8"), "# PDF Skill\nUse PaddleOCR-VL-1.8.\n")
        finally:
            self.client.delete_sandbox(sbx_id)


if __name__ == "__main__":
    unittest.main(verbosity=2)
