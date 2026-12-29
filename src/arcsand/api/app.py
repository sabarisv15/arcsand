"""ArcSand v1 HTTP + SSE Sandbox API Server.

Implements separate lifetimes for sandboxes, asynchronous lifecycle operations,
and command execution sessions with scoped attachment tokens, idempotency keys,
live base64 SSE streams, Last-Event-ID replay, and 15-minute post-exit retention.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import secrets
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse

from ..auth import (
    extract_bearer_token,
    mint_attach_token,
    verify_attach_token,
    verify_management_token,
)
from ..config import (
    ArcSandConfig,
    DEFAULT_SKILLS_TARGET,
    MAX_STREAM_RETAINED_EVENTS,
    PROCESS_RETENTION_SECS,
)
from ..models import (
    AuthSessionRequest,
    CreateCommandRequest,
    CreateSandboxRequest,
    FilePathRequest,
    FileWriteRequest,
    SignalProcessRequest,
    UpdateSandboxRequest,
    parse_duration_secs,
    validate_idempotency_key,
)
from ..runtime.base import ProcessHandle, RuntimeBackend
from ..runtime.bwrap import BwrapBackend
from ..runtime.docker_backend import DockerBackend
from ..store import StateStore, request_fingerprint
from ..templates import discover_templates
from ..version import __version__


_log = logging.getLogger("arcsand.api")

IDLE_RECONCILE_INTERVAL_SECS = 30.0


class UnknownTemplateError(ValueError):
    """The requested template is not one of the templates discovered on this host."""


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(12)}"


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _api_error(
    status_code: int,
    code: str,
    message: str,
    *,
    retryable: bool = False,
    details: list[dict[str, Any]] | None = None,
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={
            "error": {
                "code": code,
                "message": message,
                "retryable": retryable,
                "details": details or [],
            }
        },
    )


@dataclass
class LiveSession:
    session_id: str
    sandbox_id: str
    command: list[str]
    cwd: str | None
    env: dict[str, str]
    timeout_secs: int | None
    started: bool = False
    finished: bool = False
    output_truncated: bool = False
    exit_code: int | None = None
    exit_status: str | None = None
    handle: ProcessHandle | None = None
    next_seq: int = 1
    events: deque[tuple[int, dict[str, Any]]] = field(
        default_factory=lambda: deque(maxlen=MAX_STREAM_RETAINED_EVENTS)
    )
    first_retained_seq: int = 1
    subscribers: set[asyncio.Queue[tuple[int, dict[str, Any]] | None]] = field(default_factory=set)
    runner_task: asyncio.Task[None] | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class ArcSandService:
    def __init__(self, config: ArcSandConfig) -> None:
        self.config = config
        self.config.data_dir.mkdir(parents=True, exist_ok=True)
        self.store = StateStore(config.db_path())
        backend_name = config.resolved_backend()
        if backend_name == "bwrap":
            self.backend: RuntimeBackend = BwrapBackend(config)
        elif backend_name == "docker":
            self.backend = DockerBackend(config)
        else:
            raise ValueError(f"Unsupported backend: {backend_name}")
        self.sessions: dict[str, LiveSession] = {}
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._idle_task: asyncio.Task[None] | None = None
        self._auto_suspending: set[str] = set()

    def _track(self, task: asyncio.Task[Any]) -> None:
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)

    def discover_templates(self) -> list[dict[str, Any]]:
        return discover_templates(self.config.templates_dir)

    def resolve_template(self, template_ref: str) -> dict[str, Any]:
        """Map a caller-supplied template to a discovered template (strict allowlist).

        Accepts exactly the template name, its ``<name>:latest`` reference, or its content
        digest. Anything else, including registry-qualified image references and other tags, is
        rejected so callers can never make the backend run an arbitrary image.
        """
        for t in self.discover_templates():
            if template_ref in (t["name"], t["reference"], t["digest"]):
                return t
        raise UnknownTemplateError(template_ref)

    def resolve_template_digest(self, template_ref: str) -> str:
        return self.resolve_template(template_ref)["digest"]

    async def readiness(self) -> dict[str, Any]:
        """Real readiness: the backend must be able to start a sandbox right now."""
        templates = [t["reference"] for t in self.discover_templates()]
        reasons: list[str] = []
        try:
            if isinstance(self.backend, DockerBackend):
                report = await self.backend.readiness(templates)
            else:
                report = await self.backend.readiness()
        except Exception as exc:  # noqa: BLE001 - surfaced as a readiness diagnostic
            report = {"ready": False, "checks": {}, "reasons": [f"backend readiness probe failed: {exc}"]}
        reasons.extend(report.get("reasons", []))
        if not templates:
            reasons.append(f"no sandbox templates found in {self.config.templates_dir}")
        try:
            self.store.list_sandboxes(limit=1)
            store_ok = True
        except Exception as exc:  # noqa: BLE001 - surfaced as a readiness diagnostic
            store_ok = False
            reasons.append(f"state store unavailable: {exc}")
        return {
            "ready": not reasons,
            "backend": self.backend.name,
            "templates": templates,
            "checks": {**report.get("checks", {}), "state_store": store_ok},
            "reasons": reasons,
        }

    async def start_background_loops(self) -> None:
        self._idle_task = asyncio.create_task(self._idle_reconciler())

    async def shutdown(self) -> None:
        if self._idle_task:
            self._idle_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._idle_task
        for task in list(self._bg_tasks):
            task.cancel()
        if self._bg_tasks:
            await asyncio.gather(*self._bg_tasks, return_exceptions=True)
        self.store.close()

    def reconcile_idle_once(self, now: float | None = None) -> list[str]:
        """Queue auto-suspend for every idle running sandbox, walking all pages of the store."""
        now = time.time() if now is None else now
        queued: list[str] = []
        cursor: str | None = None
        while True:
            sandboxes, cursor = self.store.list_sandboxes(limit=200, cursor=cursor)
            for sbx in sandboxes:
                if sbx["state"] != "running":
                    continue
                if now - sbx["last_activity_ts"] < sbx["idle_timeout_secs"]:
                    continue
                sandbox_id = sbx["sandbox_id"]
                if sandbox_id in self._auto_suspending:
                    continue  # a previous sweep's suspend is still in flight
                try:
                    op_id = _new_id("op")
                    self.store.create_operation(op_id, sandbox_id, "auto_suspend", "running")
                    self._auto_suspending.add(sandbox_id)
                    task = asyncio.create_task(self._run_suspend(sandbox_id, op_id))
                    task.add_done_callback(lambda _t, sid=sandbox_id: self._auto_suspending.discard(sid))
                    self._track(task)
                    queued.append(sandbox_id)
                except Exception:  # noqa: BLE001 - one bad sandbox must not stop the sweep
                    self._auto_suspending.discard(sandbox_id)
                    _log.exception("auto-suspend scheduling failed for %s", sandbox_id)
            if not cursor:
                return queued

    async def _idle_reconciler(self) -> None:
        """Background sweep. Any failure is logged and the loop keeps running."""
        while True:
            await asyncio.sleep(IDLE_RECONCILE_INTERVAL_SECS)
            try:
                self.reconcile_idle_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the reconciler must survive transient errors
                _log.exception("idle reconciler sweep failed; retrying in %ss", IDLE_RECONCILE_INTERVAL_SECS)

    async def _run_create(self, sandbox_id: str, op_id: str) -> None:
        self.store.update_operation(op_id, "running")
        try:
            sbx = self.store.get_sandbox(sandbox_id)
            if sbx is None:
                raise RuntimeError("Sandbox record vanished")
            ref = await self.backend.create_sandbox(sbx)
            self.store.update_sandbox(sandbox_id, state="running", backend_ref=ref, last_activity_ts=time.time())
            self.store.update_operation(op_id, "succeeded")
        except Exception as exc:
            self.store.update_sandbox(sandbox_id, state="failed")
            self.store.update_operation(op_id, "failed", {"code": "create_failed", "message": str(exc)})

    async def _run_pause(self, sandbox_id: str, op_id: str) -> None:
        self.store.update_operation(op_id, "running")
        try:
            sbx = self.store.get_sandbox(sandbox_id)
            if not sbx:
                raise RuntimeError("Sandbox not found")
            await self.backend.pause_sandbox(sbx)
            self.store.update_sandbox(sandbox_id, state="paused")
            self.store.update_operation(op_id, "succeeded")
        except Exception as exc:
            self.store.update_operation(op_id, "failed", {"code": "pause_failed", "message": str(exc)})

    async def _run_suspend(self, sandbox_id: str, op_id: str) -> None:
        self.store.update_operation(op_id, "running")
        try:
            sbx = self.store.get_sandbox(sandbox_id)
            if not sbx:
                raise RuntimeError("Sandbox not found")
            snap_ref = await self.backend.suspend_sandbox(sbx)
            self.store.update_sandbox(sandbox_id, state="suspended", backend_ref=snap_ref)
            self.store.update_operation(op_id, "succeeded")
        except Exception as exc:
            _log.warning("suspend of %s failed: %s", sandbox_id, exc)
            self.store.update_operation(op_id, "failed", {"code": "suspend_failed", "message": str(exc)})

    async def _run_wake(self, sandbox_id: str, op_id: str, prev_state: str) -> None:
        self.store.update_operation(op_id, "running")
        try:
            sbx = self.store.get_sandbox(sandbox_id)
            if not sbx:
                raise RuntimeError("Sandbox not found")
            if prev_state == "paused":
                await self.backend.resume_sandbox(sbx)
                self.store.update_sandbox(sandbox_id, state="running", last_activity_ts=time.time())
            elif prev_state == "suspended":
                ref = await self.backend.restore_sandbox(sbx)
                self.store.update_sandbox(sandbox_id, state="running", backend_ref=ref, last_activity_ts=time.time())
            self.store.update_operation(op_id, "succeeded")
        except Exception as exc:
            self.store.update_operation(op_id, "failed", {"code": "wake_failed", "message": str(exc)})

    async def _run_delete(self, sandbox_id: str, op_id: str) -> None:
        self.store.update_operation(op_id, "running")
        try:
            sbx = self.store.get_sandbox(sandbox_id)
            if sbx:
                await self.backend.delete_sandbox(sbx)
            self.store.update_sandbox(sandbox_id, state="deleted")
            self.store.update_operation(op_id, "succeeded")
        except Exception as exc:
            self.store.update_operation(op_id, "failed", {"code": "delete_failed", "message": str(exc)})

    # ── Command session streaming ────────────────────────────────────────────

    def _publish_event(self, sess: LiveSession, payload: dict[str, Any]) -> None:
        seq = sess.next_seq
        sess.next_seq += 1
        if len(sess.events) == MAX_STREAM_RETAINED_EVENTS:
            sess.output_truncated = True
            sess.first_retained_seq = sess.events[1][0]
        sess.events.append((seq, payload))
        for q in list(sess.subscribers):
            q.put_nowait((seq, payload))

    def _close_subscribers(self, sess: LiveSession) -> None:
        for q in list(sess.subscribers):
            q.put_nowait(None)

    async def ensure_session_started(self, sess: LiveSession) -> None:
        async with sess.lock:
            if sess.started:
                return
            sess.started = True
            sbx = self.store.get_sandbox(sess.sandbox_id)
            if not sbx or sbx["state"] != "running":
                self._publish_event(
                    sess,
                    {"type": "error", "code": "sandbox_not_running", "message": "Sandbox is not running", "retryable": False},
                )
                sess.finished = True
                self._close_subscribers(sess)
                return
            self.store.touch_sandbox(sess.sandbox_id)
            self.store.update_command_session(sess.session_id, state="running", started_at=_now_iso())
            sess.runner_task = asyncio.create_task(self._execute_session(sbx, sess))
            self._track(sess.runner_task)

    async def _execute_session(self, sandbox: dict[str, Any], sess: LiveSession) -> None:
        timed_out = False
        try:
            handle = await self.backend.start_process(
                sandbox,
                sess.session_id,
                sess.command,
                sess.cwd,
                sess.env,
            )
            sess.handle = handle

            async def _pump(stream: asyncio.StreamReader | None, kind: str) -> None:
                if stream is None:
                    return
                while True:
                    chunk = await stream.read(16384)
                    if not chunk:
                        break
                    self._publish_event(
                        sess,
                        {"type": kind, "data_base64": base64.b64encode(chunk).decode("ascii")},
                    )

            pumps = asyncio.gather(
                _pump(handle.proc.stdout, "stdout"),
                _pump(handle.proc.stderr, "stderr"),
            )

            if sess.timeout_secs is not None:
                try:
                    await asyncio.wait_for(handle.proc.wait(), timeout=sess.timeout_secs)
                except asyncio.TimeoutError:
                    timed_out = True
                    await self.backend.signal_process(handle, "SIGKILL")
                    await handle.proc.wait()
            else:
                await handle.proc.wait()

            await pumps
            rc = handle.proc.returncode if handle.proc.returncode is not None else -1
            status = "timed_out" if timed_out else ("completed" if rc == 0 else "failed")
            sess.exit_code = rc
            sess.exit_status = status
            sess.finished = True
            self.store.update_command_session(
                sess.session_id,
                state="exited",
                exit_code=rc,
                exit_status=status,
                output_truncated=sess.output_truncated,
                exited_at=_now_iso(),
                exited_ts=time.time(),
            )
            self._publish_event(
                sess,
                {
                    "type": "process_exited",
                    "exit_code": rc,
                    "exit_status": status,
                    "output_truncated": sess.output_truncated,
                },
            )
        except Exception as exc:
            sess.exit_code = -1
            sess.exit_status = "failed"
            sess.finished = True
            self.store.update_command_session(
                sess.session_id,
                state="exited",
                exit_code=-1,
                exit_status="failed",
                exited_at=_now_iso(),
                exited_ts=time.time(),
            )
            self._publish_event(
                sess,
                {"type": "error", "code": "execution_error", "message": str(exc), "retryable": False},
            )
        finally:
            self.backend.unregister_process(sess.sandbox_id, sess.session_id)
            self._close_subscribers(sess)


def _format_sse(seq: int | None, payload: dict[str, Any]) -> bytes:
    lines: list[str] = []
    if seq is not None:
        lines.append(f"id: {seq}")
    lines.append(f"data: {json.dumps(payload, separators=(',', ':'))}")
    return ("\n".join(lines) + "\n\n").encode("utf-8")


def create_app(config: ArcSandConfig | None = None) -> FastAPI:
    cfg = config or ArcSandConfig()
    svc = ArcSandService(cfg)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        await svc.start_background_loops()
        try:
            yield
        finally:
            await svc.shutdown()

    app = FastAPI(
        title="ArcSand Sandbox API",
        version=__version__,
        description="Production-ready pluggable sandbox platform for ArcNave and Cyber-Arc.",
        lifespan=lifespan,
    )
    app.state.service = svc

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(_req: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{"key": "field", "value": ".".join(str(x) for x in e.get("loc", []))} for e in exc.errors()]
        return _api_error(400, "invalid_request", str(exc.errors()[0].get("msg", "Invalid request")), details=details)

    @app.exception_handler(HTTPException)
    async def _http_handler(_req: Request, exc: HTTPException) -> JSONResponse:
        if isinstance(exc.detail, dict) and "code" in exc.detail:
            return JSONResponse(status_code=exc.status_code, content={"error": exc.detail})
        return _api_error(exc.status_code, "http_error", str(exc.detail))

    def _require_mgmt_auth(authorization: str | None) -> None:
        token = extract_bearer_token(authorization)
        if not verify_management_token(token, cfg.api_token):
            raise HTTPException(
                status_code=401,
                detail={"code": "unauthorized", "message": "Invalid or missing management bearer token", "retryable": False, "details": []},
            )

    def _require_idem_key(idempotency_key: str | None) -> str:
        try:
            return validate_idempotency_key(idempotency_key)
        except ValueError as exc:
            raise HTTPException(
                status_code=400,
                detail={"code": "invalid_request", "message": str(exc), "retryable": False, "details": [{"key": "header", "value": "Idempotency-Key"}]},
            ) from exc

    def _require_running_sandbox(sandbox_id: str) -> dict[str, Any]:
        sbx = svc.store.get_sandbox(sandbox_id)
        if sbx is None or sbx["state"] == "deleted":
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": f"Sandbox {sandbox_id} not found", "retryable": False, "details": []},
            )
        if sbx["state"] != "running":
            details = [
                {"key": "reason", "value": "sandbox_not_running"},
                {"key": "state", "value": sbx["state"]},
            ]
            if sbx["state"] in {"paused", "suspended"}:
                details.append({"key": "wake", "value": f"POST /v1/sandboxes/{sandbox_id}:wake"})
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "conflict",
                    "message": f"sandbox is {sbx['state']}, not running",
                    "retryable": False,
                    "details": details,
                },
            )
        return sbx

    def _public_sandbox(sbx: dict[str, Any]) -> dict[str, Any]:
        return {
            "sandbox_id": sbx["sandbox_id"],
            "template": sbx["template"],
            "template_digest": sbx["template_digest"],
            "runtime": sbx["runtime"],
            "state": sbx["state"],
            "name": sbx["name"],
            "metadata": sbx["metadata"],
            "mounts": sbx.get("mounts", []),
            "resources": sbx["resources"],
            "idle_timeout_secs": sbx["idle_timeout_secs"],
            "created_at": sbx["created_at"],
            "updated_at": sbx["updated_at"],
        }

    # ── Health & Auth ────────────────────────────────────────────────────────

    @app.get("/healthz")
    @app.get("/v1/health")
    async def healthz() -> dict[str, Any]:
        return {"status": "ok", "version": __version__, "backend": svc.backend.name}

    @app.get("/readyz")
    @app.get("/v1/ready")
    async def readyz() -> JSONResponse:
        report = await svc.readiness()
        return JSONResponse(status_code=200 if report["ready"] else 503, content=report)

    @app.post("/auth/v1/sessions")
    async def auth_session(body: AuthSessionRequest) -> dict[str, Any]:
        if not cfg.admin_password:
            raise HTTPException(
                status_code=403,
                detail={"code": "auth_disabled", "message": "Password login disabled; use ARCSAND_API_TOKEN", "retryable": False, "details": []},
            )
        if body.email != cfg.admin_email or not verify_management_token(body.password, cfg.admin_password):
            raise HTTPException(
                status_code=401,
                detail={"code": "unauthorized", "message": "Invalid credentials", "retryable": False, "details": []},
            )
        return {"token": cfg.api_token, "email": cfg.admin_email, "role": "organization_admin"}

    @app.get("/v1/templates")
    async def list_templates(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        _require_mgmt_auth(authorization)
        return {"data": svc.discover_templates()}

    # ── Sandboxes ────────────────────────────────────────────────────────────

    @app.post("/v1/sandboxes", status_code=202)
    async def create_sandbox(
        body: CreateSandboxRequest,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> JSONResponse:
        _require_mgmt_auth(authorization)
        idem = _require_idem_key(idempotency_key)
        payload = body.model_dump()

        try:
            template = svc.resolve_template(body.template)
        except UnknownTemplateError:
            return _api_error(
                400,
                "invalid_request",
                f"Unknown template {body.template!r}; use one of the templates listed by GET /v1/templates",
                details=[{"key": "field", "value": "template"}],
            )

        if body.runtime not in (None, "auto", svc.backend.name):
            return _api_error(
                400,
                "invalid_request",
                f"runtime {body.runtime!r} is not available; this server runs the {svc.backend.name!r} backend",
                details=[{"key": "field", "value": "runtime"}],
            )

        if body.resources:
            if body.resources.vcpu and body.resources.vcpu > cfg.max_vcpu:
                return _api_error(400, "invalid_request", f"resources.vcpu exceeds maximum {cfg.max_vcpu}")
            if body.resources.memory_mib and body.resources.memory_mib > cfg.max_memory_mib:
                return _api_error(400, "invalid_request", f"resources.memory_mib exceeds maximum {cfg.max_memory_mib}")
            if body.resources.disk_mib and body.resources.disk_mib > cfg.max_disk_mib:
                return _api_error(400, "invalid_request", f"resources.disk_mib exceeds maximum {cfg.max_disk_mib}")

        resolved_mounts: list[dict[str, Any]] = []
        explicit_targets: set[str] = set()
        for m in body.mounts:
            if not m.read_only and not cfg.allow_rw_mounts:
                return _api_error(
                    400,
                    "invalid_request",
                    "Read-write mounts are disabled by default; set read_only=true or enable ARCSAND_ALLOW_RW_MOUNTS=1",
                )
            # Default deny: host directories are only mountable from operator-approved roots.
            # The check runs before any filesystem probing so callers cannot map the host.
            src_real = Path(m.source).resolve()
            if not cfg.allowed_mount_roots:
                return _api_error(
                    403,
                    "forbidden",
                    "Host mounts are disabled; set ARCSAND_ALLOWED_MOUNT_ROOTS to the host directories "
                    "sandboxes may mount",
                )
            if not any(src_real == root or root in src_real.parents for root in cfg.allowed_mount_roots):
                return _api_error(
                    403,
                    "forbidden",
                    f"Mount source {m.source!r} is outside ARCSAND_ALLOWED_MOUNT_ROOTS",
                )
            if not src_real.is_dir():
                return _api_error(400, "invalid_request", f"Mount source directory does not exist: {m.source}")
            resolved_mounts.append({"source": str(src_real), "target": m.target, "read_only": m.read_only})
            explicit_targets.add(m.target)

        if cfg.default_skills_dir and cfg.default_skills_dir.is_dir() and DEFAULT_SKILLS_TARGET not in explicit_targets:
            resolved_mounts.append(
                {"source": str(cfg.default_skills_dir), "target": DEFAULT_SKILLS_TARGET, "read_only": True}
            )

        fp = request_fingerprint("POST", "/v1/sandboxes", payload)
        status, cached_code, cached_body = svc.store.get_idempotency(idem, fp)
        if status == "conflict":
            return _api_error(409, "idempotency_conflict", "Idempotency-Key already used with different request body")
        if status == "hit" and cached_code and cached_body:
            return JSONResponse(status_code=cached_code, content=cached_body)

        sandbox_id = _new_id("sbx")
        op_id = _new_id("op")
        idle_secs = parse_duration_secs(body.idle_timeout) or cfg.default_idle_suspend_secs
        digest = template["digest"]

        svc.store.create_sandbox(
            {
                "sandbox_id": sandbox_id,
                # Always the canonical local reference, never the caller's raw string.
                "template": template["reference"],
                "template_digest": digest,
                "runtime": svc.backend.name,
                "state": "creating",
                "name": body.name,
                "metadata": body.metadata,
                "env": body.env,
                "mounts": resolved_mounts,
                "resources": body.resources.model_dump() if body.resources else {"vcpu": None, "memory_mib": None, "disk_mib": None},
                "idle_timeout_secs": idle_secs,
            }
        )
        svc.store.create_operation(op_id, sandbox_id, "create", "queued")
        svc._track(asyncio.create_task(svc._run_create(sandbox_id, op_id)))

        resp = {
            "sandbox_id": sandbox_id,
            "operation_id": op_id,
            "template": template["reference"],
            "template_digest": digest,
            "runtime": svc.backend.name,
            "state": "creating",
        }
        svc.store.save_idempotency(idem, fp, 202, resp)
        return JSONResponse(status_code=202, content=resp)

    @app.get("/v1/sandboxes")
    async def list_sandboxes(
        limit: int = Query(default=50, ge=1, le=200),
        cursor: str | None = Query(default=None),
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_mgmt_auth(authorization)
        items, next_cursor = svc.store.list_sandboxes(limit=limit, cursor=cursor)
        return {"data": [_public_sandbox(x) for x in items], "next_cursor": next_cursor}

    @app.get("/v1/sandboxes/{sandbox_id}")
    async def get_sandbox(sandbox_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
        _require_mgmt_auth(authorization)
        sbx = svc.store.get_sandbox(sandbox_id)
        if not sbx or sbx["state"] == "deleted":
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": f"Sandbox {sandbox_id} not found", "retryable": False, "details": []},
            )
        return _public_sandbox(sbx)

    @app.patch("/v1/sandboxes/{sandbox_id}")
    async def update_sandbox(
        sandbox_id: str,
        body: UpdateSandboxRequest,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_mgmt_auth(authorization)
        sbx = svc.store.get_sandbox(sandbox_id)
        if not sbx or sbx["state"] == "deleted":
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": f"Sandbox {sandbox_id} not found", "retryable": False, "details": []},
            )
        updates: dict[str, Any] = {}
        if body.name is not None:
            updates["name"] = body.name
        if body.metadata is not None:
            updates["metadata"] = body.metadata
        if body.idle_timeout is not None:
            updates["idle_timeout_secs"] = parse_duration_secs(body.idle_timeout)
        updated = svc.store.update_sandbox(sandbox_id, **updates) or sbx
        return _public_sandbox(updated)

    async def _lifecycle_mutation(
        sandbox_id: str,
        action: str,
        method: str,
        path: str,
        authorization: str | None,
        idempotency_key: str | None,
    ) -> JSONResponse:
        _require_mgmt_auth(authorization)
        idem = _require_idem_key(idempotency_key)
        fp = request_fingerprint(method, path, {"action": action})
        status, cached_code, cached_body = svc.store.get_idempotency(idem, fp)
        if status == "conflict":
            return _api_error(409, "idempotency_conflict", "Idempotency-Key already used with different request")
        if status == "hit" and cached_code and cached_body:
            return JSONResponse(status_code=cached_code, content=cached_body)

        sbx = svc.store.get_sandbox(sandbox_id)
        if not sbx or sbx["state"] == "deleted":
            return _api_error(404, "not_found", f"Sandbox {sandbox_id} not found")

        op_id = _new_id("op")
        if action == "pause":
            if sbx["state"] != "running":
                return _api_error(409, "conflict", f"Cannot pause sandbox in state {sbx['state']}")
            svc.store.create_operation(op_id, sandbox_id, "pause", "queued")
            svc._track(asyncio.create_task(svc._run_pause(sandbox_id, op_id)))
        elif action == "suspend":
            if sbx["state"] not in {"running", "paused"}:
                return _api_error(409, "conflict", f"Cannot suspend sandbox in state {sbx['state']}")
            svc.store.create_operation(op_id, sandbox_id, "suspend", "queued")
            svc._track(asyncio.create_task(svc._run_suspend(sandbox_id, op_id)))
        elif action == "wake":
            if sbx["state"] not in {"paused", "suspended", "running"}:
                return _api_error(409, "conflict", f"Cannot wake sandbox in state {sbx['state']}")
            svc.store.create_operation(op_id, sandbox_id, "wake", "queued")
            if sbx["state"] == "running":
                svc.store.update_operation(op_id, "succeeded")
            else:
                svc._track(asyncio.create_task(svc._run_wake(sandbox_id, op_id, sbx["state"])))
        elif action == "delete":
            svc.store.update_sandbox(sandbox_id, state="deleting")
            svc.store.create_operation(op_id, sandbox_id, "delete", "queued")
            svc._track(asyncio.create_task(svc._run_delete(sandbox_id, op_id)))

        resp = {"sandbox_id": sandbox_id, "operation_id": op_id, "kind": action}
        svc.store.save_idempotency(idem, fp, 202, resp)
        return JSONResponse(status_code=202, content=resp)

    @app.post("/v1/sandboxes/{sandbox_id}:pause", status_code=202)
    async def pause_sandbox(
        sandbox_id: str,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> JSONResponse:
        return await _lifecycle_mutation(
            sandbox_id, "pause", "POST", f"/v1/sandboxes/{sandbox_id}:pause", authorization, idempotency_key
        )

    @app.post("/v1/sandboxes/{sandbox_id}:suspend", status_code=202)
    async def suspend_sandbox(
        sandbox_id: str,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> JSONResponse:
        return await _lifecycle_mutation(
            sandbox_id, "suspend", "POST", f"/v1/sandboxes/{sandbox_id}:suspend", authorization, idempotency_key
        )

    @app.post("/v1/sandboxes/{sandbox_id}:wake", status_code=202)
    async def wake_sandbox(
        sandbox_id: str,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> JSONResponse:
        return await _lifecycle_mutation(
            sandbox_id, "wake", "POST", f"/v1/sandboxes/{sandbox_id}:wake", authorization, idempotency_key
        )

    @app.delete("/v1/sandboxes/{sandbox_id}", status_code=202)
    async def delete_sandbox(
        sandbox_id: str,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> JSONResponse:
        return await _lifecycle_mutation(
            sandbox_id, "delete", "DELETE", f"/v1/sandboxes/{sandbox_id}", authorization, idempotency_key
        )

    # ── Operations ───────────────────────────────────────────────────────────

    @app.get("/v1/operations/{operation_id}")
    async def get_operation(operation_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
        _require_mgmt_auth(authorization)
        op = svc.store.get_operation(operation_id)
        if not op:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": f"Operation {operation_id} not found", "retryable": False, "details": []},
            )
        return op

    # ── Commands, Processes & SSE Data Plane ─────────────────────────────────

    async def _stream_session_events(
        sess: LiveSession,
        last_event_id: str | None,
        initial_command_frame: dict[str, Any] | None = None,
    ) -> AsyncIterator[bytes]:
        if initial_command_frame is not None:
            yield _format_sse(None, {"type": "command", "command": initial_command_frame})

        await svc.ensure_session_started(sess)

        q: asyncio.Queue[tuple[int, dict[str, Any]] | None] = asyncio.Queue()
        sess.subscribers.add(q)
        try:
            resume_after = 0
            if last_event_id and last_event_id.isdigit():
                resume_after = int(last_event_id)
                if resume_after < sess.first_retained_seq - 1:
                    yield _format_sse(None, {"type": "resync_required", "message": "Requested event evicted from buffer"})
                    resume_after = 0

            last_sent = resume_after
            for seq, payload in list(sess.events):
                if seq > last_sent:
                    yield _format_sse(seq, payload)
                    last_sent = seq

            if sess.finished:
                return

            while True:
                item = await q.get()
                if item is None:
                    break
                seq, payload = item
                if seq > last_sent:
                    yield _format_sse(seq, payload)
                    last_sent = seq
        finally:
            sess.subscribers.discard(q)

    @app.post("/v1/sandboxes/{sandbox_id}/commands", status_code=201)
    async def create_command(
        sandbox_id: str,
        body: CreateCommandRequest,
        request: Request,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ):
        _require_mgmt_auth(authorization)
        idem = _require_idem_key(idempotency_key)
        _require_running_sandbox(sandbox_id)

        payload = body.model_dump()
        fp = request_fingerprint("POST", f"/v1/sandboxes/{sandbox_id}/commands", payload)
        status, cached_code, cached_body = svc.store.get_idempotency(idem, fp)
        if status == "conflict":
            return _api_error(409, "idempotency_conflict", "Idempotency-Key already used with different command")
        if status == "hit" and cached_code and cached_body:
            # Issue a fresh scoped attachment token on idempotent replay.
            sid = cached_body["session_id"]
            fresh_token = mint_attach_token(
                cfg.token_secret, session_id=sid, sandbox_id=sandbox_id, ttl_secs=cfg.attach_token_ttl_secs
            )
            replayed = dict(cached_body)
            replayed["attach"] = {**cached_body["attach"], "token": fresh_token}
            return JSONResponse(status_code=cached_code, content=replayed)

        proc_id = _new_id("proc")
        timeout_secs = parse_duration_secs(body.timeout)
        svc.store.create_command_session(
            {
                "session_id": proc_id,
                "process_id": proc_id,
                "sandbox_id": sandbox_id,
                "command": body.command,
                "cwd": body.cwd,
                "env": body.env,
                "timeout_secs": timeout_secs,
                "state": "created",
            }
        )
        sess = LiveSession(
            session_id=proc_id,
            sandbox_id=sandbox_id,
            command=body.command,
            cwd=body.cwd,
            env=body.env,
            timeout_secs=timeout_secs,
        )
        svc.sessions[proc_id] = sess

        attach_token = mint_attach_token(
            cfg.token_secret, session_id=proc_id, sandbox_id=sandbox_id, ttl_secs=cfg.attach_token_ttl_secs
        )
        events_path = f"/v1/sessions/{proc_id}/events"
        handle_resp = {
            "session_id": proc_id,
            "process_id": proc_id,
            "sandbox_id": sandbox_id,
            "attach": {"events_url": events_path, "token": attach_token},
        }
        svc.store.save_idempotency(idem, fp, 201, handle_resp)

        accept = (request.headers.get("accept") or "").lower()
        if "text/event-stream" in accept:
            return StreamingResponse(
                _stream_session_events(sess, None, initial_command_frame=handle_resp),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        return JSONResponse(status_code=201, content=handle_resp)

    @app.get("/v1/sessions/{session_id}/events")
    async def attach_session_events(
        session_id: str,
        authorization: str | None = Header(default=None),
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
    ):
        token = extract_bearer_token(authorization)
        claims = verify_attach_token(cfg.token_secret, token, expected_session_id=session_id)
        if not claims:
            return _api_error(401, "unauthorized", "Valid scoped session attachment token required")

        sess = svc.sessions.get(session_id)
        if sess is None:
            rec = svc.store.get_command_session(session_id)
            if not rec or rec["state"] != "exited" or not rec["exited_ts"]:
                return _api_error(404, "not_found", f"Session {session_id} not found")
            if time.time() - float(rec["exited_ts"]) > PROCESS_RETENTION_SECS:
                return _api_error(404, "not_found", f"Session {session_id} retention window expired")

            async def _exit_only() -> AsyncIterator[bytes]:
                yield _format_sse(
                    None,
                    {
                        "type": "process_exited",
                        "exit_code": rec["exit_code"],
                        "exit_status": rec["exit_status"],
                        "output_truncated": rec["output_truncated"],
                    },
                )

            return StreamingResponse(_exit_only(), media_type="text/event-stream")

        return StreamingResponse(
            _stream_session_events(sess, last_event_id),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/v1/sandboxes/{sandbox_id}/processes")
    async def list_processes(
        sandbox_id: str,
        limit: int = Query(default=50, ge=1, le=200),
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_mgmt_auth(authorization)
        _require_running_sandbox(sandbox_id)
        procs = svc.store.list_running_processes(sandbox_id, limit=limit)
        return {
            "data": [
                {
                    "process_id": p["process_id"],
                    "sandbox_id": p["sandbox_id"],
                    "command": p["command"],
                    "state": p["state"],
                    "started_at": p["started_at"],
                }
                for p in procs
            ],
            "next_cursor": None,
        }

    @app.get("/v1/sandboxes/{sandbox_id}/processes/{process_id}")
    async def get_process(
        sandbox_id: str,
        process_id: str,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_mgmt_auth(authorization)
        _require_running_sandbox(sandbox_id)
        rec = svc.store.get_command_session(process_id)
        if not rec or rec["sandbox_id"] != sandbox_id or rec["state"] == "created":
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": f"Process {process_id} not found", "retryable": False, "details": []},
            )
        if rec["state"] == "exited" and rec["exited_ts"] and (time.time() - float(rec["exited_ts"]) > PROCESS_RETENTION_SECS):
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": f"Process {process_id} expired", "retryable": False, "details": []},
            )
        return {
            "process_id": rec["process_id"],
            "sandbox_id": rec["sandbox_id"],
            "command": rec["command"],
            "state": rec["state"],
            "exit_code": rec["exit_code"],
            "exit_status": rec["exit_status"],
            "started_at": rec["started_at"],
            "exited_at": rec["exited_at"],
        }

    @app.post("/v1/sandboxes/{sandbox_id}/processes/{process_id}:signal")
    async def signal_process(
        sandbox_id: str,
        process_id: str,
        body: SignalProcessRequest,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _require_mgmt_auth(authorization)
        _require_running_sandbox(sandbox_id)
        sess = svc.sessions.get(process_id)
        if not sess or sess.sandbox_id != sandbox_id or not sess.handle or sess.finished:
            raise HTTPException(
                status_code=404,
                detail={"code": "not_found", "message": f"Running process {process_id} not found", "retryable": False, "details": []},
            )
        await svc.backend.signal_process(sess.handle, body.signal)
        return {"process_id": process_id, "signal": body.signal, "sent": True}

    @app.post("/v1/sandboxes/{sandbox_id}/processes/{process_id}:kill")
    async def kill_process(
        sandbox_id: str,
        process_id: str,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        return await signal_process(sandbox_id, process_id, SignalProcessRequest(signal="SIGKILL"), authorization)

    # ── Native File Operations ───────────────────────────────────────────────

    @app.post("/v1/sandboxes/{sandbox_id}/files:write")
    async def files_write(
        sandbox_id: str,
        body: FileWriteRequest,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> JSONResponse:
        _require_mgmt_auth(authorization)
        idem = _require_idem_key(idempotency_key)
        sbx = _require_running_sandbox(sandbox_id)
        fp = request_fingerprint("POST", f"/v1/sandboxes/{sandbox_id}/files:write", body.model_dump())
        status, cached_code, cached_body = svc.store.get_idempotency(idem, fp)
        if status == "conflict":
            return _api_error(409, "idempotency_conflict", "Idempotency-Key reused with different file payload")
        if status == "hit" and cached_code and cached_body:
            return JSONResponse(status_code=cached_code, content=cached_body)
        try:
            raw = base64.b64decode(body.content_base64, validate=True)
        except Exception:
            return _api_error(400, "invalid_request", "content_base64 must be valid base64")
        try:
            written = await svc.backend.write_file(sbx, body.path, raw, body.mode)
        except PermissionError as exc:
            return _api_error(403, "forbidden", str(exc))
        svc.store.touch_sandbox(sandbox_id)
        resp = {"path": body.path, "bytes_written": written}
        svc.store.save_idempotency(idem, fp, 200, resp)
        return JSONResponse(status_code=200, content=resp)

    @app.post("/v1/sandboxes/{sandbox_id}/files:read")
    async def files_read(
        sandbox_id: str,
        body: FilePathRequest,
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        _require_mgmt_auth(authorization)
        sbx = _require_running_sandbox(sandbox_id)
        try:
            raw = await svc.backend.read_file(sbx, body.path)
        except PermissionError as exc:
            return _api_error(403, "forbidden", str(exc))
        except FileNotFoundError:
            return _api_error(404, "not_found", f"File {body.path} not found")
        svc.store.touch_sandbox(sandbox_id)
        return JSONResponse(
            status_code=200,
            content={"path": body.path, "bytes": len(raw), "content_base64": base64.b64encode(raw).decode("ascii")},
        )

    @app.post("/v1/sandboxes/{sandbox_id}/files:list")
    async def files_list(
        sandbox_id: str,
        body: FilePathRequest,
        authorization: str | None = Header(default=None),
    ) -> JSONResponse:
        _require_mgmt_auth(authorization)
        sbx = _require_running_sandbox(sandbox_id)
        try:
            entries = await svc.backend.list_dir(sbx, body.path)
        except PermissionError as exc:
            return _api_error(403, "forbidden", str(exc))
        except FileNotFoundError:
            return _api_error(404, "not_found", f"Directory {body.path} not found")
        svc.store.touch_sandbox(sandbox_id)
        return JSONResponse(status_code=200, content={"path": body.path, "entries": entries})

    @app.post("/v1/sandboxes/{sandbox_id}/files:mkdir")
    async def files_mkdir(
        sandbox_id: str,
        body: FilePathRequest,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> JSONResponse:
        _require_mgmt_auth(authorization)
        _require_idem_key(idempotency_key)
        sbx = _require_running_sandbox(sandbox_id)
        try:
            await svc.backend.mkdir(sbx, body.path)
        except PermissionError as exc:
            return _api_error(403, "forbidden", str(exc))
        svc.store.touch_sandbox(sandbox_id)
        return JSONResponse(status_code=200, content={"path": body.path, "created": True})

    @app.post("/v1/sandboxes/{sandbox_id}/files:remove")
    async def files_remove(
        sandbox_id: str,
        body: FilePathRequest,
        authorization: str | None = Header(default=None),
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> JSONResponse:
        _require_mgmt_auth(authorization)
        _require_idem_key(idempotency_key)
        sbx = _require_running_sandbox(sandbox_id)
        try:
            await svc.backend.remove_path(sbx, body.path, recursive=body.recursive)
        except PermissionError as exc:
            return _api_error(403, "forbidden", str(exc))
        except FileNotFoundError:
            return _api_error(404, "not_found", f"Path {body.path} not found")
        svc.store.touch_sandbox(sandbox_id)
        return JSONResponse(status_code=200, content={"path": body.path, "removed": True})

    return app
