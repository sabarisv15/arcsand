"""Discovery of the sandbox templates installed alongside ArcSand."""

from __future__ import annotations

import hashlib
import logging
import re
import tomllib
from pathlib import Path
from typing import Any

_log = logging.getLogger("arcsand.templates")

_TEMPLATE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")


def discover_templates(templates_dir: Path) -> list[dict[str, Any]]:
    """Templates shipped on this host: the only images/references sandboxes may be created from."""
    templates: list[dict[str, Any]] = []
    tdir = templates_dir
    if not tdir.exists():
        return templates
    for child in sorted(tdir.iterdir()):
        manifest = child / "template.toml"
        dockerfile = child / "Dockerfile"
        if not manifest.is_file():
            continue
        try:
            parsed = tomllib.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            _log.warning("ignoring unreadable template manifest %s: %s", manifest, exc)
            continue
        meta = parsed.get("metadata", {})
        name = str(meta.get("name", child.name))
        if not _TEMPLATE_NAME_RE.fullmatch(name):
            _log.warning("ignoring template %s with invalid name %r", manifest, name)
            continue
        h = hashlib.sha256()
        h.update(manifest.read_bytes())
        if dockerfile.is_file():
            h.update(dockerfile.read_bytes())
        req = child / "requirements.txt"
        if req.is_file():
            h.update(req.read_bytes())
        templates.append(
            {
                "name": name,
                "reference": f"{name}:latest",
                "description": meta.get("description", ""),
                "digest": f"sha256:{h.hexdigest()}",
                "base_os": meta.get("base_os", "ubuntu:26.04"),
                "defaults": parsed.get("resources", {}),
            }
        )
    return templates
