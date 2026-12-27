#!/usr/bin/env python3
"""End-to-end ArcSand walkthrough: create -> exec SSE -> file I/O -> suspend/wake -> delete."""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdk" / "python"))
from arcsand_client import ArcSandClient  # noqa: E402


def main() -> int:
    api_url = os.environ.get("ARCSAND_API_URL", "http://127.0.0.1:8085")
    token = os.environ.get("ARCSAND_API_TOKEN", "")
    if not token:
        print("Export ARCSAND_API_TOKEN before running this walkthrough.", file=sys.stderr)
        return 1

    client = ArcSandClient(api_url, token)
    sbx = client.create_sandbox(
        template=os.environ.get("ARCSAND_TEMPLATE", "arcsand-general:latest"),
        name="walkthrough",
        env={"GREETING": "Hello from ArcSand"},
    )
    sbx_id = sbx["sandbox_id"]
    print(f"Created sandbox: {sbx_id} (runtime={sbx['runtime']}, state={sbx['state']})")
    try:
        res = client.run_command(sbx_id, ["sh", "-c", 'printf "%s\\n" "$GREETING"; pwd'])
        print("Command output:", res.stdout_text.strip())
        assert res.exit_code == 0

        client.write_file(sbx_id, "/workspace/note.txt", b"ArcSand persistent note\n")
        client.suspend(sbx_id)
        print("Suspended sandbox (durable snapshot stored).")
        client.wake(sbx_id)
        restored = client.read_file(sbx_id, "/workspace/note.txt").decode("utf-8").strip()
        print(f"Restored after wake: {restored!r}")
    finally:
        client.delete_sandbox(sbx_id)
        print(f"Deleted sandbox: {sbx_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
