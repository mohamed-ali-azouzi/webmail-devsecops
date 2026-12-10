# Start the whole lab on Windows (Docker Desktop) and print where to log in.
# Usage, from this folder:  powershell -ExecutionPolicy Bypass -File .\start.ps1
# Add -HidePasswords when presenting or recording the screen.
param([switch]$HidePasswords)
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot

# 1. Docker Desktop must be running.
docker info *> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Docker is not running: starting Docker Desktop..."
    Start-Process "$env:ProgramFiles\Docker\Docker\Docker Desktop.exe"
    for ($i = 0; $i -lt 60; $i++) { Start-Sleep 3; docker info *> $null; if ($LASTEXITCODE -eq 0) { break } }
    if ($LASTEXITCODE -ne 0) { throw "Docker Desktop did not start. Open it by hand, wait for 'Engine running', then rerun this script." }
}

# 2. First run: create .env with random secrets (never committed).
if (-not (Test-Path .env)) {
    function New-Secret { -join ((1..32) | ForEach-Object { '{0:x2}' -f (Get-Random -Max 256) }) }
    @"
SECRET_KEY=$(New-Secret)
SEED_PASSWORD=$(New-Secret)
GRAFANA_ADMIN_PASSWORD=$(New-Secret)
IMAGE_TAG=dev
"@ | Set-Content .env -Encoding ascii
    Write-Host "Created .env with random secrets."
}

# 3. Build and start the 12 containers, then wait for the webmail health check.
docker compose up -d --build
if ($LASTEXITCODE -ne 0) { throw "docker compose up failed: read the error above (often a port already in use: 8080, 3000, 8025, 9090, 9093)." }
for ($i = 0; $i -lt 40; $i++) {
    if ((docker inspect -f '{{.State.Health.Status}}' webmail) -eq 'healthy') { break }; Start-Sleep 3
}

$envs = @{}; Get-Content .env | Where-Object { $_ -match '^\w+=' } | ForEach-Object { $k, $v = $_ -split '=', 2; $envs[$k] = $v }
if ($HidePasswords) { $envs.SEED_PASSWORD = '(SEED_PASSWORD in .env)'; $envs.GRAFANA_ADMIN_PASSWORD = '(GRAFANA_ADMIN_PASSWORD in .env)' }
Write-Host ""
Write-Host "Webmail      http://localhost:8080   login alice@lab.local (or bob@lab.local)  password $($envs.SEED_PASSWORD)"
Write-Host "Grafana      http://localhost:3000   login admin  password $($envs.GRAFANA_ADMIN_PASSWORD)"
Write-Host "Mailpit      http://localhost:8025   (copies of sent mail + alert emails)"
Write-Host "Prometheus   http://localhost:9090   Alertmanager http://localhost:9093"
Write-Host "Stop with:   docker compose down     (add -v to also wipe the data)"
