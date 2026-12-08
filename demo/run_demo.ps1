<#
.SYNOPSIS
    Drives the PACE demonstration end to end: traffic -> metrics -> results table.

.DESCRIPTION
    One command for the project demonstration. It runs the pre-flight checks,
    drives the exam-portal traffic against the application under test, exports
    the metrics from Prometheus and prints the comparison table.

    Modes
      mock    : starts the mock portal (traffic/python/mock_server.py) and drives
                the traffic against it. Needs nothing but Python, so the demo
                can always be rehearsed.
      cluster : drives the traffic against the application running in the
                Kubernetes cluster (optionally through kubectl port-forward).

    Nothing is installed and the cluster is never modified by this script.

.PARAMETER Mode
    mock or cluster. Default: mock

.PARAMETER Target
    Base URL of the application under test.
    mock mode    : http://127.0.0.1:8080
    cluster mode : http://127.0.0.1:8080 (through the port-forward)

.PARAMETER Scale
    Multiplies every phase duration of the scenario. Default 1 (about 3.5 min).

.PARAMETER QuietScale
    Multiplies only the quiet phase, to show a long quiet period before the
    registration spike. Default: same as -Scale.

.PARAMETER PrometheusUrl
    Prometheus base URL used for the metric export. If Prometheus cannot be
    reached the run still happens and the traffic summary is printed.

.PARAMETER ResultDir
    Where the run artifacts are written. Default monitoring/results/demo-<timestamp>

.PARAMETER SkipExport
    Do not export metrics or build the results table (traffic only).

.PARAMETER DryRun
    Print the plan and exit without doing anything.

.EXAMPLE
    ./demo/run_demo.ps1 -Mode mock

.EXAMPLE
    ./demo/run_demo.ps1 -Mode cluster -Scale 2 -QuietScale 6
#>
[CmdletBinding()]
param(
    [ValidateSet("mock", "cluster")]
    [string]$Mode = "mock",
    [string]$Target = "http://127.0.0.1:8080",
    [double]$Scale = 1,
    [double]$QuietScale = 0,
    [string]$PrometheusUrl = "http://localhost:9090",
    [string]$ResultDir = "",
    [switch]$SkipExport,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot = Split-Path -Parent $scriptDir

function Write-Step([string]$Message) {
    Write-Host ""
    Write-Host "==> $Message" -ForegroundColor Cyan
}

function Test-HttpReachable([string]$Url, [int]$TimeoutSeconds = 3) {
    try {
        $null = Invoke-WebRequest -Uri $Url -TimeoutSec $TimeoutSeconds -UseBasicParsing
        return $true
    } catch {
        return $false
    }
}

# --------------------------------------------------------------------------- #
# Pre-flight
# --------------------------------------------------------------------------- #
Write-Step "Pre-flight checks"

$python = Get-Command python -ErrorAction SilentlyContinue
if (-not $python) {
    Write-Error "python was not found on PATH - install Python 3.10+ (needs approval)."
}
Write-Host "python        : $($python.Source)"

$loadgen = Join-Path $repoRoot "traffic\python\loadgen.py"
$mockServer = Join-Path $repoRoot "traffic\python\mock_server.py"
$exporter = Join-Path $repoRoot "monitoring\evaluation\export_metrics.py"
$calculator = Join-Path $repoRoot "monitoring\evaluation\compute_results.py"
foreach ($path in @($loadgen, $mockServer, $exporter, $calculator)) {
    if (-not (Test-Path $path)) {
        Write-Error "missing file: $path"
    }
}

$kubectl = Get-Command kubectl -ErrorAction SilentlyContinue
Write-Host ("kubectl       : " + $(if ($kubectl) { $kubectl.Source } else { "not installed (cluster mode needs it)" }))

$timestamp = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
if (-not $ResultDir) {
    $ResultDir = Join-Path $repoRoot "monitoring\results\demo-$timestamp"
}
if ($QuietScale -le 0) { $QuietScale = $Scale }
Write-Host "mode          : $Mode"
Write-Host "target        : $Target"
Write-Host "scale         : $Scale (quiet $QuietScale)"
Write-Host "results       : $ResultDir"

if ($DryRun) {
    Write-Host ""
    Write-Host "Planned steps:"
    Write-Host "  1. start the mock portal (mode=mock only)"
    Write-Host "  2. run the traffic scenario -> traffic/results/run_<timestamp>.json"
    Write-Host "  3. export the metrics from $PrometheusUrl -> $ResultDir"
    Write-Host "  4. build the results table -> $ResultDir\results_table.md"
    exit 0
}

# --------------------------------------------------------------------------- #
# 1. Application under test
# --------------------------------------------------------------------------- #
$mockProcess = $null
$portForward = $null

if ($Mode -eq "mock") {
    Write-Step "Starting the mock exam portal"
    $mockProcess = Start-Process -FilePath "python" -ArgumentList @(
        $mockServer, "--port", ([uri]$Target).Port, "--base-latency-ms", "40",
        "--jitter-ms", "20", "--degrade", "5.0", "--max-concurrency", "8"
    ) -PassThru -WindowStyle Hidden
    $ready = $false
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Milliseconds 500
        if (Test-HttpReachable "$Target/healthz") { $ready = $true; break }
    }
    if (-not $ready) {
        if ($mockProcess) { Stop-Process -Id $mockProcess.Id -Force }
        Write-Error "the mock portal did not start on $Target"
    }
    Write-Host "mock portal ready on $Target (pid $($mockProcess.Id))"
} else {
    Write-Step "Preparing the cluster application"
    if (-not $kubectl) {
        Write-Error "cluster mode needs kubectl on PATH (Minikube setup is Harshitha's part)."
    }
    Write-Host "check the cluster state with: kubectl get pods -A"
    if (-not (Test-HttpReachable "$Target/healthz")) {
        Write-Host ""
        Write-Host "The application is not reachable on $Target."
        Write-Host "Start a port-forward in another terminal, for example:"
        Write-Host "  kubectl port-forward svc/pace-app 8080:80"
        Write-Error "abort: the application under test is not reachable"
    }
    Write-Host "application reachable on $Target"
}

