#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/.."

echo "Checking Kubernetes connection..."
kubectl cluster-info

echo "Checking Metrics Server..."
if ! kubectl get deployment metrics-server -n kube-system >/dev/null 2>&1; then
    echo "Installing Metrics Server..."
    kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
else
    echo "Metrics Server already exists. Skipping installation."
fi

if [[ "${PACE_KILLERCODA:-0}" == "1" ]]; then
    echo "Configuring Metrics Server for Killercoda..."
    if ! kubectl get deployment metrics-server -n kube-system \
        -o jsonpath='{.spec.template.spec.containers[0].args}' | grep -q -- '--kubelet-insecure-tls'; then
        kubectl patch deployment metrics-server -n kube-system \
            --type='json' \
            -p='[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
    fi
fi

echo "Waiting for Metrics Server..."
kubectl rollout status deployment/metrics-server -n kube-system --timeout=180s

echo "Deploying PACE..."
kubectl apply -f k8s/deployment.yaml
kubectl apply -f k8s/service.yaml
kubectl apply -f k8s/hpa.yaml

echo "Waiting for PACE deployment..."
kubectl rollout status deployment/pace-exam-portal --timeout=180s

echo "Checking resources..."
kubectl get deployments
kubectl get pods
kubectl get services
kubectl get hpa

echo "PACE Kubernetes setup completed!"

