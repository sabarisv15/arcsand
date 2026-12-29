# ArcSand One-Click Installer for Windows 10 / 11 (Docker Desktop + WSL2)
# Works both from the repository (installers\) and from an exported offline USB bundle.
#
# Optional environment variables:
#   ARCSAND_INSTALL_TEMPLATES  Templates to make available: general, cyber, or "general cyber".
#                              Defaults to the contents of install-templates.txt next to the
#                              compose file, else "general".
#   ARCSAND_INSTALL_READY_RETRIES  Readiness polls (2 s apart) before giving up. Default 30.

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
if ((Test-Path (Join-Path $ScriptDir "docker-compose.offline.yml")) -or (Test-Path (Join-Path $ScriptDir "docker-compose.yml"))) {
    $RootDir = $ScriptDir
} else {
    $RootDir = Split-Path -Parent $ScriptDir
}
Set-Location $RootDir

# Prints a readable error (no PowerShell stack frame) and ends the installation with exit code 1.
function Stop-Install {
    param([string]$Message)
    Write-Host ""
    Write-Host "[ERROR] $Message" -ForegroundColor Red
    exit 1
}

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
    if ($env:ProgramFiles) {
        $DockerDesktopExe = Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe"
        if (Test-Path $DockerDesktopExe) {
            Start-Process -FilePath $DockerDesktopExe
        }
    }

    $Ready = $false
    for ($i = 1; $i -le 90; $i++) {
        if (Test-DockerReady) {
            $Ready = $true
            break
        }
        Start-Sleep -Seconds 1
    }

    if (-not $Ready) {
        Write-Host "[ERROR] Docker engine did not become ready within 90 seconds." -ForegroundColor Red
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

# Sets KEY=VALUE in the .env text, replacing an existing assignment or appending a new line.
function Set-EnvValue {
    param([string]$Content, [string]$Key, [string]$Value)
    $Pattern = "(?m)^" + [regex]::Escape($Key) + "=.*$"
    $Line = "$Key=$Value"
    if ([regex]::IsMatch($Content, $Pattern)) {
        return [regex]::Replace($Content, $Pattern, { param($m) $Line })
    }
    if ($Content.Length -gt 0 -and -not $Content.EndsWith("`n")) { $Content += "`r`n" }
    return $Content + $Line + "`r`n"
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
            "DOCKER_SOCKET_GID=0"
            "ARCSAND_ALLOWED_MOUNT_ROOTS="
            "ARCSAND_OCR_SERVICE_URL=http://host.docker.internal:8119"
            "ARCSAND_VLM_FALLBACK_URL=http://host.docker.internal:8080/v1"
            "ARCSAND_VLM_FALLBACK_MODEL=muse-glimmer-1.5"
        ) | Set-Content -Path $EnvFile -Encoding ASCII
    }
}

$EnvContent = Get-Content -Path $EnvFile -Raw
if ($null -eq $EnvContent) { $EnvContent = "" }
if ($EnvContent -match "change-me-in-production") {
    $EnvContent = $EnvContent.Replace("change-me-in-production", (New-RandomBase64Token))
}
if ($EnvContent -match "change-me-to-64-hex-chars") {
    $EnvContent = $EnvContent.Replace("change-me-to-64-hex-chars", (New-RandomHexSecret))
}
# Windows and macOS always run sandboxes as Docker containers.
$EnvContent = Set-EnvValue -Content $EnvContent -Key "ARCSAND_BACKEND" -Value "docker"
Set-Content -Path $EnvFile -Value $EnvContent -Encoding ASCII -NoNewline
Write-Host "[OK] Configuration ready in $EnvFile" -ForegroundColor Green

