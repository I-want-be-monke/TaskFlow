[CmdletBinding()]
param(
    [ValidatePattern('^(taskflow-monitoring(?:-[a-z0-9]+)*|taskflow-gateway-regression)$')]
    [string]$Profile = 'taskflow-monitoring',
    [ValidateRange(2,4)][int]$Cpus = 4,
    [ValidateRange(4096,6144)][int]$Memory = 4096,
    [switch]$MonitoringOnly,
    [switch]$RunAlerts,
    [string]$EvidenceDirectory
)

$ErrorActionPreference = 'Stop'
$kubeRoot = Join-Path $PSScriptRoot '../kubernetes'
$previousPath = $env:Path
$releaseKubernetes = 'v1.37.0'

& docker version --format '{{.Server.Version}}'
if ($LASTEXITCODE -ne 0) { throw 'Docker Engine is unavailable.' }
& minikube -p $Profile status
if ($LASTEXITCODE -ne 0) {
    & minikube start -p $Profile --driver=docker --kubernetes-version=$releaseKubernetes --cpus=$Cpus --memory=$Memory --keep-context --wait-timeout=6m
    if ($LASTEXITCODE -ne 0) { throw "Could not start the monitoring profile $Profile." }
}

$clientVersion = & minikube -p $Profile kubectl -- version --client -o json
if ($LASTEXITCODE -ne 0) { throw "Could not resolve the kubectl client for $Profile." }
$clientVersion = ($clientVersion | ConvertFrom-Json).clientVersion.gitVersion
$arch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'arm64' } else { 'amd64' }
$cacheRoots = @()
if ($env:MINIKUBE_HOME) { $cacheRoots += @($env:MINIKUBE_HOME, (Join-Path $env:MINIKUBE_HOME '.minikube')) }
$cacheRoots += Join-Path ([Environment]::GetFolderPath('UserProfile')) '.minikube'
$cache = $cacheRoots | ForEach-Object { Join-Path $_ "cache/windows/$arch/$clientVersion" } |
    Where-Object { Test-Path -LiteralPath (Join-Path $_ 'kubectl.exe') } | Select-Object -First 1
if (-not $cache) { throw "Could not find the kubectl binary downloaded by Minikube ($clientVersion)." }

try {
    $env:Path = "$cache;$previousPath"
    if (-not $MonitoringOnly) {
        & (Join-Path $kubeRoot 'scripts/Build-And-Load.ps1') -MinikubeProfile $Profile -Tag 'refactor'
        & (Join-Path $kubeRoot 'scripts/Deploy.ps1') -MinikubeProfile $Profile -Tag 'refactor'
    }

    & (Join-Path $kubeRoot 'monitoring/Install-Monitoring.ps1') -MinikubeProfile $Profile
    & (Join-Path $kubeRoot 'alerts/Install.ps1') -MinikubeProfile $Profile
    & (Join-Path $kubeRoot 'grafana/Install.ps1') -MinikubeProfile $Profile

    if ($RunAlerts) {
        $demoOptions = @{ MinikubeProfile = $Profile; HoldSeconds = 0 }
        if ($EvidenceDirectory) { $demoOptions.EvidenceDirectory = $EvidenceDirectory }
        & (Join-Path $kubeRoot 'alerts/Run-Scenario.ps1') @demoOptions
    }
} finally {
    $env:Path = $previousPath
}
