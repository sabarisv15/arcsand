"""Idle reconciler: full pagination, per-sandbox error isolation and a loop that never dies."""

from __future__ import annotations

import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from support import make_config

from arcsand.api import app as app_mod
from arcsand.api.app import ArcSandService


class _StubBackend:
    """Stands in for the runtime backend; records suspends and can fail on demand."""

    name = "stub"

    def __init__(self) -> None:
        self.suspended: list[str] = []
        self.fail_for: set[str] = set()
        self.gate: asyncio.Event | None = None

    async def suspend_sandbox(self, sandbox: dict) -> str:
        if self.gate is not None:
            await self.gate.wait()
        if sandbox["sandbox_id"] in self.fail_for:
            raise RuntimeError("snapshot failed")
        self.suspended.append(sandbox["sandbox_id"])
        return f"snap-{sandbox['sandbox_id']}"


class IdleReconcilerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="arcsand-idle-")
        self.addCleanup(self.tmp.cleanup)
        # The backend is replaced by a stub, so no sandbox runtime is needed for these tests.
        with mock.patch.object(app_mod, "BwrapBackend", lambda _cfg: _StubBackend()):
            self.svc = ArcSandService(make_config(Path(self.tmp.name)))
        self.backend: _StubBackend = self.svc.backend  # type: ignore[assignment]
        self.addAsyncCleanup(self.svc.shutdown)
        # 450 store writes on the loop thread are expected here; silence asyncio's debug-mode
        # slow-callback warning that IsolatedAsyncioTestCase enables.
        asyncio.get_running_loop().slow_callback_duration = 30.0

    def _add(self, index: int, *, state: str = "running", idle_for: float = 3600.0, timeout: int = 60) -> str:
        sandbox_id = f"sbx_{index:024d}"
        self.svc.store.create_sandbox(
            {
                "sandbox_id": sandbox_id,
                "template": "arcsand-general:latest",
                "template_digest": "sha256:" + "0" * 64,
                "runtime": "bwrap",
                "state": state,
                "idle_timeout_secs": timeout,
                "backend_ref": sandbox_id,
            }
        )
        self.svc.store.update_sandbox(sandbox_id, last_activity_ts=time.time() - idle_for)
        return sandbox_id

    async def _drain(self) -> None:
        while self.svc._bg_tasks:
            await asyncio.gather(*list(self.svc._bg_tasks), return_exceptions=True)

    def _state(self, sandbox_id: str) -> str:
        return self.svc.store.get_sandbox(sandbox_id)["state"]

    async def test_every_page_of_idle_sandboxes_is_suspended(self) -> None:
        # 450 sandboxes span three store pages (page size 200); the old code only saw the first.
        ids = [self._add(i) for i in range(450)]
        queued = self.svc.reconcile_idle_once()
        self.assertEqual(len(queued), 450)
        self.assertEqual(sorted(queued), ids)
        await self._drain()
        self.assertEqual(sorted(self.backend.suspended), ids)
        self.assertEqual({self._state(i) for i in ids}, {"suspended"})
        self.assertEqual(self.svc.reconcile_idle_once(), [], "nothing is left to suspend")

    async def test_only_idle_running_sandboxes_are_selected(self) -> None:
        idle = self._add(1)
        active = self._add(2, idle_for=5.0, timeout=60)
        paused = self._add(3, state="paused")
        failed = self._add(4, state="failed")
        self.assertEqual(self.svc.reconcile_idle_once(), [idle])
        await self._drain()
        self.assertEqual(self._state(idle), "suspended")
        self.assertEqual(self._state(active), "running")
        self.assertEqual(self._state(paused), "paused")
        self.assertEqual(self._state(failed), "failed")

    async def test_one_failing_sandbox_does_not_stop_the_sweep(self) -> None:
        ids = [self._add(i) for i in range(5)]
        real_create = self.svc.store.create_operation

        def flaky_create(op_id: str, sandbox_id: str, *args: object, **kwargs: object) -> object:
            if sandbox_id == ids[1]:
                raise RuntimeError("database is locked")
            return real_create(op_id, sandbox_id, *args, **kwargs)

        self.backend.fail_for.add(ids[3])
        with mock.patch.object(self.svc.store, "create_operation", flaky_create), \
                self.assertLogs("arcsand", level="WARNING") as logs:
            queued = self.svc.reconcile_idle_once()
            await self._drain()
        self.assertEqual(queued, [ids[0], ids[2], ids[3], ids[4]])
        self.assertEqual(sorted(self.backend.suspended), [ids[0], ids[2], ids[4]])
        self.assertEqual(self._state(ids[1]), "running")
        self.assertEqual(self._state(ids[3]), "running")
        text = "\n".join(logs.output)
        self.assertIn(f"auto-suspend scheduling failed for {ids[1]}", text)
        self.assertIn(f"suspend of {ids[3]} failed: snapshot failed", text)

        # Both are retried, and recover, on the next sweep.
        self.backend.fail_for.clear()
        self.assertEqual(self.svc.reconcile_idle_once(), [ids[1], ids[3]])
        await self._drain()
        self.assertEqual({self._state(i) for i in ids}, {"suspended"})

    async def test_in_flight_suspends_are_not_queued_twice(self) -> None:
        sandbox_id = self._add(1)
        self.backend.gate = asyncio.Event()
        self.assertEqual(self.svc.reconcile_idle_once(), [sandbox_id])
        await asyncio.sleep(0)
        self.assertEqual(self.svc.reconcile_idle_once(), [], "suspend already in flight")
        self.backend.gate.set()
        await self._drain()
        self.assertEqual(self.backend.suspended, [sandbox_id])

    async def test_background_loop_survives_sweep_failures(self) -> None:
        sandbox_id = self._add(1)
        real_list = self.svc.store.list_sandboxes
        calls = {"n": 0}

        def flaky_list(*args: object, **kwargs: object) -> object:
            calls["n"] += 1
            if calls["n"] <= 3:
                raise RuntimeError("disk I/O error")
            return real_list(*args, **kwargs)

        with mock.patch.object(app_mod, "IDLE_RECONCILE_INTERVAL_SECS", 0.01), \
                mock.patch.object(self.svc.store, "list_sandboxes", flaky_list), \
                self.assertLogs("arcsand", level="ERROR") as logs:
            await self.svc.start_background_loops()
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and self._state(sandbox_id) != "suspended":
                await asyncio.sleep(0.01)
            self.assertFalse(self.svc._idle_task.done(), "the reconciler task died")
        self.assertEqual(self._state(sandbox_id), "suspended")
        self.assertGreaterEqual(calls["n"], 4)
        self.assertEqual(sum("idle reconciler sweep failed" in line for line in logs.output), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
