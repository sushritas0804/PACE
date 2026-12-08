#!/usr/bin/env bash
set -euo pipefail

echo "=================================="
echo " PACE Kubernetes Session Setup"
echo "=================================="

# Move to the project root
cd "$(dirname "$0")/.."

echo "Checking Kubernetes connection..."
kubectl cluster-info

echo "Building PACE Docker image..."
docker build -t pace-exam-portal:latest .

echo "Importing image into Kubernetes..."
docker save -o /tmp/pace-exam-portal.tar pace-exam-portal:latest

ctr --address /run/containerd/containerd.sock \
  --namespace k8s.io images import --local --all-platforms /tmp/pace-exam-portal.tar

rm /tmp/pace-exam-portal.tar

echo "Installing Metrics Server..."
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml

echo "Configuring Metrics Server for Killercoda..."
if ! kubectl get deployment metrics-server -n kube-system \
  -o jsonpath='{.spec.template.spec.containers[0].args}' | grep -q -- '--kubelet-insecure-tls'; then

  kubectl patch deployment metrics-server -n kube-system \
    --type='json' \
    -p='[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
fi

kubectl rollout status deployment/metrics-server -n kube-system --timeout=120s

echo "Deploying PACE application..."
kubectl apply -f k8s/deployment.yaml
kubectl apply -f k8s/service.yaml
kubectl apply -f k8s/hpa.yaml

echo "Waiting for application pods..."
kubectl rollout status deployment/pace-exam-portal --timeout=120s

echo "Checking PACE deployment..."
kubectl get deployments
kubectl get pods
kubectl get services
kubectl get hpa

echo "PACE setup completed successfully!"
