[CmdletBinding()]
param(
    [string]$MinikubeProfile = 'minikube',
    [string]$ApiUrl = 'http://127.0.0.1:8080',
    [string]$VmUrl = 'http://127.0.0.1:8428',
    [ValidateRange(15,180)][int]$DownSeconds = 45
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Net.Http
$apiPortForward = $null
$apiWasScaledDown = $false
$demoWasEnabled = $false
$httpClient = [System.Net.Http.HttpClient]::new()
$httpClient.Timeout = [TimeSpan]::FromSeconds(12)

function Invoke-Kube {
    & minikube -p $MinikubeProfile kubectl -- --context $MinikubeProfile -n taskflow @args
    if ($LASTEXITCODE -ne 0) { throw "kubectl завершился с кодом $LASTEXITCODE" }
}

function Invoke-DemoRequests([string]$mode, [int]$count) {
    $uri = "$ApiUrl/internal/slo-demo?mode=$mode"
    $tasks = [System.Collections.Generic.List[System.Threading.Tasks.Task[System.Net.Http.HttpResponseMessage]]]::new()
    for ($i = 0; $i -lt $count; $i++) {
        $tasks.Add($httpClient.GetAsync($uri))
    }
    [System.Threading.Tasks.Task]::WaitAll([System.Threading.Tasks.Task[]]$tasks.ToArray())
    $statuses = @{}
    foreach ($task in $tasks) {
        $response = $task.Result
        $code = [string][int]$response.StatusCode
        if (-not $statuses.ContainsKey($code)) { $statuses[$code] = 0 }
        $statuses[$code]++
        $response.Dispose()
    }
    "mode=$mode requests=$count statuses=$($statuses | ConvertTo-Json -Compress)"
}

function Show-Metric([string]$label, [string]$query) {
    $encoded = [uri]::EscapeDataString($query)
    $result = Invoke-RestMethod "$VmUrl/api/v1/query?query=$encoded" -TimeoutSec 8
    $values = @($result.data.result | ForEach-Object { $_.value[1] })
    "$label = $($values -join ', ')"
}

function Wait-MetricBelow([string]$label, [string]$query, [double]$threshold) {
    $encoded = [uri]::EscapeDataString($query)
    for ($i = 0; $i -lt 18; $i++) {
        $result = Invoke-RestMethod "$VmUrl/api/v1/query?query=$encoded" -TimeoutSec 8
        $series = @($result.data.result)
        if ($series.Count -gt 0) {
            $value = [double]::Parse($series[0].value[1], [Globalization.CultureInfo]::InvariantCulture)
            if ($value -lt $threshold) {
                "$label = $value"
                return
            }
        }
        Start-Sleep -Seconds 5
    }
    throw "$label не опустился ниже $threshold за 90 секунд. Проверьте сбор метрик API."
}

function Wait-ApiScrapeTarget {
    $podIp = (Invoke-Kube get pod `
        -l app.kubernetes.io/name=taskflow-api -o jsonpath='{.items[0].status.podIP}').Trim()
    if (-not $podIp) { throw 'Не найден IP нового API Pod.' }
    $query = [uri]::EscapeDataString('up{app="taskflow-api"}')
    for ($i = 0; $i -lt 24; $i++) {
        $result = Invoke-RestMethod "$VmUrl/api/v1/query?query=$query" -TimeoutSec 8
        $target = @($result.data.result | Where-Object {
            $_.metric.instance -eq "${podIp}:8080" -and $_.value[1] -eq '1'
        })
        if ($target.Count -gt 0) { return }
        Start-Sleep -Seconds 5
    }
    throw "vmagent не начал собирать метрики нового API Pod $podIp за 120 секунд."
}

try {
    if (-not (Get-Command kubectl -ErrorAction SilentlyContinue)) { throw 'kubectl не найден.' }
    $endpoint = [uri]$ApiUrl
    if ($endpoint.Scheme -ne 'http' -or $endpoint.Host -notin @('127.0.0.1','localhost')) { throw 'ApiUrl must be a loopback HTTP endpoint for port-forward.' }
    $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $endpoint.Port)
    try { $listener.Start() } finally { $listener.Stop() }
    $originalDeployment = (Invoke-Kube get deployment/taskflow-api -o json) | ConvertFrom-Json
    $originalReplicas = $originalDeployment.spec.replicas
    $originalFlag = @($originalDeployment.spec.template.spec.containers | Where-Object name -eq 'api' | ForEach-Object { $_.env } | Where-Object name -eq 'SloDemo__Enabled')
    if (@($originalFlag | Where-Object valueFrom).Count) { throw 'SloDemo flag uses valueFrom; cannot temporarily override it.' }
    $null = Invoke-RestMethod "$VmUrl/api/v1/query?query=up" -TimeoutSec 8
    Write-Host '1/5 Включаем демонстрационный маршрут только в локальном кластере.'
    Invoke-Kube set env deployment/taskflow-api SloDemo__Enabled=true
    $demoWasEnabled = $true
    Invoke-Kube rollout status deployment/taskflow-api --timeout=180s
    Wait-ApiScrapeTarget

    $logBase = Join-Path $env:TEMP "taskflow-slo-portforward-$PID"
    $apiPortForward = Start-Process -FilePath (Get-Command kubectl).Source `
        -ArgumentList @('--context', $MinikubeProfile, '-n', 'taskflow', 'port-forward', 'svc/taskflow-api', "$($endpoint.Port):8080") `
        -PassThru -WindowStyle Hidden -RedirectStandardOutput "$logBase.out" -RedirectStandardError "$logBase.err"
    $ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        try {
            $tcp = [System.Net.Sockets.TcpClient]::new('127.0.0.1', $endpoint.Port)
            $tcp.Dispose()
            $ready = $true
            break
        } catch { Start-Sleep -Seconds 1 }
    }
    if (-not $ready) { throw "API port-forward не готов. См. $logBase.err" }

    Write-Host '2/5 Быстрые успешные запросы: базовая линия.'
    Invoke-DemoRequests 'ok' 120
    Start-Sleep -Seconds 35
    Show-Metric 'probe_success' 'probe_success{job="taskflow-http-probe"}'
    Show-Metric 'HTTP 503 (rate)' 'sum(rate(http_requests_received_total{app="taskflow-api",code="503"}[1m]))'

    Write-Host '3/5 Медленные ответы: доля быстрых запросов должна снизиться.'
    Invoke-DemoRequests 'slow' 1
    Start-Sleep -Seconds 20
    Invoke-DemoRequests 'slow' 180
    Start-Sleep -Seconds 35
    Show-Metric 'fast SLI (5m)' 'sum(increase(http_request_duration_seconds_bucket{app="taskflow-api",le="0.512"}[5m])) / sum(increase(http_request_duration_seconds_count{app="taskflow-api"}[5m]))'

    Write-Host '4/5 Ошибки 503: доля запросов без 5xx должна снизиться.'
    Invoke-DemoRequests 'fail' 1
    Start-Sleep -Seconds 20
    Invoke-DemoRequests 'fail' 180
    Start-Sleep -Seconds 35
    Wait-MetricBelow 'HTTP SLI (5m)' '1 - (sum(increase(http_requests_received_total{app="taskflow-api",code=~"5.."}[5m])) or vector(0)) / sum(increase(http_requests_received_total{app="taskflow-api"}[5m]))' 0.95

    Write-Host "5/5 Останавливаем API на $DownSeconds с и восстанавливаем."
    Invoke-Kube scale deployment/taskflow-api --replicas=0
    $apiWasScaledDown = $true
    Start-Sleep -Seconds $DownSeconds
    Show-Metric 'probe_success during outage' 'probe_success{job="taskflow-http-probe"}'
    Show-Metric 'availability SLI (5m)' 'avg_over_time(((max(probe_success{job="taskflow-http-probe"}) or vector(0)) * (max(up{job="taskflow-http-probe"}) or vector(0)))[5m:15s])'
    Invoke-Kube scale deployment/taskflow-api "--replicas=$originalReplicas"
    $apiWasScaledDown = $false
    Invoke-Kube rollout status deployment/taskflow-api --timeout=180s
    Start-Sleep -Seconds 45
    Show-Metric 'probe_success after recovery' 'probe_success{job="taskflow-http-probe"}'
    Write-Host 'Демонстрация завершена. Обновите графики VMUI за последние 10–15 минут.'
}
finally {
    if ($apiWasScaledDown) {
        try { Invoke-Kube scale deployment/taskflow-api "--replicas=$originalReplicas" } catch { Write-Warning $_ }
    }
    if ($demoWasEnabled) {
        try {
            $restoreFlag = if ($originalFlag) { "SloDemo__Enabled=$($originalFlag[0].value)" } else { 'SloDemo__Enabled-' }; Invoke-Kube set env deployment/taskflow-api $restoreFlag
            Invoke-Kube rollout status deployment/taskflow-api --timeout=180s
        } catch { Write-Warning $_ }
    }
    if ($apiPortForward) {
        try { Stop-Process -Id $apiPortForward.Id -Force -ErrorAction SilentlyContinue } catch { }
    }
    $httpClient.Dispose()
}