# 4. Decide which sandbox templates this installation needs
$TemplateSpec = $env:ARCSAND_INSTALL_TEMPLATES
$TemplateListFile = Join-Path $RootDir "install-templates.txt"
if (-not $TemplateSpec -and (Test-Path $TemplateListFile)) {
    $TemplateSpec = (Get-Content -Path $TemplateListFile | Where-Object { $_ -and -not $_.StartsWith("#") }) -join " "
}
if (-not $TemplateSpec) { $TemplateSpec = "general" }
$Templates = @($TemplateSpec -split "[\s,]+" | Where-Object { $_ })
foreach ($Template in $Templates) {
    if ($Template -notin @("general", "cyber")) {
        Stop-Install "Unknown ArcSand template '$Template' (expected general or cyber)."
    }
}

function Test-DockerImage {
    param([string]$Image)
    $null = & docker image inspect $Image 2>$null
    return ($LASTEXITCODE -eq 0)
}

# 5. Detect Offline USB Bundle vs Online Build Mode, and make the images available
$ImagesDir = Join-Path $RootDir "images"
$OfflineArchives = @()
if (Test-Path $ImagesDir) {
    $OfflineArchives = @(Get-ChildItem -Path $ImagesDir -File | Where-Object { $_.Name -like "*.tar" -or $_.Name -like "*.tar.gz" } | Sort-Object Name)
}
$Offline = ($OfflineArchives.Count -gt 0)
$ComposeArgs = @("compose")
if ($Offline) { $ComposeArgs += @("-f", "docker-compose.offline.yml") }

if ($Offline) {
    Write-Host ""
    Write-Host "[INFO] Offline USB image bundle detected ($($OfflineArchives.Count) archive(s)). Loading into Docker..." -ForegroundColor Cyan
    foreach ($Archive in $OfflineArchives) {
        Write-Host "       Loading $($Archive.Name)..."
        & docker load -i $Archive.FullName
        if ($LASTEXITCODE -ne 0) { Stop-Install "Failed to load image archive $($Archive.Name)" }
    }
    if (-not (Test-DockerImage "arcsand-api:latest")) {
        Stop-Install "The offline bundle does not contain the arcsand-api:latest image."
    }
} else {
    Write-Host ""
    Write-Host "[INFO] Building the ArcSand API image..." -ForegroundColor Cyan
    & docker compose build
    if ($LASTEXITCODE -ne 0) { Stop-Install "docker compose build failed" }
}

foreach ($Template in $Templates) {
    $Image = "arcsand-$Template`:latest"
    if (Test-DockerImage $Image) {
        Write-Host "[OK] Sandbox template image $Image is available." -ForegroundColor Green
        continue
    }
    if ($Offline) {
        Stop-Install "Sandbox template image $Image is missing from the offline bundle (images\arcsand-$Template.tar)."
    }
    $TemplateDir = Join-Path $RootDir (Join-Path "templates" $Template)
    if (-not (Test-Path (Join-Path $TemplateDir "Dockerfile"))) {
        Stop-Install "Sandbox template image $Image is not loaded and $TemplateDir\Dockerfile is not available to build it."
    }
    Write-Host "[INFO] Building sandbox template image $Image (first run can take several minutes)..." -ForegroundColor Cyan
    & docker build --build-arg "OPENCODE_INSTALL_MODE=online" -t $Image $TemplateDir
    if ($LASTEXITCODE -ne 0) { Stop-Install "Building sandbox template image $Image failed" }
    Write-Host "[OK] Built $Image." -ForegroundColor Green
}

# 6. The API container runs as a non-root user: grant it the group that owns the Docker socket
$SocketGid = "0"
try {
    $Detected = & docker run --rm --user 0 --entrypoint stat -v "/var/run/docker.sock:/var/run/docker.sock" "arcsand-api:latest" -c "%g" "/var/run/docker.sock" 2>$null
    if ($LASTEXITCODE -eq 0 -and "$Detected".Trim() -match "^\d+$") { $SocketGid = "$Detected".Trim() }
} catch {
    Write-Host "[WARN] Could not detect the Docker socket group; using gid 0." -ForegroundColor Yellow
}
$EnvContent = Set-EnvValue -Content $EnvContent -Key "DOCKER_SOCKET_GID" -Value $SocketGid
Set-Content -Path $EnvFile -Value $EnvContent -Encoding ASCII -NoNewline

