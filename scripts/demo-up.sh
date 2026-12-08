#!/usr/bin/env bash
# PACE demo-up - one command from cold to a live demo.
# Owner: Sushrita (demo machine). Killercoda mode by Bindhu's session-setup approach.
#
#   bash scripts/demo-up.sh                              # full Minikube path (default)
#   bash scripts/demo-up.sh --strategy pace-hpa          # label pods for Run A (baseline)
#   bash scripts/demo-up.sh --skip-build                 # image already built + loaded
#   bash scripts/demo-up.sh --killercoda                 # Killercoda: build in place + ctr import
#
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

STRATEGY="pace-costaware"
SKIP_BUILD=0
MODE="minikube"
for arg in "$@"; do
  case "$arg" in
    --strategy=*) STRATEGY="${arg#*=}" ;;
    --skip-build) SKIP_BUILD=1 ;;
    --killercoda) MODE="killercoda" ;;
    *) echo "unknown arg: $arg (use --strategy=NAME | --skip-build | --killercoda)"; exit 1 ;;
  esac
done

if [ "$MODE" = "minikube" ]; then
  echo "== 1/5 cluster =="
  if ! minikube status >/dev/null 2>&1; then
    minikube start --driver=docker --cpus=2 --memory=4096
    minikube addons enable metrics-server
  else
    echo "   minikube already running (ok)"
  fi

  if [ "$SKIP_BUILD" -eq 0 ]; then
    echo "== 2/5 build image (repo-root Dockerfile) =="
    docker build -t pace-exam-portal:latest .
    echo "== 3/5 load image into minikube =="
    minikube image load pace-exam-portal:latest
  else
    echo "== 2-3/5 skipped (--skip-build) =="
  fi

  echo "== 4/5 deploy + strategy label =="
  bash k8s/session-setup.sh
  kubectl set env deployment/pace-exam-portal PACE_STRATEGY="$STRATEGY"
  kubectl rollout status deployment/pace-exam-portal --timeout=180s

  echo "== 5/5 tunnel + runbook =="
  if ! curl -s -m 2 http://127.0.0.1:18080/healthz > /dev/null 2>&1; then
    (kubectl port-forward svc/pace-exam-portal-service 18080:8000 > /tmp/pace-portforward.log 2>&1 &)
    sleep 3
  fi
  IP="$(minikube ip)"
  cat <<EOF

  Demo is up  (strategy label: $STRATEGY)
    via tunnel  (always works):  http://127.0.0.1:18080
    via NodePort (often blocked on Windows/WSL2):  http://$IP:30080

  load:    python traffic/python/loadgen.py --url http://127.0.0.1:18080   [after Thanishka merge]
           python traffic/generate_traffic.py --host http://127.0.0.1:18080   [temporary scaffold]
  scaler:  python ml/scaler.py --app http://127.0.0.1:18080 --strategy cost-aware
  watch:   kubectl get hpa pace-exam-portal-hpa -w     |     kubectl top pods -l app=pace-exam-portal

  NOTE: keep the port-forward process alive for the whole demo (it is the tunnel).
EOF

else
  echo "== killercoda mode =="
  echo "   building image in place, importing via containerd (Bindhu's approach)..."
  docker build -t pace-exam-portal:latest .
  docker save -o /tmp/pace-exam-portal.tar pace-exam-portal:latest
  ctr --address /run/containerd/containerd.sock --namespace k8s.io images import --local --all-platforms /tmp/pace-exam-portal.tar
  rm /tmp/pace-exam-portal.tar
  bash k8s/session-setup.sh
  kubectl set env deployment/pace-exam-portal PACE_STRATEGY="$STRATEGY"
  kubectl rollout status deployment/pace-exam-portal --timeout=180s
  kubectl get pods,hpa,svc
  echo "PACE demo is up on Killercoda."
fi
