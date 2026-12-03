[CmdletBinding()]
param(
    [string]$MinikubeProfile = 'minikube',
    [ValidateRange(0,300)][int]$HoldSeconds = 70,
    [string]$EvidenceDirectory = (Join-Path $PSScriptRoot 'evidence'),
    [ValidateRange(1024,65535)][int]$ApiPort = 8080,
    [ValidateRange(1024,65535)][int]$RulesPort = 8881,
    [ValidateRange(1024,65535)][int]$AlertmanagerPort = 9093,
    [ValidateRange(1024,65535)][int]$InboxPort = 8096,
    [ValidateRange(1024,65535)][int]$MetricsPort = 8428
)
$ErrorActionPreference = 'Stop'
$forwards = @()
$demoEnabled = $false
$demoSucceeded = $false
$restoreError = $null
$runStartedAt = [DateTimeOffset]::UtcNow
$null = New-Item -ItemType Directory -Path $EvidenceDirectory -Force
$apiUrl = "http://127.0.0.1:$ApiPort"
$rulesUrl = "http://127.0.0.1:$RulesPort"
$inboxUrl = "http://127.0.0.1:$InboxPort"
$metricsUrl = "http://127.0.0.1:$MetricsPort"

function Invoke-Kube {
    & kubectl --context $MinikubeProfile -n taskflow @args
    if ($LASTEXITCODE -ne 0) { throw "kubectl failed: $args" }
}

function Wait-Url([string]$url) {
    for ($i = 0; $i -lt 60; $i++) {
        try { $null = Invoke-WebRequest -UseBasicParsing -Uri $url -TimeoutSec 3; return }
        catch { Start-Sleep -Seconds 2 }
    }
    throw "Endpoint not ready: $url"
}

try {
    $ports = @($ApiPort, $RulesPort, $AlertmanagerPort, $InboxPort, $MetricsPort)
    if (@($ports | Select-Object -Unique).Count -ne 5) { throw 'Port-forward ports must be distinct.' }
    foreach ($port in $ports) {
        $listener = [Net.Sockets.TcpListener]::new([Net.IPAddress]::Loopback, $port)
        try { $listener.Start() }
        finally { $listener.Stop() }
    }
    $deployment = (Invoke-Kube get deployment/taskflow-api -o json) | ConvertFrom-Json
    $originalFlags = @($deployment.spec.template.spec.containers | Where-Object name -eq 'api' |
        ForEach-Object { $_.env } | Where-Object name -in @('SloDemo__Enabled', 'AlertDemo__Enabled'))
    if (@($originalFlags | Where-Object valueFrom).Count) { throw 'Demo flags using valueFrom cannot be temporarily overridden.' }
    Invoke-Kube set env deployment/taskflow-api SloDemo__Enabled=true AlertDemo__Enabled=true
    $demoEnabled = $true
    Invoke-Kube rollout status deployment/taskflow-api --timeout=180s
    $targets = @(
        @('taskflow', 'taskflow-api', "${ApiPort}:8080"),
        @('taskflow', 'taskflow-vmalert-metrics', "${RulesPort}:8880"),
        @('taskflow', 'taskflow-alertmanager', "${AlertmanagerPort}:9093"),
        @('taskflow', 'taskflow-alert-receiver', "${InboxPort}:8080"),
        @('monitoring', 'vm-single-victoria-metrics-single-server', "${MetricsPort}:8428")
    )
    foreach ($target in $targets) {
        $log = Join-Path $env:TEMP ("taskflow-alerts-{0}-{1}" -f $target[1], $PID)
        $forwards += Start-Process -FilePath (Get-Command kubectl).Source -WindowStyle Hidden -PassThru `
            -ArgumentList @('--context',$MinikubeProfile,'-n',$target[0],'port-forward',"svc/$($target[1])",$target[2]) `
            -RedirectStandardOutput "$log.out" -RedirectStandardError "$log.err"
    }
    Wait-Url "$apiUrl/health/live"
    Wait-Url "$rulesUrl/api/v1/rules"
    Wait-Url "$inboxUrl/health"
    Wait-Url "$metricsUrl/health"
    if (@($forwards | Where-Object HasExited).Count) { throw 'A port-forward failed to start.' }
    Start-Sleep -Seconds 35
    & python (Join-Path $PSScriptRoot 'demo.py') --hold-seconds $HoldSeconds --evidence $EvidenceDirectory `
        --api $apiUrl --rules $rulesUrl --inbox $inboxUrl --vm $metricsUrl
    if ($LASTEXITCODE -ne 0) { throw 'The live alert demonstration failed. Check the output.' }
    $demoSucceeded = $true
}
finally {
    if ($demoEnabled) {
        try {
            $restoreFlags = @('SloDemo__Enabled', 'AlertDemo__Enabled') | ForEach-Object {
                $flagName = $_
                $original = $originalFlags | Where-Object name -eq $flagName
                if ($original) { "$flagName=$($original.value)" } else { "$flagName-" }
            }
            Invoke-Kube set env deployment/taskflow-api @restoreFlags
            Invoke-Kube rollout status deployment/taskflow-api --timeout=180s
        } catch { $restoreError = $_; Write-Warning $_ }
    }
    # Keep the inbox and monitoring forwards alive until recovery is confirmed.
    try {
        if ($demoSucceeded) {
            if ($restoreError) { throw $restoreError }
            & python -X utf8 (Join-Path $PSScriptRoot '../../../scripts/verify_alert_evidence.py') `
                --evidence $EvidenceDirectory --rules $rulesUrl --inbox $inboxUrl
            if ($LASTEXITCODE -ne 0) { throw 'Runtime alert recovery validation failed.' }
            Write-Host 'RECOVERED: all four matching RESOLVED notifications received; all five rules healthy.'
            Start-Sleep -Seconds $HoldSeconds
        }
    }
    finally {
        foreach ($forward in $forwards) { Stop-Process -Id $forward.Id -Force -ErrorAction SilentlyContinue }
    }
}
