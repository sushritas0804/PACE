# Evaluation tooling for PACE.

`export_metrics.py` reads the metrics of one comparison run from Prometheus and
writes a tidy CSV. `compute_results.py` turns that CSV into the numbers used
in the project review: pod-hours, SLO violation time, estimated cost and
scaling lag.

Standard library only - nothing to install.

## Workflow

```powershell
# 1. export the window of a run
python monitoring/evaluation/export_metrics.py --url http://localhost:9090 --minutes 30 --out monitoring/results/run-1

# 2. build the comparison table
python monitoring/evaluation/compute_results.py --input monitoring/results/run-1
```

For an explicit window use `--start` and `--end` (ISO-8601 or a unix
timestamp):

```powershell
python monitoring/evaluation/export_metrics.py --url http://localhost:9090 `
  --start 2026-12-08T10:00:00Z --end 2026-12-08T10:15:00Z --out monitoring/results/run-1
```

## Output

| File | Content |
|---|---|
| `series.csv` | `signal,strategy,timestamp,timestamp_unix,value` - the tidy export |
| `raw/<signal>.json` | the untouched Prometheus response, for the record |
| `manifest.json` | the window, the queries, which source answered (recording rule or fallback) |
| `results_table.md` | **the comparison table for the project review** |
| `results.json` / `results.csv` | the same numbers in machine readable form |

## Definitions

| Number | Definition |
|---|---|
| Pod-hours | trapezoidal integral of the running pod count over the window, divided by 3600 |
| SLO violation time | seconds in which p95 latency is above `slo.latency_ms` **or** the error ratio is above `slo.error_rate`. A sample interval counts as violating when either of its endpoints breaks the SLO. |
| Estimated cost | pod-hours x `cost.cost_per_pod_hour` |
| Scaling lag | seconds between the request rate reaching `scaling_lag.spike_threshold_ratio` of its peak and the pod count rising above the pre-spike baseline |
| Mean / max pods | simple statistics over the samples of the window |

## Configuration

`config.json` holds the SLO thresholds, the cost model and the Prometheus
queries. The exporter prefers the recorded series (`pace:*`) and falls back to
the raw Kubernetes queries when a recording rule is not loaded yet, so it also
works against a Prometheus that does not have the rules yet.

The same constants are repeated in `../prometheus/rules/pace-recording-rules.yml`
because Prometheus rules cannot use variables. The test suite checks that the
two files still agree.

## Tests

```powershell
python -m unittest discover -s monitoring/evaluation/tests -v
```

The exporter is tested against a fake Prometheus HTTP API (the recording rule
path, the fallback path and the "no data" path), and the maths is tested with
a deterministic fixture that contains the three strategy shapes.
