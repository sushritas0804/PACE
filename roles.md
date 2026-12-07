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

## Sushrita — Project Lead, ML & Integration

**Core (as before):**
- Forecasting module in `ml/` (Prophet baseline; simple fallback if Prophet won't install).
- Cost-aware decision layer: forecast + confidence + cost model → "scale to N pods".

**New work taken on:**
- **Scaler integration:** the loop that takes the decision layer's output and actually scales the deployment (`kubectl scale`), so the demo is a closed loop, not a slide.
- **Comparison runner:** one script that replays the same spike traffic against reactive HPA vs simple-predictive vs cost-aware and logs everything.
- **Demo script + slides:** owns the 10-minute demo flow and the review walkthrough; prepares backup screenshots/recordings.
- **K8s backup:** second pair of hands on Kubernetes manifests/Minikube if Bindhu is blocked (see backup line below).

## Bindhu — Git/GitHub + Kubernetes & Docker

**Core (as before):**
- Git/GitHub management: reviews and merges all PRs, keeps `main` clean, no direct commits to main.
- Team coordination: daily standup, tracking the 2-day plan checkboxes.

**New work (ex-Harshitha):**
- **Docker:** Dockerfile for the sample app in `app/`, build and make the image available to the cluster.
- **Kubernetes (Minikube):** bring up the local cluster, enable metrics-server, write `deployment.yaml`, `service.yaml`, `hpa.yaml` in `k8s/`, verify `kubectl get hpa` actually scales under load.
- **Cluster support during runs:** keep the cluster healthy while the comparison runs happen.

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
| Minikube / manifests / HPA | Bindhu | Sushrita |
| Docker image | Bindhu | Sushrita |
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
