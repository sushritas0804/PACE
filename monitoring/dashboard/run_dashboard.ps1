<#
.SYNOPSIS
    Runs the PACE dashboard locally.

.DESCRIPTION
    Starts the FastAPI dashboard (the same architecture as the sample app) and
    opens it in the browser.

    The dashboard needs two things:
      1. fastapi + uvicorn  -> "pip install -r requirements.txt" (once)
      2. a Prometheus to read from -> the default is http://localhost:9090
         (kubectl port-forward -n monitoring svc/prometheus-server 9090:9090)

    Without Prometheus the dashboard still starts and says clearly that the
    metrics backend is not connected - it never shows invented numbers.

.PARAMETER Port
    Port for the dashboard. Default 8088

.PARAMETER Prometheus
    Prometheus base URL. Default: the value in config.json

.PARAMETER Open
    Open the dashboard in the default browser. Default: yes

.EXAMPLE
    ./run_dashboard.ps1

.EXAMPLE
    ./run_dashboard.ps1 -Port 8090 -Prometheus http://localhost:9090 -NoOpen
#>
[CmdletBinding()]
param(
    [int]$Port = 8088,
    [string]$Prometheus = "",
    [switch]$NoOpen,
    [switch]$Install
)

$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$venvDir = Join-Path $scriptDir ".venv"

Write-Host "PACE dashboard" -ForegroundColor Cyan
Write-Host "  directory : $scriptDir"

# --------------------------------------------------------------------------- #
# 1. dependencies
# --------------------------------------------------------------------------- #
$python = Join-Path $venvDir "Scripts\python.exe"
if (-not (Test-Path $python)) {
    if ($Install) {
        Write-Host ""
        Write-Host "==> creating the virtual environment"
        python -m venv $venvDir
        & $python -m pip install --upgrade pip | Out-Null
        Write-Host "==> installing the dashboard requirements"
        & $python -m pip install -r (Join-Path $scriptDir "requirements.txt")
    } else {
        Write-Host ""
        Write-Warning "No virtual environment found at $venvDir"
        Write-Host "Create it with:  python -m venv $venvDir"
        Write-Host "                 $venvDir\Scripts\python -m pip install -r requirements.txt"
        Write-Host "or re-run this script with -Install"
        exit 2
    }
}

# --------------------------------------------------------------------------- #
# 2. configuration
# --------------------------------------------------------------------------- #
$configPath = Join-Path $scriptDir "config.json"
if ($Prometheus) {
    $config = Get-Content $configPath -Raw | ConvertFrom-Json
    $config.prometheus.url = $Prometheus
    $config | ConvertTo-Json -Depth 12 | Set-Content $configPath -Encoding UTF8
    Write-Host "Prometheus URL set to $Prometheus in config.json"
}

$config = Get-Content $configPath -Raw | ConvertFrom-Json
Write-Host "  prometheus : $($config.prometheus.url)"

# --------------------------------------------------------------------------- #
# 3. run
# --------------------------------------------------------------------------- #
$url = "http://127.0.0.1:$Port"
Write-Host "  dashboard  : $url"
Write-Host ""
Write-Host "Press Ctrl+C to stop."

if (-not $NoOpen) {
    Start-Job -Name "pace-dashboard-open" -ScriptBlock {
        param($target)
        Start-Sleep -Seconds 3
        Start-Process $target
    } -ArgumentList $url | Out-Null
}

Push-Location $scriptDir
try {
    & $python -m uvicorn server:app --host 127.0.0.1 --port $Port
} finally {
    Pop-Location
    Get-Job -Name "pace-dashboard-open" -ErrorAction SilentlyContinue | Remove-Job -Force -ErrorAction SilentlyContinue
}
