# Demonstration support

Everything needed to drive the PACE demonstration reliably.

| File | Purpose |
|---|---|
| `run_demo.ps1` | one command: pre-flight checks -> traffic -> metric export -> results table |
| `DEMO_RUNBOOK.md` | the timed demonstration script, what to show and what to say, and the fallback plans |

## The one command

```powershell
./demo/run_demo.ps1 -Mode mock          # rehearsal: works without a cluster
./demo/run_demo.ps1 -Mode cluster       # the real demonstration
./demo/run_demo.ps1 -Mode cluster -Scale 2 -QuietScale 6   # longer quiet period
./demo/run_demo.ps1 -Mode mock -DryRun  # print the plan only
```

The script never installs anything and never changes the cluster: it only
sends traffic, reads metrics and writes files under
`monitoring/results/demo-<timestamp>/`.

## What it does

1. **Pre-flight** - checks that Python and the tools are available and that the
   application under test answers on `/healthz`.
2. **Traffic** - in `mock` mode it starts the mock portal
   (`traffic/python/mock_server.py`), then replays the exam-portal scenario
   (`traffic/scenarios/exam_portal.json`) with the zero-dependency generator
   (`traffic/python/loadgen.py`).
3. **Metrics** - exports the window from Prometheus
   (`monitoring/evaluation/export_metrics.py`). If Prometheus cannot be
   reached the step is skipped with a warning and the run still succeeds.
4. **Results** - computes pod-hours, SLO violation time, estimated cost and
   scaling lag, and prints the comparison table
   (`monitoring/evaluation/compute_results.py`).

## Artefacts after a run

| Path | Content |
|---|---|
| `traffic/results/run_<timestamp>.json` | traffic summary (phases, latency, SLO of the offered load) |
| `traffic/results/run_<timestamp>_timeline.csv` | per-second request rate and latency |
| `monitoring/results/demo-<timestamp>/series.csv` | the exported Prometheus series |
| `monitoring/results/demo-<timestamp>/manifest.json` | the queries and the window that were exported |
| `monitoring/results/demo-<timestamp>/results_table.md` | **the comparison table for the project review** |
| `monitoring/results/demo-<timestamp>/results.json` / `results.csv` | the same numbers in machine readable form |

## Requirements

* Python 3.10+ (no packages to install).
* For the real demonstration: the cluster with the three deployments, a
  Prometheus that scrapes them, and Grafana with the
  `PACE - Strategy Comparison` dashboard. See `monitoring/README.md`.
