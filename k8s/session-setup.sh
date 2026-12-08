#!/usr/bin/env bash
# PACE — one-shot cluster bring-up. Works on Minikube AND Killercoda.
# Rule from roles.md: every artifact lives in git; a fresh session is rebuilt with this script in <5 min.
#
#   ./session-setup.sh                     # use pace/exam-app:latest (needs minikube image load first)
#   ./session-setup.sh nginx:alpine        # swap in any public image (useful on Killercoda)
#
set -euo pipefail

IMAGE="${1:-pace/exam-app:latest}"
DIR="$(cd "$(dirname "$0")" && pwd)"

echo "== 1/4 applying manifests from $DIR =="
kubectl apply -f "$DIR/deployment.yaml"
kubectl apply -f "$DIR/service.yaml"
kubectl apply -f "$DIR/hpa.yaml"

echo "== 2/4 image: $IMAGE =="
kubectl set image deployment/exam-app exam-app="$IMAGE"

echo "== 3/4 metrics-server check (HPA needs it) =="
if ! kubectl -n kube-system get deployment metrics-server >/dev/null 2>&1; then
  echo "   metrics-server NOT found. On Minikube:  minikube addons enable metrics-server"
  echo "   (continuing — HPA will show <unknown> until it exists)"
else
  echo "   metrics-server present ✓"
fi

echo "== 4/4 waiting for rollout =="
kubectl rollout status deployment/exam-app --timeout=180s
kubectl get pods -l app=exam-app

NODE_IP="$(kubectl get nodes -o jsonpath='{.items[0].Status.Addresses[?(@.type=="InternalIP")].address}')"
echo
echo "✅ exam-app is live:  http://$NODE_IP:30080/   (NodePort 30080)"
echo "   load gen:  python traffic/generate_traffic.py --host http://$NODE_IP:30080"
echo "   watch HPA: kubectl get hpa exam-app -w"