# --------------------------------------------------------------------------- #
# 2. Traffic
# --------------------------------------------------------------------------- #
Write-Step "Driving the exam-portal traffic (quiet -> spike -> recovery)"
$trafficArgs = @($loadgen, "--url", $Target, "--scale", "$Scale", "--quiet-scale", "$QuietScale", "--seed", "42")
& python @trafficArgs
$trafficExit = $LASTEXITCODE

# --------------------------------------------------------------------------- #
# 3. Metrics export and results table
# --------------------------------------------------------------------------- #
if (-not $SkipExport) {
    Write-Step "Exporting the metrics from Prometheus ($PrometheusUrl)"
    if (Test-HttpReachable "$PrometheusUrl/-/healthy") {
        & python $exporter --url $PrometheusUrl --minutes 30 --out $ResultDir --quiet
        Write-Step "Building the comparison table"
        & python $calculator --input $ResultDir
    } else {
        Write-Warning "Prometheus is not reachable at $PrometheusUrl - skipping the metric export."
        Write-Host "The traffic summary above still proves the workload that was offered."
        Write-Host "Start Prometheus (or pass -PrometheusUrl) to get the results table."
    }
} else {
    Write-Step "Skipping the metric export (-SkipExport)"
}

# --------------------------------------------------------------------------- #
# 4. Cleanup
# --------------------------------------------------------------------------- #
if ($mockProcess) {
    Write-Step "Stopping the mock portal"
    Stop-Process -Id $mockProcess.Id -Force -ErrorAction SilentlyContinue
    Write-Host "mock portal stopped"
}
if ($portForward) {
    Stop-Process -Id $portForward.Id -Force -ErrorAction SilentlyContinue
}

Write-Step "Done"
Write-Host "traffic summary : traffic\results\run_*.json"
if (Test-Path (Join-Path $ResultDir "results_table.md")) {
    Write-Host "results table  : $(Join-Path $ResultDir 'results_table.md')"
}
exit $trafficExit
