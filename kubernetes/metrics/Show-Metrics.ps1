[CmdletBinding()]
param(
    [ValidateRange(0,30)][int]$PauseSeconds = 5,
    [string]$MinikubeProfile = 'taskflow-gateway-regression',
    [string]$VmUrl = 'http://127.0.0.1:8428',
    [string]$AgentUrl = 'http://127.0.0.1:8429'
)

$ErrorActionPreference = 'Stop'
$Host.UI.RawUI.WindowTitle = 'TaskFlow metrics - Live Metrics'
$ProgressPreference = 'SilentlyContinue'

function Invoke-Kube {
    & minikube -p $MinikubeProfile kubectl -- --context $MinikubeProfile @args
    if ($LASTEXITCODE -ne 0) { throw 'kubectl failed.' }
}

function Show-Step([string]$title, [scriptblock]$action) {
    try { Clear-Host } catch { }
    Write-Host 'TaskFlow | metrics | Victoria Metrics' -ForegroundColor Cyan
    Write-Host ('=' * 72) -ForegroundColor Cyan
    Write-Host $title -ForegroundColor Yellow
    Write-Host ''
    & $action
    Write-Host ''
    Start-Sleep -Seconds $PauseSeconds
}

Start-Sleep -Seconds 4

Show-Step '1. Victoria Metrics and vmagent Pods / Services' {
    Write-Host '> kubectl get pods,svc -n monitoring'
    Invoke-Kube get 'pods,svc' -n monitoring
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось получить Pod и Service в monitoring.' }
}

Show-Step '2. TaskFlow API and PostgreSQL exporter Pods' {
    Write-Host '> kubectl get pods -n taskflow'
    Invoke-Kube get pods -n taskflow
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось получить Pod в taskflow.' }
}

Show-Step '3. Kubernetes service discovery: vmagent targets' {
    Write-Host '> GET http://127.0.0.1:8429/api/v1/targets'
    $targets = Invoke-RestMethod "$AgentUrl/api/v1/targets" -TimeoutSec 8
    if (@($targets.data.activeTargets).Count -lt 2 -or @($targets.data.activeTargets | Where-Object health -ne 'up').Count -gt 0) {
        throw 'Не найдены две работающие цели vmagent (API и PostgreSQL exporter).'
    }
    $targets.data.activeTargets |
        Select-Object @{N='app';E={$_.labels.app}},health,scrapeUrl |
        Format-Table -AutoSize
}

Show-Step '4. Victoria Metrics: both targets are UP' {
    Write-Host '> GET http://127.0.0.1:8428/api/v1/query?query=up'
    $result = Invoke-RestMethod "$VmUrl/api/v1/query?query=up" -TimeoutSec 8
    if (@($result.data.result | Where-Object { $_.value[1] -eq '1' }).Count -lt 2) {
        throw 'Victoria Metrics ещё не показывает две доступные цели.'
    }
    $result.data.result |
        Select-Object @{N='app';E={$_.metric.app}},@{N='pod';E={$_.metric.pod}},@{N='up';E={$_.value[1]}} |
        Format-Table -AutoSize
}

Show-Step '5. PostgreSQL exporter: pg_up and database transactions' {
    Write-Host '> GET http://127.0.0.1:8428/api/v1/query?query=pg_up'
    $result = Invoke-RestMethod "$VmUrl/api/v1/query?query=pg_up" -TimeoutSec 8
    if (@($result.data.result | Where-Object { $_.value[1] -eq '1' }).Count -lt 1) {
        throw 'Метрика pg_up отсутствует или PostgreSQL недоступен.'
    }
    $result.data.result |
        Select-Object @{N='app';E={$_.metric.app}},@{N='pg_up';E={$_.value[1]}} |
        Format-Table -AutoSize
    Write-Host '> GET http://127.0.0.1:8428/api/v1/query?query=pg_stat_database_xact_commit{datname="taskflow"}'
    $query = [uri]::EscapeDataString('pg_stat_database_xact_commit{datname="taskflow"}')
    $result = Invoke-RestMethod "$VmUrl/api/v1/query?query=$query" -TimeoutSec 8
    if (@($result.data.result).Count -eq 0) { throw 'Метрика транзакций PostgreSQL отсутствует.' }
    $result.data.result |
        Select-Object @{N='database';E={$_.metric.datname}},@{N='commits';E={$_.value[1]}} |
        Format-Table -AutoSize
}

Show-Step '6. Four TaskFlow business counters in Victoria Metrics' {
    foreach ($name in @(
        'taskflow_projects_created_total',
        'taskflow_projects_archived_total',
        'taskflow_tasks_created_total',
        'taskflow_tasks_updated_total'
    )) {
        $result = Invoke-RestMethod "$VmUrl/api/v1/query?query=$name" -TimeoutSec 8
        if (@($result.data.result).Count -eq 0) { throw "Бизнес-метрика $name отсутствует. Выполните соответствующее действие в приложении." }
        foreach ($sample in $result.data.result) {
            '{0} = {1}' -f $name, $sample.value[1]
        }
    }
}

Show-Step '7. .NET runtime metric in Victoria Metrics' {
    Write-Host '> GET http://127.0.0.1:8428/api/v1/query?query=process_cpu_seconds_total'
    $result = Invoke-RestMethod "$VmUrl/api/v1/query?query=process_cpu_seconds_total" -TimeoutSec 8
    if (@($result.data.result).Count -eq 0) { throw 'Метрика процесса не поступает в Victoria Metrics.' }
    $result.data.result |
        Select-Object @{N='app';E={$_.metric.app}},@{N='cpu_seconds';E={$_.value[1]}} |
        Format-Table -AutoSize
}

try { Clear-Host } catch { }
Write-Host 'TaskFlow metrics: live metric collection verified.' -ForegroundColor Green
Write-Host 'Victoria Metrics Single + vmagent + API + PostgreSQL exporter.'
Start-Sleep -Seconds $PauseSeconds
