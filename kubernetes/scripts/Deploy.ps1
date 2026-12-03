[CmdletBinding()]
param(
    [string]$MinikubeProfile = 'minikube',
    [ValidatePattern('^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$')]
    [string]$Tag = 'metrics'
)

$ErrorActionPreference = 'Stop'
$ManifestRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$Minikube = (Get-Command minikube -ErrorAction SilentlyContinue).Source
if (-not $Minikube) {
    $Minikube = Join-Path $env:ProgramFiles 'Kubernetes\Minikube\minikube.exe'
}

if (-not (Get-Command kubectl -ErrorAction SilentlyContinue)) { throw 'kubectl не найден.' }
if (-not (Test-Path -LiteralPath $Minikube)) { throw 'minikube не найден.' }

docker info | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw 'Docker Engine недоступен. Перезапустите Docker Desktop и дождитесь, пока команда docker info завершится без ошибки.'
}

& $Minikube -p $MinikubeProfile status | Out-Host
if ($LASTEXITCODE -ne 0) {
    throw "Профиль minikube '$MinikubeProfile' не запущен. Выполните: minikube start -p $MinikubeProfile --driver=docker"
}

function Invoke-Kubectl {
    & kubectl --context $MinikubeProfile @args
    if ($LASTEXITCODE -ne 0) {
        throw "kubectl завершился с кодом $LASTEXITCODE (контекст '$MinikubeProfile')."
    }
}

Push-Location $ManifestRoot
try {
    Invoke-Kubectl apply -f namespace.yaml
    $existingSecret = & kubectl --context $MinikubeProfile -n taskflow get secret taskflow-db-credentials -o name --ignore-not-found
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось проверить Secret PostgreSQL.' }
    if (-not $existingSecret) {
        $values = @{}
        $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
        try {
            foreach ($key in @('postgres-superuser-password', 'app-db-password', 'migrator-db-password', 'metrics-db-password')) {
                $bytes = New-Object byte[] 24
                $rng.GetBytes($bytes)
                $values[$key] = [BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()
            }
        }
        finally { $rng.Dispose() }
        $secret = @{
            apiVersion = 'v1'
            kind = 'Secret'
            metadata = @{ name = 'taskflow-db-credentials'; namespace = 'taskflow' }
            type = 'Opaque'
            stringData = $values
        }
        $secret | ConvertTo-Json -Depth 5 -Compress | & kubectl --context $MinikubeProfile create -f -
        if ($LASTEXITCODE -ne 0) { throw 'Не удалось создать Secret PostgreSQL.' }
    }

    $nodeJson = & kubectl --context $MinikubeProfile get nodes -o json
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось прочитать Pod CIDR.' }
    $network = @(($nodeJson | ConvertFrom-Json).items | ForEach-Object { $_.spec.podCIDRs } |
        Where-Object { $_ -match '^[0-9.]+/[0-9]+$' } | Sort-Object -Unique)
    if (-not $network) { throw 'В Minikube отсутствует IPv4 Pod CIDR.' }
    $proxyConfig = @{
        apiVersion = 'v1'
        kind = 'ConfigMap'
        metadata = @{ name = 'taskflow-api-proxy-network'; namespace = 'taskflow' }
        data = @{}
    }
    for ($index = 0; $index -lt $network.Count; $index++) {
        $proxyConfig.data["Proxy__KnownNetworks__${index}"] = $network[$index]
    }
    $proxyConfig | ConvertTo-Json -Depth 5 -Compress | & kubectl --context $MinikubeProfile apply -f -
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось применить Pod CIDR для API.' }

    $restartTargets = @()
    foreach ($deploymentName in @('taskflow-api', 'taskflow-frontend')) {
        $exists = & kubectl --context $MinikubeProfile -n taskflow get deployment $deploymentName -o name --ignore-not-found
        if ($LASTEXITCODE -ne 0) { throw "Could not inspect deployment $deploymentName." }
        if ($exists) { $restartTargets += $deploymentName }
    }

    $rendered = & kubectl --context $MinikubeProfile kustomize .
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось сформировать манифесты Kustomize.' }
    $manifest = ($rendered -join "`n") + "`n"
    foreach ($image in @('api', 'migrator', 'frontend')) {
        $original = "image: taskflow-${image}:metrics"
        if (-not $manifest.Contains($original)) { throw "Не найден образ $original в манифестах." }
        $manifest = $manifest.Replace($original, "image: taskflow-${image}:$Tag")
    }
    $manifest = $manifest.Replace("value: metrics`n", "value: $Tag`n")
    $manifestPath = [System.IO.Path]::GetTempFileName()
    try {
        [System.IO.File]::WriteAllText(
            $manifestPath,
            $manifest,
            [System.Text.UTF8Encoding]::new($false))
        Invoke-Kubectl delete job taskflow-migrator --namespace taskflow --ignore-not-found
        Invoke-Kubectl delete job taskflow-postgres-exporter-setup --namespace taskflow --ignore-not-found
        Invoke-Kubectl apply -f $manifestPath
    }
    finally {
        Remove-Item -LiteralPath $manifestPath -Force
    }
    foreach ($deploymentName in $restartTargets) {
        Invoke-Kubectl rollout restart "deployment/$deploymentName" --namespace taskflow
    }
    Invoke-Kubectl rollout restart daemonset/taskflow-vector --namespace taskflow
    Invoke-Kubectl wait --namespace taskflow --for=condition=complete job/taskflow-postgres-exporter-setup --timeout=180s
    Invoke-Kubectl wait --namespace taskflow --for=condition=ready pod -l app.kubernetes.io/name=taskflow-postgres --timeout=180s
    Invoke-Kubectl wait --namespace taskflow --for=condition=complete job/taskflow-migrator --timeout=180s
    Invoke-Kubectl rollout status --namespace taskflow deployment/taskflow-api --timeout=180s
    Invoke-Kubectl rollout status --namespace taskflow deployment/taskflow-blackbox-exporter --timeout=180s
    Invoke-Kubectl rollout status --namespace taskflow deployment/taskflow-frontend --timeout=180s
    Invoke-Kubectl rollout status --namespace taskflow deployment/victoria-logs --timeout=180s
    Invoke-Kubectl rollout status --namespace taskflow daemonset/taskflow-vector --timeout=180s
    Invoke-Kubectl rollout status --namespace taskflow deployment/taskflow-alertmanager --timeout=180s
    Invoke-Kubectl rollout status --namespace taskflow deployment/taskflow-vmalert --timeout=180s
    Invoke-Kubectl get 'all,pvc' --namespace taskflow
    Write-Host 'В отдельном PowerShell окне выполните:'
    Write-Host "  & '$Minikube' -p $MinikubeProfile service taskflow-frontend --namespace taskflow --url"
    Write-Host 'Для Docker driver откройте выведенный localhost-адрес, заменив http:// на https://.'
}
finally {
    Pop-Location
}
