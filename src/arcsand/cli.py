"""ArcSand operator CLI (`arcsand serve`, `arcsand check`)."""

from __future__ import annotations

import argparse
import json
import platform
import shutil
import sys

import uvicorn

from .api.app import create_app
from .config import ArcSandConfig
from .version import __version__


def cmd_check() -> int:
    cfg = ArcSandConfig()
    bwrap_bin = shutil.which("bwrap")
    docker_bin = shutil.which("docker")
    try:
        resolved = cfg.resolved_backend()
    except Exception as exc:
        resolved = f"unavailable ({exc})"
    report = {
        "arcsand_version": __version__,
        "platform": f"{platform.system()} {platform.machine()}",
        "python": sys.version.split()[0],
        "bwrap": bwrap_bin or "missing",
        "docker": docker_bin or "missing",
        "resolved_backend": resolved,
        "data_dir": str(cfg.data_dir),
        "templates_dir": str(cfg.templates_dir),
        "paddleocr_service_url": cfg.paddleocr_service_url,
        "vlm_fallback_url": cfg.vlm_fallback_url,
    }
    print(json.dumps(report, indent=2))
    return 0 if resolved in {"bwrap", "docker"} else 1


def cmd_serve(host: str | None, port: int | None, backend: str | None) -> int:
    cfg = ArcSandConfig()
    if host or port or backend:
        cfg = ArcSandConfig(
            host=host or cfg.host,
            port=port or cfg.port,
            backend=backend or cfg.backend,
        )
    app = create_app(cfg)
    print(
        f"[arcsand] v{__version__} listening on http://{cfg.host}:{cfg.port} "
        f"(backend={cfg.resolved_backend()}, data_dir={cfg.data_dir})",
        flush=True,
    )
    uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="info")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="arcsand", description="ArcSand sandbox platform CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("check", help="Inspect host prerequisites and detected sandbox backend")

    serve_p = sub.add_parser("serve", help="Start the ArcSand v1 HTTP + SSE API server")
    serve_p.add_argument("--host", default=None)
    serve_p.add_argument("--port", type=int, default=None)
    serve_p.add_argument("--backend", choices=("auto", "bwrap", "docker"), default=None)

    args = parser.parse_args(argv)
    if args.cmd == "check":
        return cmd_check()
    if args.cmd == "serve":
        return cmd_serve(args.host, args.port, args.backend)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
