[CmdletBinding()]
param(
    [string]$Profile = 'taskflow-gateway',
    [ValidateRange(1024,65535)][int]$Port = 18889,
    [ValidateRange(2,8)][int]$Cpus = 2,
    [ValidateRange(3072,8192)][int]$Memory = 4096
)
& (Join-Path $PSScriptRoot 'Invoke-Gateway.ps1') install @(
    '--profile', $Profile, '--port', $Port, '--cpus', $Cpus, '--memory', $Memory
)
