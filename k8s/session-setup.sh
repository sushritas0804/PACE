#!/usr/bin/env bash
# PACE — one-shot cluster bring-up. Works on Minikube AND Killercoda.
# Rule from roles.md: every artifact lives in git; a fresh session is rebuilt with this script in <5 min.
#
# Build first (from the REPO ROOT — Bindhu's Dockerfile lives there):
#     docker build -t pace-exam-portal:latest .
#     minikube image load pace-exam-portal:latest        # minikube only; skip on Killercoda
#
#   ./session-setup.sh                     # use pace-exam-portal:latest
#   ./session-setup.sh nginx:alpine        # swap in any public image (useful on Killercoda)
#
set -euo pipefail

IMAGE="${1:-pace-exam-portal:latest}"
DIR="$(cd "$(dirname "$0")" && pwd)"

echo "== 1/4 applying manifests from $DIR =="
kubectl apply -f "$DIR/deployment.yaml"
kubectl apply -f "$DIR/service.yaml"
kubectl apply -f "$DIR/hpa.yaml"

echo "== 2/4 image: $IMAGE =="
kubectl set image deployment/pace-exam-portal exam-portal="$IMAGE"

echo "== 3/4 metrics-server (HPA needs it) =="
if ! kubectl -n kube-system get deployment metrics-server >/dev/null 2>&1; then
  echo "   installing metrics-server (kubeadm clusters, e.g. Killercoda)..."
  kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
else
  echo "   metrics-server present ✓"
fi
# kubeadm clusters use self-signed kubelet certs -> metrics-server needs the insecure-TLS flag.
# Minikube's addon already sets it, so this patch no-ops there. (Patch by Bindhu.)
if ! kubectl get deployment metrics-server -n kube-system \
     -o jsonpath='{.spec.template.spec.containers[0].args}' | grep -q -- '--kubelet-insecure-tls'; then
  kubectl patch deployment metrics-server -n kube-system --type='json' \
    -p='[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
  kubectl rollout status deployment/metrics-server -n kube-system --timeout=120s
fi

echo "== 4/4 waiting for rollout =="
kubectl rollout status deployment/pace-exam-portal --timeout=180s
kubectl get pods -l app=pace-exam-portal

NODE_IP="$(kubectl get nodes -o jsonpath='{.items[0].status.addresses[?(@.type=="InternalIP")].address}')"
# note: kubectl jsonpath is case-sensitive - lowercase .status.addresses
echo
echo "APP is live:  http://$NODE_IP:30080/   (NodePort 30080)"
echo "  load gen:  python traffic/generate_traffic.py --host http://$NODE_IP:30080"
echo "  watch HPA: kubectl get hpa pace-exam-portal-hpa -w"
echo "  scaler:    python ml/scaler.py --app http://$NODE_IP:30080 --strategy cost-aware"
