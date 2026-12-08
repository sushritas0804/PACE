<#
.SYNOPSIS
    Runs the PACE k6 exam-portal load test and prints a summary table.

.DESCRIPTION
    Thin wrapper around `k6 run traffic/k6/exam_portal.js`.

    k6 is optional for this project: traffic/python/loadgen.py needs no
    installation and produces the same summary shape. This script simply
    fails fast with a clear message when k6 is not on PATH.

.PARAMETER Target
    Base URL of the application under test. Default http://127.0.0.1:8080

.PARAMETER Scenario
    Path to the scenario JSON. Default traffic/scenarios/exam_portal.json

.PARAMETER Output
    Path for the JSON summary. Default traffic/results/k6_summary.json

.PARAMETER Only
    Comma separated phase names to run (quiet, ramp_to_registration,
    registration_spike, recovery).

.EXAMPLE
    ./traffic/k6/run_k6.ps1 -Target http://127.0.0.1:8080

.EXAMPLE
    ./traffic/k6/run_k6.ps1 -Only registration_spike
#>
[CmdletBinding()]
param(
    [string]$Target = "http://127.0.0.1:8080",
    [string]$Scenario = "",
    [string]$Output = "",
    [string]$Only = "",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$trafficDir = Split-Path -Parent $scriptDir
$repoRoot = Split-Path -Parent $trafficDir

function Resolve-RepoPath([string]$Path) {
    if ([System.IO.Path]::IsPathRooted($Path)) { return $Path }
    return (Join-Path $repoRoot $Path)
}

$scenarioPath = if ($Scenario) { Resolve-RepoPath $Scenario } else { Join-Path $trafficDir "scenarios\exam_portal.json" }
$outputPath = if ($Output) { Resolve-RepoPath $Output } else { Join-Path $trafficDir "results\k6_summary.json" }
$scriptPath = Join-Path $scriptDir "exam_portal.js"

if (-not (Test-Path $scenarioPath)) {
    Write-Error "scenario file not found: $scenarioPath"
}
if (-not (Test-Path $scriptPath)) {
    Write-Error "k6 script not found: $scriptPath"
}

Write-Host "scenario : $scenarioPath"
Write-Host "target   : $Target"
Write-Host "output   : $outputPath"
if ($Only) { Write-Host "phases   : $Only" }

if ($DryRun) {
    Write-Host ""
    Write-Host "k6 command that would run:"
    Write-Host "  k6 run `"$scriptPath`" --summary-export `"$outputPath`""
    exit 0
}

$k6 = Get-Command k6 -ErrorAction SilentlyContinue
if (-not $k6) {
    Write-Host ""
    Write-Warning "k6 is not installed on this machine."
    Write-Host "Two options:"
    Write-Host "  1) Use the zero-dependency Python generator (recommended for this project):"
    Write-Host "       python traffic/python/loadgen.py --url $Target"
    Write-Host "  2) Install k6 (needs approval): winget install k6.k6"
    exit 3
}

$outputDir = Split-Path -Parent $outputPath
if ($outputDir -and -not (Test-Path $outputDir)) {
    New-Item -ItemType Directory -Path $outputDir -Force | Out-Null
}

$env:TARGET = $Target
$env:SCENARIO = $scenarioPath
$env:OUTPUT = $outputPath
if ($Only) { $env:ONLY = $Only } else { Remove-Item Env:\ONLY -ErrorAction SilentlyContinue }

& k6 run $scriptPath --summary-export $outputPath
$exitCode = $LASTEXITCODE

if ($exitCode -ne 0) {
    Write-Warning "k6 exited with code $exitCode (a threshold breach also returns a non-zero code)."
}

if (Test-Path $outputPath) {
    Write-Host ""
    Write-Host "k6 summary written: $outputPath"
    try {
        $summary = Get-Content $outputPath -Raw | ConvertFrom-Json
        Write-Host ""
        Write-Host ("{0,-24} {1,10} {2,12} {3,10}" -f "phase", "plan rps", "requests", "p95 ms")
        foreach ($property in $summary.phases.PSObject.Properties) {
            $phase = $property.Value
            $p95 = if ($null -ne $phase.latency_ms) { [math]::Round($phase.latency_ms.p95, 1) } else { "n/a" }
            Write-Host ("{0,-24} {1,10} {2,12} {3,10}" -f $property.Name, $phase.planned_rps_mean, $phase.requests, $p95)
        }
    } catch {
        Write-Warning "could not parse the k6 summary: $_"
    }
}

exit $exitCode
