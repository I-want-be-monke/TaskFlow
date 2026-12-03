[CmdletBinding()]
param(
    [string]$Profile = 'taskflow-gateway',
    [switch]$DeleteProfile
)
$options = @('--profile', $Profile)
if ($DeleteProfile) { $options += '--delete' }
& (Join-Path $PSScriptRoot 'Invoke-Gateway.ps1') stop $options
