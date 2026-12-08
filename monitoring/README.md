# Monitoring (Prometheus + Grafana)

The measurement side of PACE: it collects the pod count, CPU, request rate,
latency and the estimated cost of every autoscaling strategy, and shows the
three strategies side by side.

```
monitoring/
├── prometheus/
│   ├── prometheus.yml              scrape configuration
│   └── rules/
│       ├── pace-recording-rules.yml  the series the dashboard uses
│       └── pace-alerts.yml           SLO and scaling alerts
├── grafana/
│   ├── dashboards/
│   │   ├── pace-comparison.json     the comparison dashboard (3 strategies)
│   │   └── pace-overview.json       cluster overview
│   └── provisioning/
│       ├── datasources/prometheus.yml
│       └── dashboards/dashboards.yml
├── evaluation/
│   ├── config.json                 cost model + SLO thresholds
│   ├── export_metrics.py            Prometheus -> series.csv
│   ├── compute_results.py           series.csv -> results table
│   └── tests/
├── tests/                          configuration tests
└── results/                        exported runs (git-ignored)
```

---

## 1. The signal contract

Everything the dashboard shows comes from these series, all grouped by the
**`strategy` label** (which is the pod label `app`):

| Signal | Recorded series | Source |
|---|---|---|
| Running pods | `pace:pods_running:by_strategy` | kube-state-metrics |
| Pod-hours per hour | `pace:pod_hours:rate1h` | derived |
| CPU cores | `pace:cpu_cores:by_strategy` | cAdvisor |
| CPU per pod | `pace:cpu_cores:per_pod:by_strategy` | derived |
| Request rate | `pace:request_rate:by_strategy` | application `/metrics` |
| Error ratio | `pace:request_error_ratio:by_strategy` | application `/metrics` |
| Latency p95 / p99 | `pace:request_latency_p95:by_strategy` | application `/metrics` |
| SLO violation (0/1) | `pace:slo_violation:by_strategy` | derived |
| Estimated cost per hour | `pace:estimated_cost:per_hour` | derived |

### What the application has to expose

The application must expose a Prometheus `/metrics` endpoint with:

```
http_requests_total{status="200"} 1234
http_request_duration_seconds_bucket{le="0.2"} 1200
```

The scrape job renames whatever the app uses to the canonical
`pace_app_http_requests_total` and `pace_app_http_request_duration_seconds_*`
names, so the rules and the dashboard do not change when the app is renamed.
The mock portal (`traffic/python/mock_server.py`) already exposes the
equivalent `pace_mock_*` names and is mapped the same way.

### What the deployments have to be labelled

The three strategies are distinguished by the pod label `app`:

```yaml
metadata:
  labels:
    app: pace-hpa          # reactive baseline
    # app: pace-ml         # simple ML predictive
    # app: pace-costaware  # cost-aware predictive
```

kube-state-metrics must copy that label into its own metric, otherwise the
pod count cannot be joined to the strategy. With the kube-prometheus-stack
Helm chart:

```bash
helm upgrade --install pace-monitoring prometheus-community/kube-prometheus-stack \
  --namespace monitoring --create-namespace \
  --set kubeStateMetrics.metricLabelsAllowlist.pods[0]=app
```

---

## 2. Installing the stack

**This needs approval - it changes the cluster.** Nothing in this repository
installs anything by itself; the commands below are for the team to run.

### Option A - in the cluster (recommended for the demonstration)

```bash
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo update
helm upgrade --install pace-monitoring prometheus-community/kube-prometheus-stack \
  --namespace monitoring --create-namespace \
  --set kubeStateMetrics.metricLabelsAllowlist.pods[0]=app \
  --set grafana.sidecar.dashboards.enabled=true \
  --set grafana.sidecar.dashboards.provider.pace.path=/var/lib/grafana/dashboards/pace
```

then copy the configuration in:

```bash
kubectl create configmap pace-prometheus-config --from-file=prometheus.yml=monitoring/prometheus/prometheus.yml -n monitoring
kubectl create configmap pace-rules --from-file=pace-recording-rules.yml=monitoring/prometheus/rules/pace-recording-rules.yml \
  --from-file=pace-alerts.yml=monitoring/prometheus/rules/pace-alerts.yml -n monitoring
```

and point the Prometheus deployment at them:

```bash
kubectl patch deployment prometheus -n monitoring --type=json \
  -p='[{"op":"add","path":"/spec/template/spec/containers/0/args/1","value":"--config.file=/etc/prometheus/prometheus_custom.yml"}]'
kubectl patch deployment prometheus -n monitoring --type=json \
  -p='[{"op":"add","path":"/spec/template/spec/volumes/-","value":{"name":"custom-config","configMap":{"name":"pace-prometheus-config"}}}]'
kubectl patch deployment prometheus -n monitoring --type=json \
  -p='[{"op":"add","path":"/spec/template/spec/containers/0/volumeMounts/-","value":{"name":"custom-config","mountPath":"/etc/prometheus"}}]'
kubectl patch deployment prometheus -n monitoring --type=json \
  -p='[{"op":"add","path":"/spec/template/spec/volumes/-","value":{"name":"rules","configMap":{"name":"pace-rules"}}}]'
kubectl patch deployment prometheus -n monitoring --type=json \
  -p='[{"op":"add","path":"/spec/template/spec/containers/0/volumeMounts/-","value":{"name":"rules","mountPath":"/etc/prometheus/rules"}}]'
```

### Option B - local binaries (no cluster changes)

Download Prometheus and Grafana, then:

```bash
prometheus --config.file=monitoring/prometheus/prometheus.yml
grafana server --homepath <grafana>/
```

and copy the provisioning files into the Grafana configuration directory:

```
<grafana>/conf/provisioning/datasources/prometheus.yml
<grafana>/conf/provisioning/dashboards/dashboards.yml
<grafana>/dashboards/pace-comparison.json
<grafana>/dashboards/pace-overview.json
```

The dashboards are also importable by hand: *Dashboards -> New -> Import ->
paste the JSON*.

### Reaching the UIs

```bash
kubectl port-forward -n monitoring svc/prometheus-server 9090:9090
kubectl port-forward -n monitoring svc/pace-monitoring-grafana 3000:80
```

---

## 3. The dashboards

| Dashboard | Uid | What it is for |
|---|---|---|
| **PACE - Strategy Comparison** | `pace-comparison` | the review dashboard: pod count, request rate, latency vs the SLO, CPU per pod, cost, SLO timeline and a comparison table |
| **PACE - Cluster Overview** | `pace-overview` | the opening slide: nodes, pods, restarts |

Both use the `strategy` template variable (All by default) and the Prometheus
datasource with the uid `prometheus`, which matches the provisioning file.

---

## 4. Evaluation numbers

```powershell
# export the metrics of a run
python monitoring/evaluation/export_metrics.py --url http://localhost:9090 --minutes 30 --out monitoring/results/run-1

# build the comparison table
python monitoring/evaluation/compute_results.py --input monitoring/results/run-1
```

The output is `results_table.md` (the table for the project review),
`results.json` and `results.csv`.

| Number | Definition |
|---|---|
| Pod-hours | trapezoidal integral of the running pod count over the window, in hours |
| SLO violation time | seconds where p95 latency > 200 ms **or** the error ratio > 1% |
| Estimated cost | pod-hours x `cost.cost_per_pod_hour` from `evaluation/config.json` |
| Scaling lag | seconds between the request rate reaching 10% of its peak and the pod count rising above the pre-spike baseline |

The cost model and the SLO thresholds live in `evaluation/config.json`; the
recording rules repeat the two constants because Prometheus rules cannot use
variables. A test checks that they still agree.

---

## 5. Tests

```powershell
python -m unittest discover -s monitoring/tests -v
python -m unittest discover -s monitoring/evaluation/tests -v
```

The configuration tests parse the YAML files (with the small `yaml_lite`
reader in `monitoring/tests/`, so the project stays dependency free) and check
the scrape jobs, the recorded series, the SLO constants, the dashboard
structure, the panel layout and the metric names used by the dashboards.

> The files have **not** been validated with `promtool` yet, because Prometheus
> is not installed on the development machine. Run
> `promtool check config monitoring/prometheus/prometheus.yml` and
> `promtool check rules monitoring/prometheus/rules/*.yml` once Prometheus is
> installed (needs approval).

---

## 6. Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `pace:pods_running:by_strategy` is empty | the pod `app` label is not in the kube-state-metrics series | set `kubeStateMetrics.metricLabelsAllowlist.pods[0]=app` and restart kube-state-metrics |
| the latency panels are empty | the app has no `/metrics` endpoint, or the port is not named `metrics` | check `kubectl get svc` and the `pace-app` scrape job |
| the strategies are not separated | the deployments do not use distinct `app` labels | label them `pace-hpa`, `pace-ml`, `pace-costaware` |
| `pace:slo_violation:by_strategy` stays 0 | no `http_request_duration_seconds_bucket` | the app must expose a latency histogram |
| CPU is 0 | cAdvisor is not scraped | check the `kubernetes-cadvisor` job in the Prometheus targets page |