# 7. Start the API
Write-Host ""
Write-Host "[INFO] Starting ArcSand API..." -ForegroundColor Cyan
& docker @ComposeArgs up -d
if ($LASTEXITCODE -ne 0) { Stop-Install "docker compose startup failed" }

# 8. Verify live health and REAL readiness (Docker daemon reachable + template image loaded)
$Port = "8085"
$PortMatch = [regex]::Match($EnvContent, "(?m)^ARCSAND_PORT=(\d+)")
if ($PortMatch.Success) { $Port = $PortMatch.Groups[1].Value }

$HealthUrl = "http://127.0.0.1:$Port/healthz"
$ReadyUrl = "http://127.0.0.1:$Port/readyz"
Write-Host "[INFO] Waiting for ArcSand API at $HealthUrl..."

# Returns the HTTP status and body even for non-2xx answers (readyz answers 503 with diagnostics).
function Invoke-ArcSandProbe {
    param([string]$Url)
    try {
        $Resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec 20
        return @{ Code = [int]$Resp.StatusCode; Body = [string]$Resp.Content }
    } catch {
        $Code = 0
        $Body = ""
        $Response = $_.Exception.Response
        if ($Response) {
            try { $Code = [int]$Response.StatusCode } catch { $Code = 0 }
            if ($_.ErrorDetails -and $_.ErrorDetails.Message) {
                $Body = [string]$_.ErrorDetails.Message
            } elseif ($Response -is [System.Net.HttpWebResponse]) {
                $Reader = New-Object System.IO.StreamReader($Response.GetResponseStream())
                try { $Body = $Reader.ReadToEnd() } finally { $Reader.Dispose() }
            }
        }
        return @{ Code = $Code; Body = $Body }
    }
}

$Healthy = $false
$Health = $null
for ($i = 1; $i -le 30; $i++) {
    $Health = Invoke-ArcSandProbe -Url $HealthUrl
    if ($Health.Code -eq 200) {
        $Healthy = $true
        break
    }
    Start-Sleep -Seconds 1
}

if (-not $Healthy) {
    Write-Host "[ERROR] ArcSand API did not pass health check within 30 seconds." -ForegroundColor Red
    & docker logs --tail 30 arcsand-api
    exit 1
}

$ReadyRetries = 30
if ($env:ARCSAND_INSTALL_READY_RETRIES -match "^\d+$") { $ReadyRetries = [int]$env:ARCSAND_INSTALL_READY_RETRIES }
$Ready = @{ Code = 0; Body = "" }
for ($i = 1; $i -le $ReadyRetries; $i++) {
    $Ready = Invoke-ArcSandProbe -Url $ReadyUrl
    if ($Ready.Code -eq 200) { break }
    if ($i -lt $ReadyRetries) { Start-Sleep -Seconds 2 }
}

if ($Ready.Code -ne 200) {
    Write-Host ""
    Write-Host "[ERROR] ArcSand API is running but NOT READY to start sandboxes (HTTP $($Ready.Code))." -ForegroundColor Red
    Write-Host "Diagnostics from $ReadyUrl :"
    Write-Host "  $($Ready.Body)"
    Write-Host ""
    Write-Host "Recent container logs:"
    & docker logs --tail 30 arcsand-api
    exit 1
}

Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  ArcSand is RUNNING and READY" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  API Endpoint:  http://127.0.0.1:$Port"
Write-Host "  Health Status: $($Health.Body)"
Write-Host "  Ready Status:  $($Ready.Body)"
Write-Host "  Templates:     $($Templates -join ', ')"
Write-Host "  Token File:    $EnvFile"
Write-Host "  Stop Sandbox:  Double-click stop-windows.bat"
Write-Host "============================================================" -ForegroundColor Green
