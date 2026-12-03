#!/usr/bin/env sh
set -eu

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
command -v helm >/dev/null 2>&1 || { echo 'helm is required' >&2; exit 1; }
command -v kubectl >/dev/null 2>&1 || { echo 'kubectl is required' >&2; exit 1; }

kubectl create namespace monitoring --dry-run=client -o yaml | kubectl apply -f -
helm upgrade --install vm-storage "$script_dir/charts/victoria-metrics-single-0.49.0.tgz" \
  --namespace monitoring --values "$script_dir/values-single.yaml" --wait --timeout 5m
helm upgrade --install vm-scraper "$script_dir/charts/victoria-metrics-agent-0.50.0.tgz" \
  --namespace monitoring --values "$script_dir/values-agent.yaml" --wait --timeout 5m
kubectl get pods,svc,pvc --namespace monitoring
