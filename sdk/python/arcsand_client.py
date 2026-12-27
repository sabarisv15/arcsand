"""Zero-dependency standard-library Python client for ArcSand v1 API."""

from __future__ import annotations

import base64
import json
import time
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


_HTTP = build_opener(ProxyHandler({}), _NoRedirect())


@dataclass
class CommandResult:
    session_id: str
    process_id: str
    exit_code: int
    exit_status: str
    stdout: bytes
    stderr: bytes
    output_truncated: bool

    @property
    def stdout_text(self) -> str:
        return self.stdout.decode("utf-8", errors="replace")

    @property
    def stderr_text(self) -> str:
        return self.stderr.decode("utf-8", errors="replace")


class ArcSandClient:
    """Client enforcing separate management vs command-attachment tokens and safe retries."""

    def __init__(self, api_url: str, api_token: str, *, timeout: float = 30.0) -> None:
        self.api_url = api_url.rstrip("/")
        self.api_token = api_token
        self.timeout = timeout
        parsed = urlsplit(self.api_url)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError(f"Invalid api_url: {api_url!r}")
        if parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            raise ValueError("Plain HTTP is permitted only on loopback; use HTTPS for remote hosts")

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self.api_token}",
            "Accept": "application/json",
        }
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode("utf-8")
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        req = Request(self.api_url + path, data=data, headers=headers, method=method)
        try:
            with _HTTP.open(req, timeout=timeout or self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except HTTPError as err:
            with err:
                detail = err.read(4096).decode("utf-8", errors="replace")
            raise RuntimeError(f"{method} {path} -> HTTP {err.code}: {detail}") from err

    def wait_operation(self, operation_id: str, *, timeout: float = 120.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            op = self._request("GET", f"/v1/operations/{operation_id}")
            if op["state"] == "succeeded":
                return op
            if op["state"] in {"failed", "canceled", "expired"}:
                raise RuntimeError(f"Operation {operation_id} ended in state {op['state']}: {op.get('error')}")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out waiting for operation {operation_id}")
            time.sleep(0.1)

    def create_sandbox(
        self,
        *,
        template: str = "arcsand-general:latest",
        name: str | None = None,
        metadata: dict[str, str] | None = None,
        env: dict[str, str] | None = None,
        mounts: list[dict[str, Any]] | None = None,
        resources: dict[str, int] | None = None,
        idle_timeout: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"template": template}
        if name is not None:
            body["name"] = name
        if metadata:
            body["metadata"] = metadata
        if env:
            body["env"] = env
        if mounts:
            body["mounts"] = mounts
        if resources:
            body["resources"] = resources
        if idle_timeout:
            body["idle_timeout"] = idle_timeout
        key = idempotency_key or f"create-{uuid.uuid4().hex}"
        created = self._request("POST", "/v1/sandboxes", body=body, idempotency_key=key)
        self.wait_operation(created["operation_id"])
        return self._request("GET", f"/v1/sandboxes/{created['sandbox_id']}")

    def get_sandbox(self, sandbox_id: str) -> dict[str, Any]:
        return self._request("GET", f"/v1/sandboxes/{sandbox_id}")

    def list_sandboxes(self, limit: int = 50, cursor: str | None = None) -> dict[str, Any]:
        qs = f"?limit={limit}" + (f"&cursor={cursor}" if cursor else "")
        return self._request("GET", f"/v1/sandboxes{qs}")

    def pause(self, sandbox_id: str) -> dict[str, Any]:
        res = self._request("POST", f"/v1/sandboxes/{sandbox_id}:pause", idempotency_key=f"pause-{uuid.uuid4().hex}")
        return self.wait_operation(res["operation_id"])

    def suspend(self, sandbox_id: str) -> dict[str, Any]:
        res = self._request("POST", f"/v1/sandboxes/{sandbox_id}:suspend", idempotency_key=f"suspend-{uuid.uuid4().hex}")
        return self.wait_operation(res["operation_id"])

    def wake(self, sandbox_id: str) -> dict[str, Any]:
        res = self._request("POST", f"/v1/sandboxes/{sandbox_id}:wake", idempotency_key=f"wake-{uuid.uuid4().hex}")
        return self.wait_operation(res["operation_id"])

    def delete_sandbox(self, sandbox_id: str) -> dict[str, Any]:
        res = self._request("DELETE", f"/v1/sandboxes/{sandbox_id}", idempotency_key=f"delete-{uuid.uuid4().hex}")
        return self.wait_operation(res["operation_id"])

    def run_command(
        self,
        sandbox_id: str,
        command: list[str],
        *,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout: str | None = "60s",
        stream_timeout: float = 90.0,
    ) -> CommandResult:
        body: dict[str, Any] = {"command": command}
        if cwd:
            body["cwd"] = cwd
        if env:
            body["env"] = env
        if timeout:
            body["timeout"] = timeout
        cmd = self._request(
            "POST",
            f"/v1/sandboxes/{sandbox_id}/commands",
            body=body,
            idempotency_key=f"cmd-{uuid.uuid4().hex}",
        )
        session_id = cmd["session_id"]
        attach = cmd["attach"]
        expected_path = f"/v1/sessions/{session_id}/events"
        if attach["events_url"] != expected_path:
            raise ValueError(f"Unexpected events_url: {attach['events_url']!r}")

        req = Request(
            self.api_url + expected_path,
            headers={
                "Authorization": f"Bearer {attach['token']}",
                "Accept": "text/event-stream",
            },
            method="GET",
        )
        stdout_buf = bytearray()
        stderr_buf = bytearray()
        exit_code: int | None = None
        exit_status = "unknown"
        truncated = False

        with _HTTP.open(req, timeout=stream_timeout) as resp:
            data_lines: list[bytes] = []
            for raw_line in resp:
                line = raw_line.rstrip(b"\r\n")
                if not line:
                    if data_lines:
                        frame = json.loads(b"\n".join(data_lines).decode("utf-8"))
                        data_lines.clear()
                        kind = frame.get("type")
                        if kind == "stdout":
                            stdout_buf.extend(base64.b64decode(frame["data_base64"], validate=True))
                        elif kind == "stderr":
                            stderr_buf.extend(base64.b64decode(frame["data_base64"], validate=True))
                        elif kind == "process_exited":
                            exit_code = int(frame["exit_code"])
                            exit_status = str(frame.get("exit_status", "completed"))
                            truncated = bool(frame.get("output_truncated", False))
                        elif kind == "error":
                            raise RuntimeError(f"Command stream error: {frame}")
                else:
                    field, _, val = line.partition(b":")
                    if field == b"data":
                        data_lines.append(val[1:] if val.startswith(b" ") else val)

        if exit_code is None:
            raise RuntimeError("Command event stream ended without process_exited frame")
        return CommandResult(
            session_id=session_id,
            process_id=cmd["process_id"],
            exit_code=exit_code,
            exit_status=exit_status,
            stdout=bytes(stdout_buf),
            stderr=bytes(stderr_buf),
            output_truncated=truncated,
        )

    def write_file(self, sandbox_id: str, path: str, content: bytes) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/v1/sandboxes/{sandbox_id}/files:write",
            body={"path": path, "content_base64": base64.b64encode(content).decode("ascii")},
            idempotency_key=f"write-{uuid.uuid4().hex}",
        )

    def read_file(self, sandbox_id: str, path: str) -> bytes:
        resp = self._request("POST", f"/v1/sandboxes/{sandbox_id}/files:read", body={"path": path})
        return base64.b64decode(resp["content_base64"], validate=True)

    def list_dir(self, sandbox_id: str, path: str = "/workspace") -> list[dict[str, Any]]:
        resp = self._request("POST", f"/v1/sandboxes/{sandbox_id}/files:list", body={"path": path})
        return list(resp["entries"])
