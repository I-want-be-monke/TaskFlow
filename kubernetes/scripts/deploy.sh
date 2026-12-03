#!/usr/bin/env sh
# Apply the manifests, re-run the idempotent migration Job, and wait for readiness.
# Usage: ./kubernetes/scripts/deploy.sh [minikube-profile] [image-tag]
set -eu

profile=${1:-minikube}
tag=${2:-metrics}
case "$tag" in
    [A-Za-z0-9_]*) ;;
    *) printf '%s\n' "Invalid Docker image tag: $tag" >&2; exit 1 ;;
esac
case "$tag" in
    *[!A-Za-z0-9_.-]*) printf '%s\n' "Invalid Docker image tag: $tag" >&2; exit 1 ;;
esac
if [ "${#tag}" -gt 128 ]; then
    printf '%s\n' "Docker image tag exceeds 128 characters." >&2
    exit 1
fi
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
manifest_root=$(CDPATH= cd -- "$script_dir/.." && pwd)

require_command() {
    command -v "$1" >/dev/null 2>&1 || {
        printf '%s\n' "Required command was not found: $1" >&2
        exit 1
    }
}

require_command kubectl
require_command minikube
require_command openssl
minikube -p "$profile" status

kubectl_for_profile() {
    kubectl --context "$profile" "$@"
}

cd "$manifest_root"
kubectl_for_profile apply -f namespace.yaml
existing_secret=$(kubectl_for_profile -n taskflow get secret taskflow-db-credentials -o name --ignore-not-found)
if [ -z "$existing_secret" ]; then
    bootstrap_password=$(openssl rand -hex 24)
    app_password=$(openssl rand -hex 24)
    migrator_password=$(openssl rand -hex 24)
    metrics_password=$(openssl rand -hex 24)
    kubectl_for_profile create -f - <<EOF
apiVersion: v1
kind: Secret
metadata:
  name: taskflow-db-credentials
  namespace: taskflow
type: Opaque
stringData:
  postgres-superuser-password: "$bootstrap_password"
  app-db-password: "$app_password"
  migrator-db-password: "$migrator_password"
  metrics-db-password: "$metrics_password"
EOF
    unset bootstrap_password app_password migrator_password metrics_password
fi

networks=$(kubectl_for_profile get nodes -o 'jsonpath={range .items[*]}{range .spec.podCIDRs[*]}{.}{" "}{end}{end}')
index=0
set --
for cidr in $networks; do
    case "$cidr" in
        *:*) continue ;;
    esac
    set -- "$@" "--from-literal=Proxy__KnownNetworks__$index=$cidr"
    index=$((index + 1))
done
[ "$index" -gt 0 ] || { printf '%s\n' 'Minikube has no IPv4 Pod CIDR.' >&2; exit 1; }
rendered_file=$(mktemp)
tagged_file=$(mktemp)
trap 'rm -f "$rendered_file" "$tagged_file"' EXIT HUP INT TERM
kubectl_for_profile -n taskflow create configmap taskflow-api-proxy-network "$@" --dry-run=client -o yaml > "$tagged_file"
kubectl_for_profile apply -f "$tagged_file"
kubectl_for_profile kustomize . > "$rendered_file"
for image in api migrator frontend; do
    grep -q "image: taskflow-$image:metrics" "$rendered_file" || {
        printf '%s\n' "Missing image taskflow-$image:metrics in rendered manifests." >&2
        exit 1
    }
done
sed -e "s|image: taskflow-api:metrics|image: taskflow-api:$tag|g" \
    -e "s|image: taskflow-migrator:metrics|image: taskflow-migrator:$tag|g" \
    -e "s|image: taskflow-frontend:metrics|image: taskflow-frontend:$tag|g" \
    -e "s|value: metrics$|value: $tag|g" \
    "$rendered_file" > "$tagged_file"
kubectl_for_profile delete job taskflow-migrator --namespace taskflow --ignore-not-found
kubectl_for_profile delete job taskflow-postgres-exporter-setup --namespace taskflow --ignore-not-found
kubectl_for_profile apply -f "$tagged_file"
kubectl_for_profile rollout restart daemonset/taskflow-vector --namespace taskflow
kubectl_for_profile wait --namespace taskflow --for=condition=complete job/taskflow-postgres-exporter-setup --timeout=180s
kubectl_for_profile wait --namespace taskflow --for=condition=ready pod -l app.kubernetes.io/name=taskflow-postgres --timeout=180s
kubectl_for_profile wait --namespace taskflow --for=condition=complete job/taskflow-migrator --timeout=180s
kubectl_for_profile rollout status --namespace taskflow deployment/taskflow-api --timeout=180s
kubectl_for_profile rollout status --namespace taskflow deployment/taskflow-blackbox-exporter --timeout=180s
kubectl_for_profile rollout status --namespace taskflow deployment/taskflow-frontend --timeout=180s
kubectl_for_profile rollout status --namespace taskflow deployment/victoria-logs --timeout=180s
kubectl_for_profile rollout status --namespace taskflow daemonset/taskflow-vector --timeout=180s
kubectl_for_profile rollout status --namespace taskflow deployment/taskflow-alertmanager --timeout=180s
kubectl_for_profile rollout status --namespace taskflow deployment/taskflow-vmalert --timeout=180s
kubectl_for_profile get all,pvc --namespace taskflow
printf '%s\n' 'Open the URL printed by this command:'
printf '%s\n' "minikube -p $profile service taskflow-frontend --namespace taskflow --url"
