# Traffic generation (Thanishka)

Synthetic exam-portal load for the PACE project: a **long quiet period**, then a
**sharp registration-day spike**, then a recovery tail.

The workload shape lives in exactly one file, `scenarios/exam_portal.json`, and
is read by both tools, so every comparison run (reactive HPA / simple ML
predictive / cost-aware predictive) replays an identical workload.

```
traffic/
├── scenarios/exam_portal.json   scenario definition (single source of truth)
├── python/
│   ├── loadgen.py               traffic generator (standard library only)
│   └── mock_server.py           exam-portal stub used for rehearsals
├── k6/
│   ├── exam_portal.js           equivalent k6 script (same scenario file)
│   └── run_k6.ps1               Windows wrapper around `k6 run`
├── tests/                       unittest suite (standard library only)
└── results/                     run artifacts (git-ignored)
```

---

## 1. Quick start (no installation required)

Python 3.10+ is the only requirement.

```powershell
# terminal 1 - the application under test (use the mock portal until the
# real sample app in app/ is available)
python traffic/python/mock_server.py --port 8080

# terminal 2 - drive the traffic
python traffic/python/loadgen.py --url http://127.0.0.1:8080
```

The generator prints a per-phase progress line and a summary table, and writes:

| File | Content |
|---|---|
| `traffic/results/run_<UTC timestamp>.json` | full run summary (phases, totals, SLO, per-second timeline) |
| `traffic/results/run_<UTC timestamp>_timeline.csv` | per-second request rate and latency (for plotting) |

### Useful flags

| Flag | Purpose |
|---|---|
| `--url URL` | target base URL (default `http://127.0.0.1:8080`) |
| `--scale N` | multiply every phase duration (e.g. `--scale 6` for a ~21 min run) |
| `--quiet-scale N` | multiply **only** the quiet phase, to create a long quiet period without stretching the spike |
| `--only quiet,registration_spike` | run a subset of the phases (handy for demos) |
| `--repeat N` | repeat the whole scenario N times |
| `--seed 42` | reproducible runs |
| `--dry-run` | print the phase plan and exit without sending traffic |
| `--results-dir DIR` | where to write the artifacts (default `traffic/results/`) |

---

## 2. The scenario

`scenarios/exam_portal.json`:

| Phase | Type | Load | Purpose |
|---|---|---|---|
| `quiet` | constant | 5 rps | long low-load period - the autoscaler should stay at the minimum |
| `ramp_to_registration` | linear ramp | 5 -> 150 rps | deadline announced, load climbs |
| `registration_spike` | constant | 150 rps | the sharp spike: the window where reactive HPA reacts too late |
| `recovery` | linear ramp | 150 -> 5 rps | deadline passed, load drains back |

Endpoints are weighted to look like a real portal: 45 % browsing questions,
20 % registration, 15 % home page, 10 % login, 10 % health probe.

The request schedule is derived from the **integral** of the rate curve, so a
ramp really does offer `duration x (from + to) / 2` requests and a constant
phase offers `rps x duration`.

---

## 3. Running against the real application

The generator only needs an HTTP endpoint, so it works unchanged against the
sample app in `app/` (Harshitha's folder), locally or in the cluster.

```powershell
# in-cluster service
python traffic/python/loadgen.py --url http://pace-app.default.svc.cluster.local:8080

# from the laptop, through a port-forward
kubectl port-forward svc/pace-app 8080:80
python traffic/python/loadgen.py --url http://127.0.0.1:8080
```

---

## 4. k6 (optional)

k6 is **not required** for this project: the Python generator needs no
installation and produces the same summary shape. If k6 is installed on the
machine, the equivalent script is available and reads the same scenario file.

```powershell
./traffic/k6/run_k6.ps1 -Target http://127.0.0.1:8080
./traffic/k6/run_k6.ps1 -Only registration_spike
```

or directly:

```bash
k6 run traffic/k6/exam_portal.js --summary-export traffic/results/k6_summary.json
```

> The k6 script has **not been executed yet** (k6 is not installed on the
> development machine). It is verified by review only; the Python path is the
> tested one. Install k6 only with approval: `winget install k6.k6`.

---

## 5. The mock portal (`python/mock_server.py`)

A stand-in for the sample application so the traffic and monitoring workflow can
be rehearsed **before** the Kubernetes cluster exists. It reproduces the
behaviour PACE measures:

* latency that **degrades with in-flight concurrency** (`--degrade`), so a
  spike produces the latency curve we want to measure;
* optional random failures (`--error-rate`) to exercise the error-rate SLO;
* a `/metrics` endpoint in **Prometheus exposition format**, so the Phase 2
  monitoring stack can be pointed at it;
* `/__stats` for a quick JSON snapshot.

| Flag | Default | Purpose |
|---|---|---|
| `--port` | 8080 | listen port |
| `--base-latency-ms` | 15 | baseline service time |
| `--jitter-ms` | 10 | uniform jitter added to the service time |
| `--degrade` | 1.5 | latency multiplier at full concurrency |
| `--max-concurrency` | 40 | concurrency that counts as full load |
| `--error-rate` | 0.0 | probability of answering HTTP 503 |

---

## 6. Tests

```powershell
python -m unittest discover -s traffic/tests -v
```

The suite covers the scenario file, phase scaling, the request schedule (the
ramp total must equal the analytic integral), percentile maths, endpoint
weighting, the summary/SLO blocks, and two end-to-end runs against the mock
portal (a healthy run and a failing run). No third-party packages are needed.

---

## 7. How the summary is consumed later

`run_<timestamp>.json` is the evidence that a run used the intended workload.
The Phase 3 evaluation tooling reads **Prometheus** metrics for pod-hours and
SLO-violation time; this summary supplies the matching traffic-side numbers
(requests, latency percentiles, per-phase SLO breaches) so the two can be
cross-checked in the review table.

Summary shape (stable, versioned by `meta.tool_version`):

```jsonc
{
  "meta":   { "tool": "pace-loadgen", "scenario_name": "...", "target": "...", "duration_s": 210.0 },
  "phases": [ { "name": "quiet", "planned_rps_mean": 5.0, "achieved_rps": 4.98,
                "requests": 224, "errors": 0, "latency_ms": { "p50_ms": 0, "p95_ms": 0, "p99_ms": 0 },
                "slo": { "threshold_ms": 200, "violation_ratio": 0.0, "violating_windows_s": 0 } } ],
  "totals": { "requests": 12300, "errors": 0, "throughput_rps": 58.6, "latency_ms": { ... } },
  "slo":    { "threshold_ms": 200, "requests_over_threshold": 0, "violation_ratio": 0.0 },
  "timeline": [ { "t_s": 0, "requests": 5, "errors": 0, "p95_ms": 12.4 } ]
}
```
