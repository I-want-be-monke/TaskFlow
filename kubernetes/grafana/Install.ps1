[CmdletBinding()]
param([string]$MinikubeProfile = 'minikube')

$ErrorActionPreference = 'Stop'

function Invoke-Kube {
    & minikube -p $MinikubeProfile kubectl -- --context $MinikubeProfile -n monitoring @args
    if ($LASTEXITCODE -ne 0) { throw "kubectl failed with exit $LASTEXITCODE in $MinikubeProfile." }
}

$null = Invoke-Kube get service vm-single-victoria-metrics-single-server
$null = Invoke-Kube get service vm-single-victoria-metrics-agent

if (-not (Invoke-Kube get secret grafana-grafana-admin --ignore-not-found -o name)) {
    $bytes = New-Object byte[] 32
    $generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $generator.GetBytes($bytes) }
    finally { $generator.Dispose() }
    $secret = @{
        apiVersion = 'v1'
        kind = 'Secret'
        metadata = @{ name = 'grafana-grafana-admin'; namespace = 'monitoring' }
        type = 'Opaque'
        stringData = @{ password = [Convert]::ToBase64String($bytes) }
    }
    $secret | ConvertTo-Json -Depth 5 -Compress |
        & minikube -p $MinikubeProfile kubectl -- --context $MinikubeProfile -n monitoring create -f -
    if ($LASTEXITCODE -ne 0) { throw "Could not create the Grafana admin Secret." }
}

Invoke-Kube apply -k $PSScriptRoot
Invoke-Kube rollout status deployment/grafana --timeout=240s
Write-Host "kubectl --context $MinikubeProfile -n monitoring port-forward svc/grafana 3000:80"
