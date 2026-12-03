[CmdletBinding()]
param([string]$MinikubeProfile = 'minikube')

$ErrorActionPreference = 'Stop'

function Invoke-Kube {
    & minikube -p $MinikubeProfile kubectl -- --context $MinikubeProfile @args
    if ($LASTEXITCODE -ne 0) { throw "kubectl failed with exit $LASTEXITCODE in $MinikubeProfile." }
}

$null = Invoke-Kube -n monitoring get service vm-single-victoria-metrics-single-server
$null = Invoke-Kube -n taskflow get deployment taskflow-alertmanager
Invoke-Kube apply -k $PSScriptRoot
Invoke-Kube -n taskflow rollout restart deployment/taskflow-alertmanager
foreach ($deployment in @('taskflow-alertmanager', 'taskflow-alert-receiver', 'taskflow-vmalert-metrics')) {
    Invoke-Kube -n taskflow rollout status "deployment/$deployment" --timeout=180s
}
