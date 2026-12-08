# PACE — Team Roles (Updated)

> Updated after one of the teammates left the team. Every role now has a primary and a backup so nobody is a single point of failure during the final review week.

**Effective:** immediately — sprint starts Monday night, final review Thursday (see `2-day-plan.md`)
**Team:** Sushrita (Lead), Bindhu, Thanishka

---

## Summary of changes

| Member | Before | After |
|---|---|---|
| **Sushrita** (Lead) | Forecasting model, cost-aware decision layer | **Same + more:** scaler integration (wiring decisions to the cluster), end-to-end comparison runs, demo script & slides, K8s backup |
| **Bindhu** | Git/GitHub management, coordination | **Same + Kubernetes & Docker** (ex-Harshitha's work): Minikube cluster, K8s manifests, HPA, Dockerfile/image |
| **Thanishka** | Traffic generation, Prometheus/Grafana | **Same +** metrics export & evaluation numbers (pod-hours, SLO violations), demo support |
| ~~Harshitha~~ | ~~Kubernetes/Minikube, HPA, Docker~~ | **Out of team.** Nothing was built in `k8s/` or `app/` yet, so there is no code to hand over — only the role split above. |

---

## Environment note (decided Monday night)

**Bindhu's laptop cannot run Docker Desktop** (WSL system component is damaged). Her Kubernetes environment is therefore browser-based:

- **Primary: [Killercoda](https://killercoda.com/playgrounds)** — free, real kubeadm cluster, `kubectl` preloaded, no install. Use the **One-Node-4GB** playground for HPA tests. Free sessions last **1 hour** (extendable while active, unlimited restarts).
- **Fallback: [Play with Kubernetes](https://labs.play-with-k8s.com)** — free, **4-hour** sessions, up to 5 nodes, Docker-in-Docker. Same expiry warning.

**Three iron rules for Killercoda work:**
1. Nothing valuable lives inside a session — it dies on expiry. Every YAML, Dockerfile and script lives in git.
2. One re-runnable setup script (`k8s/session-setup.sh`) that reapplies the full stack in a fresh session in **< 5 minutes**.
3. Killercoda never hosts or influences the live demo — Thursday runs on Sushrita's laptop cluster. Sessions are for authoring, validation and practice only.

Consequence of (3): Bindhu **authors** the Dockerfile and manifests; the actual image build + `minikube image load` runs on **Sushrita's** machine (the demo machine). Fixing WSL is a post-review chore, not a pre-review gamble.

---

## Sushrita — Project Lead, ML & Integration

**Core (as before):**
- Forecasting module in `ml/` (Prophet baseline; simple fallback if Prophet won't install).
- Cost-aware decision layer: forecast + confidence + cost model → "scale to N pods".

**New work taken on:**
- **Scaler integration:** the loop that takes the decision layer's output and actually scales the deployment (`kubectl scale`), so the demo is a closed loop, not a slide.
- **Comparison runner:** one script that replays the same spike traffic against reactive HPA vs simple-predictive vs cost-aware and logs everything.
- **Demo script + slides:** owns the 10-minute demo flow and the review walkthrough; prepares backup screenshots/recordings. Also owns `scripts/demo-up.sh` (rebalanced Tue — see demo-machine operations above).
- **K8s backup:** second pair of hands on Kubernetes manifests/Minikube if Bindhu is blocked (see backup line below).
- **Demo-machine operations (rebalanced Tue, at Bindhu's request):** `scripts/demo-up.sh` — the one-command cold-start rebuild (docker build → `minikube image load` → `session-setup.sh` → port-forward tunnel → runbook printout) — and all Minikube lifecycle on the demo laptop. These steps are machine-local to the demo machine, so the owner is the person with the machine.

## Bindhu — Git/GitHub + Kubernetes & Docker

**Core (as before):**
- Git/GitHub management: reviews and merges all PRs, keeps `main` clean, no direct commits to main.
- Team coordination: daily standup, tracking the 2-day plan checkboxes.

**New work (ex-Harshitha):**
- **Docker (authoring):** Dockerfile for the sample app in `app/` — written and unit-tested by you; the build runs on the demo machine (see Environment note).
- **Kubernetes:** write `deployment.yaml`, `service.yaml`, `hpa.yaml` + `session-setup.sh` in `k8s/`; validate everything on Killercoda (One-Node-4GB), including the `--kubelet-insecure-tls` metrics-server fix you contributed, and HPA behaviour there.
- **(Rebalanced Tue:)** demo-machine Minikube ops and `demo-up.sh` moved to Sushrita — your plate stays at Git/GitHub + authoring + Killercoda validation, which is already the true full K8s-author role.

## Thanishka — Traffic, Monitoring & Evaluation

**Core (as before):**
- Traffic generation in `traffic/`: synthetic exam-portal pattern — long quiet period, then a sharp spike (registration-day shape). Tool: k6 if installable, else a small Python load generator (zero install).

**Still owned + extended:**
- **Monitoring:** Prometheus + Grafana running against the cluster; the comparison dashboard (pod count, CPU, request rate, latency, estimated cost).
- **NEW — Evaluation numbers:** pull the numbers out of Grafana/Prometheus after each run (total pod-hours, SLO-violation time) so the review shows a table, not just graphs.
- **Demo support:** drives the live traffic during the demo so Sushrita can talk.

---

## Pairing & backup (so the demo never dies)

| Area | Primary | Backup |
|---|---|---|
| K8s manifests + session-setup script (validated on Killercoda) | Bindhu | Sushrita |
| Minikube / local cluster operations | Sushrita | Bindhu |
| Dockerfile authoring | Bindhu | Sushrita |
| Image build + `minikube image load` (demo machine) | Sushrita | Bindhu |
| `scripts/demo-up.sh` + demo-machine runbook | Sushrita | Bindhu |
| Forecast + decision layer | Sushrita | (theory/explainer: Bindhu reads the notes) |
| Scaler integration | Sushrita | Bindhu |
| Traffic generator | Thanishka | Sushrita |
| Prometheus / Grafana | Thanishka | Bindhu |
| PR merges, Git help | Bindhu | Sushrita |

Rule of thumb: if the primary is stuck for **30+ minutes**, the backup steps in — we don't debug alone before a review.

## Git rules (unchanged)

1. Never work directly on `main`.
2. `git checkout main && git pull` before starting.
3. `git checkout -b feature/your-work`.
4. Commit small and often. 5. `git push -u origin feature/your-work`.
6. PR on GitHub — **Bindhu checks and merges**.
7. Work in your own folder; shared files (`roles.md`, `2-day-plan.md`, README) go through the lead.
