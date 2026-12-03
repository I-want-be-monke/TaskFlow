[CmdletBinding()]
param(
    [string]$MinikubeProfile = 'minikube'
)

$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$minikube = (Get-Command minikube -ErrorAction SilentlyContinue).Source
$helm = (Get-Command helm -ErrorAction SilentlyContinue).Source
if (-not $minikube) { throw 'minikube не найден в PATH.' }
if (-not (Get-Command kubectl -ErrorAction SilentlyContinue)) { throw 'kubectl не найден в PATH.' }
if (-not $helm) { throw 'helm не найден в PATH. Установите Helm 4.3.1 или новее.' }

docker info | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw 'Docker Engine недоступен. Перезапустите Docker Desktop и дождитесь, пока команда docker info завершится без ошибки.'
}

& $minikube -p $MinikubeProfile status | Out-Host
if ($LASTEXITCODE -ne 0) {
    throw "Профиль minikube '$MinikubeProfile' не запущен. Выполните: minikube start -p $MinikubeProfile --driver=docker"
}

kubectl --context $MinikubeProfile create namespace monitoring --dry-run=client -o yaml | kubectl --context $MinikubeProfile apply -f -
if ($LASTEXITCODE -ne 0) { throw 'Не удалось создать namespace monitoring.' }

& $helm upgrade --install vm-storage (Join-Path $root 'charts/victoria-metrics-single-0.49.0.tgz') `
    --kube-context $MinikubeProfile --namespace monitoring --values (Join-Path $root 'values-single.yaml') --wait --timeout 5m
if ($LASTEXITCODE -ne 0) { throw 'Не удалось установить VictoriaMetrics Single.' }

& $helm upgrade --install vm-scraper (Join-Path $root 'charts/victoria-metrics-agent-0.50.0.tgz') `
    --kube-context $MinikubeProfile --namespace monitoring --values (Join-Path $root 'values-agent.yaml') --wait --timeout 5m
if ($LASTEXITCODE -ne 0) { throw 'Не удалось установить vmagent.' }

kubectl --context $MinikubeProfile get pods,svc,pvc --namespace monitoring
