# ArcSand One-Click Installer for Windows 10 / 11 (Docker Desktop + WSL2)
# Works both from the repository (installers\) and from an exported offline USB bundle.

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
if ((Test-Path (Join-Path $ScriptDir "docker-compose.offline.yml")) -or (Test-Path (Join-Path $ScriptDir "docker-compose.yml"))) {
    $RootDir = $ScriptDir
} else {
    $RootDir = Split-Path -Parent $ScriptDir
}
Set-Location $RootDir

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  ArcSand Production Sandbox - Windows One-Click Installer" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "Directory: $RootDir"
Write-Host ""

# 1. Verify Docker CLI
$DockerCmd = Get-Command docker -ErrorAction SilentlyContinue
if (-not $DockerCmd) {
    Write-Host "[ERROR] Docker Desktop is not installed on this Windows PC." -ForegroundColor Red
    Write-Host ""
    Write-Host "Please install Docker Desktop for Windows (with WSL2 enabled):"
    Write-Host "  https://www.docker.com/products/docker-desktop/"
    Write-Host ""
    Write-Host "After installing, double-click install-windows.bat again."
    exit 1
}

# 2. Ensure Docker engine is running (start automatically if installed)
function Test-DockerReady {
    try {
        $null = & docker info 2>$null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    }
}

if (-not (Test-DockerReady)) {
    Write-Host "[INFO] Docker engine is not running yet. Attempting to start Docker Desktop..." -ForegroundColor Yellow
    $DockerDesktopExe = "C:\Program Files\Docker\Docker\Docker Desktop.exe"
    if (Test-Path $DockerDesktopExe) {
        Start-Process -FilePath $DockerDesktopExe
    }

    $Ready = $false
    for ($i = 1; $i -le 60; $i++) {
        if (Test-DockerReady) {
            $Ready = $true
            break
        }
        Start-Sleep -Seconds 1
    }

    if (-not $Ready) {
        Write-Host "[ERROR] Docker engine did not become ready within 60 seconds." -ForegroundColor Red
        Write-Host "Please open Docker Desktop, wait until it shows 'Engine running', and run install-windows.bat again."
        exit 1
    }
}
Write-Host "[OK] Docker engine is running." -ForegroundColor Green

# 3. Generate strong random tokens without external OpenSSL dependency
function New-RandomBase64Token {
    $Bytes = New-Object byte[] 32
    $Rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $Rng.GetBytes($Bytes) } finally { $Rng.Dispose() }
    return ([Convert]::ToBase64String($Bytes) -replace '\+', '-' -replace '/', '_' -replace '=', '')
}

function New-RandomHexSecret {
    $Bytes = New-Object byte[] 32
    $Rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $Rng.GetBytes($Bytes) } finally { $Rng.Dispose() }
    return (-join ($Bytes | ForEach-Object { $_.ToString("x2") }))
}

$EnvFile = Join-Path $RootDir ".env"
$EnvExample = Join-Path $RootDir ".env.example"
if (-not (Test-Path $EnvFile)) {
    if (Test-Path $EnvExample) {
        Copy-Item $EnvExample $EnvFile
    } else {
        @(
            "ARCSAND_HOST=127.0.0.1"
            "ARCSAND_PORT=8085"
            "ARCSAND_BACKEND=docker"
            "ARCSAND_ALLOW_NETWORK=0"
            "ARCSAND_API_TOKEN=change-me-in-production"
            "ARCSAND_TOKEN_SECRET=change-me-to-64-hex-chars"
            "CYBERARC_PADDLEOCRVL_SERVICE_URL=http://host.docker.internal:8119"
            "CYBERARC_VLM_FALLBACK_URL=http://host.docker.internal:8080/v1"
            "CYBERARC_VLM_FALLBACK_KEY=arcnave-local"
            "CYBERARC_VLM_FALLBACK_MODEL=muse-glimmer-1.5"
        ) | Set-Content -Path $EnvFile -Encoding ASCII
    }
}

$EnvContent = Get-Content -Path $EnvFile -Raw
if ($EnvContent -match "change-me-in-production") {
    $EnvContent = $EnvContent.Replace("change-me-in-production", (New-RandomBase64Token))
}
if ($EnvContent -match "change-me-to-64-hex-chars") {
    $EnvContent = $EnvContent.Replace("change-me-to-64-hex-chars", (New-RandomHexSecret))
}
Set-Content -Path $EnvFile -Value $EnvContent -Encoding ASCII -NoNewline
Write-Host "[OK] Configuration ready in $EnvFile" -ForegroundColor Green

# 4. Detect Offline USB Bundle vs Online Build Mode
$ImagesDir = Join-Path $RootDir "images"
$OfflineArchives = @()
if (Test-Path $ImagesDir) {
    $OfflineArchives = Get-ChildItem -Path $ImagesDir -File | Where-Object { $_.Name -like "*.tar" -or $_.Name -like "*.tar.gz" } | Sort-Object Name
}

if ($OfflineArchives.Count -gt 0) {
    Write-Host ""
    Write-Host "[INFO] Offline USB image bundle detected ($($OfflineArchives.Count) archive(s)). Loading into Docker..." -ForegroundColor Cyan
    foreach ($Archive in $OfflineArchives) {
        Write-Host "       Loading $($Archive.Name)..."
        & docker load -i $Archive.FullName
        if ($LASTEXITCODE -ne 0) { throw "Failed to load image archive $($Archive.Name)" }
    }
    Write-Host "[INFO] Starting ArcSand API in offline mode (zero internet required)..." -ForegroundColor Cyan
    & docker compose -f docker-compose.offline.yml up -d
    if ($LASTEXITCODE -ne 0) { throw "docker compose offline startup failed" }
} else {
    Write-Host ""
    Write-Host "[INFO] Starting ArcSand API via Docker Compose (building if needed)..." -ForegroundColor Cyan
    & docker compose up -d --build
    if ($LASTEXITCODE -ne 0) { throw "docker compose startup failed" }
}

# 5. Verify live health and readiness endpoints
$Port = "8085"
$PortMatch = [regex]::Match($EnvContent, "(?m)^ARCSAND_PORT=(\d+)")
if ($PortMatch.Success) { $Port = $PortMatch.Groups[1].Value }

$HealthUrl = "http://127.0.0.1:$Port/v1/health"
$ReadyUrl = "http://127.0.0.1:$Port/v1/ready"
Write-Host "[INFO] Waiting for ArcSand API at $HealthUrl..."

$Healthy = $false
$HealthResp = $null
for ($i = 1; $i -le 30; $i++) {
    try {
        $HealthResp = Invoke-RestMethod -Uri $HealthUrl -TimeoutSec 2
        $Healthy = $true
        break
    } catch {
        Start-Sleep -Seconds 1
    }
}

if (-not $Healthy) {
    Write-Host "[ERROR] ArcSand API did not pass health check within 30 seconds." -ForegroundColor Red
    & docker logs --tail 30 arcsand-api
    exit 1
}

$ReadyResp = Invoke-RestMethod -Uri $ReadyUrl -TimeoutSec 3
Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  ArcSand is RUNNING and READY" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  API Endpoint:  http://127.0.0.1:$Port"
Write-Host "  Health Status: $($HealthResp | ConvertTo-Json -Compress)"
Write-Host "  Ready Status:  $($ReadyResp | ConvertTo-Json -Compress)"
Write-Host "  Token File:    $EnvFile"
Write-Host "  Stop Sandbox:  Double-click stop-windows.bat"
Write-Host "============================================================" -ForegroundColor Green
