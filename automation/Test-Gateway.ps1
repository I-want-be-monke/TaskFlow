[CmdletBinding()]
param(
    [string]$Profile = 'taskflow-gateway',
    [ValidateRange(1024,65535)][int]$Port = 18889,
    [ValidateRange(1,10)][int]$Runs = 1,
    [ValidateRange(100,200)][int]$Count = 200
)
& (Join-Path $PSScriptRoot 'Invoke-Gateway.ps1') test @(
    '--profile', $Profile, '--port', $Port, '--runs', $Runs, '--count', $Count
)
