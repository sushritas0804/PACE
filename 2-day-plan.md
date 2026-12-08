# PACE — Sprint Plan to a Real, Running Prototype (Final Review: Thursday)

**Tonight is Monday night. Thursday is the final review.** That gives us two full build days (**Tuesday = Day 1, Wednesday = Day 2**) plus Thursday morning for rehearsal only.

**Current repo state (checked Monday night):** all folders (`app/`, `k8s/`, `ml/`, `traffic/`, `monitoring/`) are empty scaffolding — everything below is built from scratch, which is exactly why the plan is checkbox-driven and timeboxed.

**Rule for tonight: install and verify only. Do not start building at midnight — that's how a prototype gets half-broken.**

---

## Progress snapshot — updated Tuesday ~13:15 (mid Day 1)

**Done:**
- Pre-flight ✓ (list below): minikube v1.39 + helm installed, cluster Ready, **metrics-server enabled + verified** (`kubectl top nodes` live), prophet 1.5.0 in the venv
- Bindhu: `app/requirements.txt` (PRs #18/#19), her own FastAPI app, root `Dockerfile` + `.dockerignore`, and coherent `k8s/` manifests — on `main`
- Sushrita: full scaffold on `feature/ml` — `ml/` shipped and **tested without the cluster**: synthetic 14-day data → Prophet forecast + 95% CI → cost-aware decision layer self-test (quiet/ramp/post-spike scenarios); scaler loop + traffic generator written
- Merge complete on `feature/ml`, policy: **Bindhu's naming wins** (`pace-exam-portal`); app = her exam routes + demo instrumentation (`/metrics`, self-calibrating 50 ms CPU burn, `/healthz`); validated via `py_compile` + `kubectl apply --dry-run=client`

**Next today (in order):**
1. **Deploy:** `docker build -t pace-exam-portal:latest .` → `minikube image load pace-exam-portal:latest` → `bash k8s/session-setup.sh` → pods Ready + endpoints live
2. **Live HPA proof:** fire `traffic/generate_traffic.py` at the app, watch `kubectl get hpa pace-exam-portal-hpa -w` — this is the 14:00-checkpoint evidence
3. Afternoon block unchanged below (scaler loop live, Prometheus/Grafana)
4. Evening: Run A (`--strategy off`) + Run B (cost-aware) on the same replayed spike

**To confirm at the 14:00 standup:** Bindhu's Killercoda validation of `session-setup.sh`.

**Thanishka (reported 13:30):** traffic module ~65–70% done on her branch — Python load generator + mock server + k6 runner script; test files in progress; testing + verification remaining, then PR. **Decision: her generator becomes the canonical traffic module once her PR merges** (her folder per roles.md); the scaffold `traffic/generate_traffic.py` gets removed then — no duplicate generators. Contract requested: default target = live NodePort + `/api/register`, CSV schema documented, SLO basis = p95 < 500 ms.

## What reviewers will SEE (the demo, in one sentence)

A live Minikube cluster running an exam-portal app: we fire an exam-registration traffic spike at it, **default HPA reacts late** (users see a latency spike), then we **replay the identical spike** with our cost-aware predictive scaler, which **scales up before the spike and scales down after it**, and Grafana puts both runs side by side with a cost table.

That's the story arc: *reactive is late → we are early → and we spend less doing it.*

---

## Monday night — Pre-flight, ~1 hour, everyone (installs only)

- [x] **All:** confirm below in the WhatsApp group with a one-line "done" (Bindhu tracks).
- [x] **Bindhu:** install Minikube (`minikube start --driver=docker` works); enable Kubernetes → if Minikube fights you, fallback: enable the built-in Kubernetes in Docker Desktop settings. Also install **helm** (needed for the monitoring stack). *Done on Sushrita's demo machine — minikube v1.39 + helm via winget.*
- [x] **Bindhu:** start Docker Desktop before anything; confirm `kubectl get nodes` shows the node Ready.
- [x] **Sushrita:** `pip install prophet prometheus-client` in the venv; if Prophet fails on Windows, **do not debug past 20 minutes** — the fallback forecast (pandas/sklearn, already installed) is written into Day 1 and is genuinely enough for the demo. *Prophet 1.5.0 installed clean; fallback risk retired.*
- [x] **Thanishka:** verify `pip install requests`; decide traffic tool (recommend the Python generator, k6 install optional). *Decided: Python generator, zero installs.*
- [x] **Sushrita:** push `roles.md`, `2-day-plan.md` and the README role update via PR (`feature/roles-plan`) — Bindhu merges tonight so Tuesday starts clean. *Merged as PR #16.*
- [x] **Agreed cost model (Sushrita posts numbers, everyone uses same ones):** cost per pod-hour, pod capacity (req/s per pod), SLO = response time under 200 ms during spike (updated Tue: 200 ms is the README's documented evaluation plan and matches Thanishka's `monitoring/evaluation/config.json` + scenario). *Decided in code: `ml/decision.py` `CostModel` — 20 rps/pod capacity, $0.10/pod-hour; app burn calibrated so the capacity is real. Metrics namespace = `pace_app_*` with `strategy` label from `PACE_STRATEGY` env, matching Thanishka's dashboards/rules.*

## Day 1 — Tuesday: everything exists individually

> **⏱ Revised Tue 12:00 — Day 1 started at noon, not 09:00.** Morning block rolls into the afternoon; checkpoints below moved accordingly. Merci to Bindhu who already landed `requirements.txt` via PR #18/#19 while everyone slept. Day 2 plan is untouched — the buffer absorbed the slip. Don't try to "catch up" by skipping the 30-minute stuck rule; skipping that is how we lose Day 2 too.

**12:15 — instant standup** (Bindhu chairs; blockers out loud, not in DMs). Sushrita first confirms Docker green → `minikube start` (images cached, ~1 min).

### Morning block (09:15–13:00)

| Owner | Task | Done when |
|---|---|---|
| Bindhu | `app/`: tiny FastAPI (already installed) — one homepage route + one CPU-work route, `prometheus_client` metrics at `/metrics` | `docker run` locally serves the page |
| Bindhu | Authors Dockerfile + `k8s/deployment.yaml` + `service.yaml` + `hpa.yaml` (2→10 pods, CPU 50%) + `session-setup.sh`; validates them on her Killercoda cluster (Environment note in `roles.md`) | manifests + script apply clean on Killercoda |
| Sushrita | Builds the image on the demo machine + `minikube image load`, applies Bindhu's manifests locally, enables metrics-server | `kubectl get hpa` shows the HPA and pods Ready |
| Thanishka | `traffic/generate_traffic.py`: exam-portal curve (quiet → spike → quiet), drives real HTTP load against the app, writes RPS + latency to CSV | `python generate_traffic.py` visibly loads the app |
| Sushrita | `ml/`: forecasting function + cost-aware decision function, tested purely against `ml/data/traffic.csv` **on sample data, no cluster needed** | given a load curve, it prints: forecast, confidence, chosen pod count + one-line reason |

**14:00 checkpoint (hard stop):** HPA runs under manual load; load generator produces spikes; decision layer works on data. Anything red → start the 30-minute rule from `roles.md`.

### Afternoon block (14:00–18:00)

| Owner | Task | Done when |
|---|---|---|
| Sushrita | **Scaler integration:** loop every 30 s → forecast → decide → `kubectl scale deployment ... --replicas=N` → log the decision (CSV + console). Same loop with `cost_weight=0` = third strategy, "simple ML predictive" | a synthetic spike causes pods to be added **before** CPU rises |
| Bindhu | Baseline run #1: HPA-only under Thanishka's spike. Watch it react late on purpose. Save `kubectl get hpa` log | one full baseline run captured |
| Thanishka | Prometheus + Grafana into the cluster (`helm install kube-prometheus-stack`), first panels: pods, CPU, request rate, latency | panels show live values from the app |
| Bindhu | Keep merging PRs as they land; keep `main` green | no branch older than 2 hours |

**~19:00 checkpoint:** the full loop has run once end-to-end (spike → preemptive scale-up → scale-down).

### Evening block (20:00–21:30)

- [ ] First full Run A (reactive HPA) + Run B (cost-aware) against the **same** replayed spike.
- [ ] Fix whatever inevitably "worked at 6 pm and not at 8 pm".
- [ ] Everyone posts tomorrow's first task in the group before logging off.

## Day 2 — Wednesday: polish, measure, record the backup

**09:00 standup.**

### Morning block

- [ ] **Thanishka:** finish the comparison dashboard — side-by-side panels for Run A vs Run B; add the forecast overlay + decision-log panel (this is what makes the layer look *explainable*, which is a synopsis objective).
- [ ] **Bindhu:** clean re-run of baseline Run A (only HPA) after any Day-1 fixes; export data.
- [ ] **Sushrita:** clean re-run of Run B (cost-aware); stretch goal if all green: **Run C (simple ML predictive, `cost_weight=0`)** for the full 3-strategy table.

### Afternoon block

- [ ] **Thanishka:** numbers table — pod-hours used, latency-spike/SLO-violation duration per run → straight into slides.
- [ ] **Sushrita:** slides — architecture, forecast plot, decision-log screenshot, side-by-side Grafana, numbers table, one "future work" slide (LSTM, real billing, AAPA comparison).
- [ ] **Sushrita:** `scripts/demo-up.sh` at repo root — one command from a fresh `minikube start` to everything running (< 15 min); this is our insurance policy. *(Reassigned to Sushrita on Tue — Bindhu's plate was already at capacity; first draft exists on `feature/ml`.)*
- [ ] **All:** 15-min question-prep: why Prophet before LSTM, how the cost model is parameterised, why prediction confidence matters, our gap vs the 2025 papers.

### Evening block — freeze & backup (19:30–21:00)

- [ ] **Full rehearsal from cold start** using `demo-up.sh`, timed, whole run-of-show, all four speakers.
- [ ] **Record the backup demo video + export screenshots** (Grafana panels, decision log, `kubectl get hpa` before/after). If the live demo dies Thursday, the recording *is* the demo.
- [ ] Freeze: no more code changes after tonight — bug fixes only if rehearsal exposes something broken.
- [ ] Leave the cluster up if the machine allows it; if not, the script restarts everything in the morning.

## Thursday — review day (prep in the morning only)

- [ ] **Light rehearsal:** one clean pass of the run-of-show, no building, no refactoring.
- [ ] **Machine hygiene:** charger in, sleep disabled, Docker started, **pause OneDrive sync on this folder**, terminals pre-opened, fresh `git pull` from `main`.
- [ ] Buffer block right before the review. Walk in early with time in hand.

### Demo run-of-show (~10 min)

1. **Sushrita** — problem in 60 s (HPA reactive lag + cost trade-off), architecture on one slide.
2. **Bindhu** — live cluster: `kubectl get pods` → spike starts → show HPA lagging (latency panel red first, pod count catching up later).
3. **Sushrita** — replay the same spike with cost-aware scaler: decision log ("forecast 420 rps ±60 → scale to 7 pods now") and pods landing **before** the spike.
4. **Thanishka** — Grafana side-by-side: fewer SLO violations than HPA *and* fewer pod-hours than naive predictive; read the numbers table.
5. **Sushrita** — one line on future work, then questions.

**Backup if live demo fails:** recording + screenshots + decision log, seamlessly. Nobody should know it wasn't the plan.

## Priority order if time runs short

1. Live cluster + app + spike + HPA baseline reaction
2. Cost-aware scaler scaling ahead of the spike (the money shot)
3. Grafana side-by-side comparison
4. Forecast plot + decision log (explainability)
5. Third strategy (Run C) — first thing to cut

## Risks & fallbacks

| Risk | Fallback (decided in advance, no debate on the day) |
|---|---|
| Minikube misbehaves | Docker Desktop's built-in Kubernetes (enable in settings) |
| Prophet won't install on Windows | pandas/sklearn forecast (trend + hour-of-day seasonality); the demo depends on the **decision layer**, not the fanciness of the forecaster |
| Helm/monitoring stack slow | plain-manifest Prometheus + Grafana in `monitoring/`, or docker-compose Grafana importing exported Prometheus data |
| k6 blocked by installer | Python load generator (default plan anyway) |
| Live demo dies at review | backup video + screenshots + decision log (recorded Wednesday night) |
| OneDrive sync-lag corrupts mid-demo files | pause sync around the demo |
| Everyone trusted "it'll work in the morning" | Wednesday-night rehearsal + freeze. Never trust morning |

## Definition of done (all checked before walking in)

- [ ] One command (`demo-up.sh`) brings the whole stack up on a fresh machine
- [ ] Baseline HPA run: recorded, Grafana screenshot
- [ ] Cost-aware run: recorded, Grafana screenshot
- [ ] Numbers table: pod-hours + SLO-violation time per strategy
- [ ] Decision layer log: at least 3 explainable lines ("forecast X ± Y → N pods because cost model …")
- [ ] Slides match the demo, backup video exists, repo on `main` green via PRs
