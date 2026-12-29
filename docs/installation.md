# Installing and Deploying ArcSand

ArcSand supports one-click installation on macOS and Windows (online or fully offline from a USB drive), as well as native zero-Docker Bubblewrap execution on Linux and Windows WSL2.

## Deployment Matrix

| Target Machine | Prerequisite | Install Method |
| --- | --- | --- |
| macOS (Mac Studio / MacBook) | Docker Desktop or OrbStack | Double-click `installers/install-mac.command` |
| Windows 10 / 11 Officer PC | Docker Desktop (WSL2 enabled) | Double-click `installers/install-windows.bat` |
| Air-Gapped / Offline Station PC | Docker Desktop (pre-installed once) | Copy USB bundle and double-click `install-mac.command` or `install-windows.bat` |
| Linux / WSL2 Server | Python 3.14 and `bubblewrap` | `bash scripts/run-server.sh` (Docker not required) |

## Option 1: One-Click Install on macOS or Windows (Online)

1. Install Docker Desktop (or OrbStack on macOS).
2. Download or clone the `arcsand` folder onto the machine.
3. Run the one-click installer:
   - **macOS:** Double-click `installers/install-mac.command`
   - **Windows:** Double-click `installers/install-windows.bat`
4. The installer automatically starts Docker if needed and then:
   - creates `.env` with generated secrets and `ARCSAND_BACKEND=docker`;
   - builds the `arcsand-api` image and the sandbox template image (`arcsand-general:latest` by default; select others with `ARCSAND_INSTALL_TEMPLATES="general cyber"` or an `install-templates.txt` file next to the Compose file);
   - detects the group that owns the Docker socket and writes it to `DOCKER_SOCKET_GID` (the API container runs as a non-root user);
   - starts the Compose stack and waits for `http://127.0.0.1:8085/healthz`;
   - requires `http://127.0.0.1:8085/readyz` to answer `200`. If the API is up but cannot start sandboxes (Docker daemon unreachable from the container, template image missing), the installer prints the `503` diagnostics and exits with an error instead of reporting success.

To stop the service, double-click `installers/stop-mac.command` (macOS) or `installers/stop-windows.bat` (Windows).

## Option 2: Fully Offline USB Pendrive Deployment

Prepare the USB bundle once on a builder machine with internet access:

```bash
# For Apple Silicon Mac Studio (arm64):
ARCSAND_TARGET_PLATFORM=linux/arm64 bash scripts/export-offline-bundle.sh cyber

# For Windows / Intel x86_64 PCs (amd64):
ARCSAND_TARGET_PLATFORM=linux/amd64 bash scripts/export-offline-bundle.sh cyber
```

Copy the generated `dist/arcsand-offline-bundle/` folder onto a USB drive. On the offline target PC (with Docker Desktop installed):

1. Plug in the USB drive (or copy the folder locally).
2. Double-click `install-mac.command` (macOS) or `install-windows.bat` (Windows).
3. The installer detects `images/*.tar`, runs `docker load`, checks that every template listed in `install-templates.txt` is now available (it never builds or pulls in offline mode), starts `docker-compose.offline.yml` with `pull_policy: never`, and verifies `/readyz` without any internet connection.

## Option 3: Native Linux / WSL2 (Zero-Docker Bubblewrap)

```bash
python3 -m pip install --require-hashes -r requirements.lock
python3 -m pip install --no-deps -e .
bash scripts/check-host.sh
cp .env.example .env
# For the native Bubblewrap backend set ARCSAND_BACKEND=bwrap (or auto) in .env.
export ARCSAND_API_TOKEN="$(openssl rand -base64 32)"
export ARCSAND_TOKEN_SECRET="$(openssl rand -hex 32)"
bash scripts/run-server.sh --backend bwrap
```

`scripts/check-host.sh` (`arcsand check`) exits non-zero when the selected backend is not ready. With Bubblewrap, ArcSand fails closed: if the host cannot create PID, IPC, UTS or network namespaces, sandboxes are refused and `/readyz` answers `503`. Set `ARCSAND_ALLOW_DEGRADED_BWRAP=1` only if you accept the weaker isolation.

## Configuration Reference

| Variable | Default | Meaning |
| --- | --- | --- |
| `ARCSAND_BACKEND` | `auto` (`docker` in `.env.example` and the Compose stack) | `docker`, `bwrap`, or `auto` |
| `ARCSAND_ALLOWED_MOUNT_ROOTS` | empty (all caller-supplied host mounts denied) | Host directories API callers may mount, separated by `:` |
| `ARCSAND_ALLOW_RW_MOUNTS` | `0` | Allow read-write host mounts |
| `ARCSAND_DEFAULT_SKILLS_DIR` | empty | Operator directory mounted read-only into every sandbox |
| `ARCSAND_ALLOW_NETWORK` | `0` | Allow outbound network from sandboxes |
| `ARCSAND_ALLOW_DEGRADED_BWRAP` | `0` | Run Bubblewrap sandboxes even if a namespace is unavailable |
| `ARCSAND_BWRAP_RO_BINDS` | empty | Extra host directories visible read-only in Bubblewrap sandboxes |
| `ARCSAND_OCR_SERVICE_URL`, `ARCSAND_VLM_FALLBACK_URL`, `ARCSAND_VLM_FALLBACK_MODEL` | local defaults | Model endpoints exported into sandboxes |
| `ARCSAND_VLM_FALLBACK_KEY`, `ARCSAND_FORWARD_VLM_KEY` | empty, `0` | The key is only exported into sandboxes when forwarding is `1` |
| `ARCSAND_LEGACY_ENV_ALIASES` | `1` | Also export the former `CYBERARC_PADDLEOCRVL_SERVICE_URL` / `CYBERARC_VLM_FALLBACK_*` names inside sandboxes |
| `DOCKER_SOCKET_GID` | `0` | Compose only: group id that owns `/var/run/docker.sock` |

The former `CYBERARC_PADDLEOCRVL_SERVICE_URL` and `CYBERARC_VLM_FALLBACK_*` server settings are still read when the `ARCSAND_*` name is unset. `CYBERARC_PG_*` variables in the `arcsand-cyber` template are Cyber-Arc product database settings and keep their names.

## Upgrading From a Pre-1.0 Checkout

- **Host mounts** are denied unless `ARCSAND_ALLOWED_MOUNT_ROOTS` is set.
- **Templates** must be one of the discovered templates; arbitrary image references are rejected.
- **Working directory** for commands is `/workspace` on both backends (the template images keep `/home/user/workspace` as a symlink).
- **The API image runs as uid 10001.** A data volume created by an older root image needs a one-time `docker compose run --rm --user 0 arcsand-api chown -R 10001:10001 /var/lib/arcsand`.
- **Python 3.14** is the only supported interpreter for the control plane.
- **Host mounts with Docker Compose:** mount sources are validated by the API process, so with the Compose stack a host directory must also be visible at the same path inside the `arcsand-api` container. On Docker Desktop (Windows/macOS) use the file API or `ARCSAND_DEFAULT_SKILLS_DIR` instead.
