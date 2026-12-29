#!/usr/bin/env python3
"""Fake ``docker`` CLI used by the ArcSand test suites.

It records every invocation and emulates the small part of Docker the backend and the
installers rely on, without a daemon:

* ``docker exec`` runs the command as a local child process (the fake stays alive as the
  "client", exactly like the real CLI), mapping /workspace into the state directory;
* images, containers and the daemon state are files under ``$FAKE_DOCKER_STATE``.

State files:
  calls.jsonl      one JSON argv per invocation
  images           one image reference per line
  daemon_down      if present, every daemon command fails like an unreachable daemon
  socket_gid       gid printed for the installers' socket probe (default 0)
  compose_up.sh    optional shell script executed (detached) by ``docker compose up``
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

STATE = Path(os.environ.get("FAKE_DOCKER_STATE", "/tmp/fake-docker-state"))
STATE.mkdir(parents=True, exist_ok=True)


def _images() -> set[str]:
    path = STATE / "images"
    return set(path.read_text(encoding="utf-8").split()) if path.is_file() else set()


def _add_image(name: str) -> None:
    if ":" not in name:
        name += ":latest"
    with (STATE / "images").open("a", encoding="utf-8") as fh:
        fh.write(name + "\n")


def _map_guest(arg: str) -> str:
    if arg == "/workspace" or arg.startswith("/workspace/"):
        root = STATE / "ws"
        root.mkdir(parents=True, exist_ok=True)
        return str(root) + arg[len("/workspace"):]
    return arg


def _exec(args: list[str]) -> int:
    cwd: str | None = None
    env = dict(os.environ)
    interactive = False
    i = 0
    while i < len(args):
        a = args[i]
        if a == "-i":
            interactive = True
            i += 1
        elif a == "-w":
            cwd = _map_guest(args[i + 1])
            i += 2
        elif a == "-e":
            key, _, value = args[i + 1].partition("=")
            env[key] = value
            i += 2
        else:
            break
    container = args[i]
    command = [_map_guest(a) for a in args[i + 1:]]
    if not (STATE / "containers" / container).is_file():
        print(f"Error response from daemon: No such container: {container}", file=sys.stderr)
        return 1
    if cwd:
        Path(cwd).mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(command, cwd=cwd, env=env, stdin=None if interactive else subprocess.DEVNULL, check=False)
    return proc.returncode if proc.returncode >= 0 else 128 - proc.returncode


def main(argv: list[str]) -> int:
    with (STATE / "calls.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(argv) + "\n")
    if not argv:
        return 0
    cmd = argv[0]

    if (STATE / "daemon_down").exists() and cmd not in {"--version"}:
        print("Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?", file=sys.stderr)
        return 1

    if cmd == "version":
        print("27.9.9-fake")
        return 0
    if cmd == "info":
        return 0
    if cmd == "image" and len(argv) > 1 and argv[1] == "inspect":
        name = argv[-1]
        if name in _images():
            print("sha256:" + "f" * 64)
            return 0
        print(f"Error response from daemon: No such image: {name}", file=sys.stderr)
        return 1
    if cmd == "build":
        if "-t" in argv:
            _add_image(argv[argv.index("-t") + 1])
        return 0
    if cmd == "load":
        archive = Path(argv[argv.index("-i") + 1]).name
        _add_image(archive.split(".tar")[0])
        return 0
    if cmd == "compose":
        if "build" in argv:
            _add_image("arcsand-api:latest")
            return 0
        if "up" in argv:
            hook = STATE / "compose_up.sh"
            if hook.is_file():
                subprocess.Popen(
                    ["/bin/sh", str(hook)],
                    stdin=subprocess.DEVNULL,
                    stdout=(STATE / "compose_up.log").open("ab"),
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            return 0
        return 0
    if cmd == "run":
        if "--entrypoint" in argv:
            gid_file = STATE / "socket_gid"
            print(gid_file.read_text(encoding="utf-8").strip() if gid_file.is_file() else "0")
            return 0
        image = None
        name = None
        i = 1
        while i < len(argv):
            a = argv[i]
            if a == "--name":
                name = argv[i + 1]
                i += 2
            elif a in {"--hostname", "--workdir", "-e", "-v"}:
                i += 2
            elif a.startswith("-"):
                i += 1
            else:
                image = a
                break
        if image not in _images():
            print(f"Unable to find image '{image}' locally", file=sys.stderr)
            return 125
        (STATE / "containers").mkdir(exist_ok=True)
        (STATE / "containers" / str(name)).write_text(str(image), encoding="utf-8")
        print("c0ffee" * 10)
        return 0
    if cmd == "exec":
        return _exec(argv[1:])
    if cmd == "rm":
        target = STATE / "containers" / argv[-1]
        if target.is_file():
            target.unlink()
        return 0
    if cmd == "commit":
        _add_image(argv[-1])
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
