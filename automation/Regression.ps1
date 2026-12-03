[CmdletBinding()]
param(
    [ValidateSet('Local','Monitoring','Strategies','Balance','Full')]
    [string]$Scope = 'Local',
    [ValidateRange(1,6)][int]$BalanceRuns = 6,
    [switch]$KeepProfiles
)

$ErrorActionPreference = 'Stop'
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$stamp = [DateTimeOffset]::UtcNow.ToString("yyyyMMdd'T'HHmmssfffffff'Z'")
$evidence = Join-Path $root "verification/runs/$stamp"
$null = New-Item -ItemType Directory -Path $evidence -Force
$steps = [System.Collections.Generic.List[object]]::new()
$profile = 'taskflow-gateway-regression'
$strategyProfile = 'taskflow-strategies-regression'
$python = (Get-Command python -ErrorAction Stop).Source
$pwsh = (Get-Command pwsh -ErrorAction Stop).Source
$runner = Join-Path $PSScriptRoot 'run_check.py'
$gateway = Join-Path $PSScriptRoot 'taskflow_gateway.py'

function Save-Summary {
    $steps.ToArray() | ConvertTo-Json -Depth 5 -AsArray |
        Set-Content -LiteralPath (Join-Path $evidence 'summary.json') -Encoding UTF8
}

function Invoke-Check([string]$Name, [int]$Timeout, [string[]]$Command) {
    $log = Join-Path $evidence "$Name.log"
    & $python -X utf8 $runner --timeout $Timeout --output $log -- @Command | Out-Host
    $passed = $LASTEXITCODE -eq 0
    $status = if ($passed) { 'PASS' } else { 'FAIL' }
    $steps.Add([pscustomobject]@{ step=$Name; status=$status; log="$Name.log" })
    Save-Summary
    return $passed
}

function Stop-RegressionProfile([string]$Name) {
    if (-not $KeepProfiles) {
        $null = Invoke-Check "stop-$Name" 210 @('minikube','-p',$Name,'stop')
    }
}

if ($Scope -in @('Local','Full')) {
    $null = Invoke-Check 'automation' 120 @($python,'-X','utf8','-m','unittest','discover',
        '-s',(Join-Path $PSScriptRoot 'tests'),'-v')
    $localPassed = Invoke-Check 'local' 1600 @($python,'-X','utf8',(Join-Path $PSScriptRoot 'verify_local.py'),
        '--stage','all','--output',(Join-Path $evidence 'local'))
    if ($Scope -eq 'Full' -and $localPassed) {
        $null = Invoke-Check 'coverage' 900 @($pwsh,'-NoProfile','-File',(Join-Path $PSScriptRoot 'Coverage.ps1'),
            '-EvidenceDirectory',(Join-Path $evidence 'coverage'))
        $null = Invoke-Check 'gitleaks' 300 @('docker','run','--rm','-v',"${root}:/repo:ro",'-v',"${evidence}:/reports",
            'zricethezav/gitleaks:v8.30.1','dir','--redact','--report-format','json','--report-path','/reports/gitleaks.json',
            '--config','/repo/.gitleaks.toml','/repo')
    }
}

if ($Scope -in @('Monitoring','Balance','Full')) {
    try {
        $installed = Invoke-Check 'balance-install' 2400 @($python,'-X','utf8',$gateway,'install',
            '--profile',$profile,'--cpus','4','--memory','4096')
        if ($installed) {
            if ($Scope -in @('Monitoring','Full')) {
                $monitoring = Invoke-Check 'monitoring-install' 1800 @($pwsh,'-NoProfile','-File',
                    (Join-Path $PSScriptRoot 'Monitoring.ps1'),'-Profile',$profile)
                if ($monitoring) {
                    $null = Invoke-Check 'monitoring' 900 @($python,'-X','utf8',
                        (Join-Path $PSScriptRoot 'verify_monitoring.py'),'--profile',$profile,
                        '--browser','--output',(Join-Path $evidence 'monitoring'))
                    if ($Scope -eq 'Full') {
                        $null = Invoke-Check 'observability-scenarios' 1200 @($python,'-X','utf8',
                            (Join-Path $PSScriptRoot 'verify_observability_scenarios.py'),'--output',(Join-Path $evidence 'observability-scenarios'))
                    }
                    $alertsPassed = Invoke-Check 'alerts' 1200 @($pwsh,'-NoProfile','-File',
                        (Join-Path $PSScriptRoot 'Monitoring.ps1'),'-Profile',$profile,
                        '-MonitoringOnly','-RunAlerts','-EvidenceDirectory',(Join-Path $evidence 'alerts'))
                    if ($alertsPassed) {
                        $null = Invoke-Check 'availability-and-log-alerts' 900 @($python,'-X','utf8',
                            (Join-Path $PSScriptRoot 'verify_availability_alert.py'),'--profile',$profile,
                            '--output',(Join-Path $evidence 'availability-and-log-alerts'))
                    }
                }
            }
            if ($Scope -eq 'Full') {
                $null = Invoke-Check 'reliability' 2400 @($python,'-X','utf8',
                    (Join-Path $PSScriptRoot 'verify_reliability.py'),'--profile',$profile,
                    '--reinstall','--restart-cluster','--output',(Join-Path $evidence 'reliability'))
            }
            $balancePassed = Invoke-Check 'balance' 600 @($python,'-X','utf8',$gateway,'demo','--profile',$profile,
                '--runs',"$BalanceRuns",'--count','200')
            if ($Scope -eq 'Full' -and $BalanceRuns -eq 6 -and $balancePassed) {
                $null = Invoke-Check 'balance-report' 60 @($python,'-X','utf8',
                    (Join-Path $PSScriptRoot 'report_balance.py'),'--log',(Join-Path $evidence 'balance.log'))
            }
        }
    } finally {
        Stop-RegressionProfile $profile
    }
}

if ($Scope -eq 'Full') {
    $null = Invoke-Check 'container-scan' 3000 @($python,'-X','utf8',
        (Join-Path $PSScriptRoot 'verify_images.py'),'--output',(Join-Path $evidence 'containers'))
}

if ($Scope -in @('Strategies','Full')) {
    try {
        $strategiesPassed = Invoke-Check 'strategies' 3000 @($python,'-X','utf8',
            (Join-Path $root 'kubernetes/strategies/demo.py'),'all','--profile',$strategyProfile,
            '--output',(Join-Path $evidence 'strategies'))
        if ($Scope -eq 'Full' -and $strategiesPassed) {
            $null = Invoke-Check 'strategies-reinstall' 1200 @($python,'-X','utf8',
                (Join-Path $PSScriptRoot 'verify_strategy_reinstall.py'),'--keep-profile',
                '--output',(Join-Path $evidence 'strategies-reinstall'))
        }
    } finally {
        Stop-RegressionProfile $strategyProfile
    }
}

Write-Host "Evidence: $evidence"
if ($steps.status -contains 'FAIL') { exit 1 }
