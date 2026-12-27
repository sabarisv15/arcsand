# Installing and Deploying ArcSand

ArcSand supports one-click installation on macOS and Windows (online or fully offline from a USB drive), as well as native zero-Docker Bubblewrap execution on Linux and Windows WSL2.

## Deployment Matrix

| Target Machine | Prerequisite | Install Method |
| --- | --- | --- |
| macOS (Mac Studio / MacBook) | Docker Desktop or OrbStack | Double-click `installers/install-mac.command` |
| Windows 10 / 11 Officer PC | Docker Desktop (WSL2 enabled) | Double-click `installers/install-windows.bat` |
| Air-Gapped / Offline Station PC | Docker Desktop (pre-installed once) | Copy USB bundle and double-click `install-mac.command` or `install-windows.bat` |
| Linux / WSL2 Server | Python 3.12+ and `bubblewrap` | `bash scripts/run-server.sh` (Docker not required) |

## Option 1: One-Click Install on macOS or Windows (Online)

1. Install Docker Desktop (or OrbStack on macOS).
2. Download or clone the `arcsand` folder onto the machine.
3. Run the one-click installer:
   - **macOS:** Double-click `installers/install-mac.command`
   - **Windows:** Double-click `installers/install-windows.bat`
4. The installer automatically starts Docker if needed, generates secure tokens in `.env`, builds and starts `arcsand-api`, and verifies `http://127.0.0.1:8085/v1/health` and `/v1/ready`.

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
3. The installer detects `images/*.tar`, runs `docker load`, starts `docker-compose.offline.yml` with `pull_policy: never`, and verifies local readiness without any internet connection.

## Option 3: Native Linux / WSL2 (Zero-Docker Bubblewrap)

```bash
bash scripts/check-host.sh
cp .env.example .env
export ARCSAND_API_TOKEN="$(openssl rand -base64 32)"
export ARCSAND_TOKEN_SECRET="$(openssl rand -hex 32)"
bash scripts/run-server.sh
```
