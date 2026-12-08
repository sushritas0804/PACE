# PACE demonstration runbook

A timed script for the project demonstration. It assumes the monitoring stack
is already running and that the three strategies (reactive HPA, simple ML
predictive, cost-aware predictive) are deployed and labelled `app=pace-hpa`,
`app=pace-ml`, `app=pace-costaware`.

**Nothing here modifies the cluster.** The script only reads metrics and
sends traffic.

---

## 0. Before the demonstration (5 minutes, once)

| Check | Command | Expected |
|---|---|---|
| Cluster is up | `kubectl get nodes` | `minikube` Ready |
| The three deployments run | `kubectl get deploy` | `pace-hpa`, `pace-ml`, `pace-costaware` |
| Prometheus scrapes | `http://localhost:9090/targets` | all targets UP |
| Grafana is up | `http://localhost:3000` | dashboard `PACE - Strategy Comparison` opens |
| Traffic generator works | `./demo/run_demo.ps1 -Mode mock -DryRun` | prints the plan |

Optional, to be ready for a failure: rehearse the whole flow with the mock
portal (`-Mode mock`), which needs nothing but Python.

---

## 1. The demonstration (8 minutes)

### 1.1 - The problem (1 min)

Show the **PACE - Cluster Overview** dashboard.

> "This is the exam portal running on Kubernetes. Our traffic pattern is
> realistic: nothing happens for a long time, and then registration opens and
> everybody logs in at once. Kubernetes already has an autoscaler, HPA, but it
> is *reactive*: it waits until the CPUs are already on fire before it adds a
> pod. Our project predicts the spike in advance and decides the pod count
> with the cost in mind."

### 1.2 - The traffic (2 min)

Run the traffic in front of the audience:

```powershell
./demo/run_demo.ps1 -Mode cluster -Scale 1 -QuietScale 3
```

Point at the **Request rate** panel: quiet at first, then the ramp, then the
spike. Say the numbers out loud:

> "Five requests per second during the quiet period, one hundred and fifty
> during registration. Same traffic for all three strategies - that is the
> point of the scenario file in `traffic/scenarios/`."

### 1.3 - The comparison (3 min)

Switch to the **PACE - Strategy Comparison** dashboard.

| Panel | What to show | What to say |
|---|---|---|
| Pods running per strategy | the three lines | "HPA reacts last and stays high. The cost-aware layer adds fewer pods." |
| Latency p95 vs the 200 ms SLO | the red threshold | "This is the SLO from the README: 99% of requests under 200 ms." |
| SLO violation timeline | red blocks | "Red = the strategy was breaking its SLO." |
| Estimated cost per hour | the three lines | "Pod-hours x the cost per pod-hour from the cost model." |
| Strategy comparison table | the table at the bottom | "This is the table that goes into the project review." |

### 1.4 - The numbers (1.5 min)

Show the exported table:

```powershell
python monitoring/evaluation/export_metrics.py --url http://localhost:9090 --minutes 30 --out monitoring/results/demo-final
python monitoring/evaluation/compute_results.py --input monitoring/results/demo-final
```

The table has one row per strategy:

* **Pod-hours** - the trapezoidal integral of the pod count over the run.
* **SLO violation (s)** - the time the strategy was above 200 ms or above a 1% error rate.
* **Estimated cost** - pod-hours x cost per pod-hour.
* **Scaling lag** - seconds between the spike starting and the pod count rising.

> "Success for us is fewer SLO violations than HPA *and* lower cost than the
> simple ML predictor. That is exactly these two columns."

### 1.5 - The close (0.5 min)

> "Everything here runs on one laptop with open-source tools: synthetic
> traffic from our own generator, Prometheus and Grafana for the measurement,
> Prophet for the forecast, and a cost-aware decision layer that turns the
> forecast into a pod count."

---

## 2. Fallback plans

| If this fails | Do this |
|---|---|
| The cluster is not ready | Run `-Mode mock`: the mock portal reproduces the latency curve and the traffic still runs. The dashboards can point at a local Prometheus scraping the mock's `/metrics`. |
| Prometheus is not reachable | The traffic run still works; say that the numbers were exported earlier and show `monitoring/results/*/results_table.md`. |
| Grafana is not reachable | Show the exported `results_table.md` and the traffic summary (`traffic/results/run_*.json`). |
| The laptop is slow | Use `-Scale 1 -QuietScale 2` (about 4 minutes instead of 8) and only the `registration_spike` phase for a fast repeat. |
| k6 is installed and preferred | `./traffic/k6/run_k6.ps1 -Target http://127.0.0.1:8080` replays the same scenario. |

---

## 3. Quick commands

```powershell
# everything, with the mock portal (no cluster needed)
./demo/run_demo.ps1 -Mode mock

# traffic only, against the cluster
./demo/run_demo.ps1 -Mode cluster -SkipExport

# only the traffic generator, by hand
python traffic/python/loadgen.py --url http://127.0.0.1:8080 --scale 1 --quiet-scale 3

# only the registration spike (fast, for a repeat)
python traffic/python/loadgen.py --url http://127.0.0.1:8080 --only registration_spike
```
