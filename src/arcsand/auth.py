"""Management bearer token auth and scoped short-lived command attachment tokens."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any


def verify_management_token(provided: str | None, expected: str) -> bool:
    if not provided or not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def extract_bearer_token(authorization_header: str | None) -> str | None:
    if not authorization_header:
        return None
    parts = authorization_header.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    return token or None


def mint_attach_token(
    secret: str,
    *,
    session_id: str,
    sandbox_id: str,
    ttl_secs: int = 900,
) -> str:
    """Create an HMAC-SHA256 scoped token valid only for one command session."""
    payload = {
        "sid": session_id,
        "sbx": sandbox_id,
        "exp": int(time.time()) + max(30, ttl_secs),
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    body = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    sig_b64 = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"att_{body}.{sig_b64}"


def verify_attach_token(
    secret: str,
    token: str | None,
    *,
    expected_session_id: str,
) -> dict[str, Any] | None:
    if not token or not token.startswith("att_"):
        return None
    rest = token[4:]
    if "." not in rest:
        return None
    body, sig_b64 = rest.split(".", 1)
    expected_sig = hmac.new(secret.encode("utf-8"), body.encode("ascii"), hashlib.sha256).digest()
    expected_b64 = base64.urlsafe_b64encode(expected_sig).decode("ascii").rstrip("=")
    if not hmac.compare_digest(sig_b64, expected_b64):
        return None
    pad = "=" * ((4 - len(body) % 4) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode((body + pad).encode("ascii")).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("sid") != expected_session_id:
        return None
    if int(payload.get("exp", 0)) < int(time.time()):
        return None
    return payload
