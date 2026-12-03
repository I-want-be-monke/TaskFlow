[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Action,
    [string[]]$Options
)
$ErrorActionPreference = 'Stop'
$python = (Get-Command python.exe -ErrorAction SilentlyContinue).Source
if (-not $python) { throw 'Требуется Python 3.10 или новее в PATH.' }
$previousEncoding = [Console]::OutputEncoding
try {
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
    & $python -X utf8 -c 'import sys; sys.exit(sys.version_info < (3, 10))'
    if ($LASTEXITCODE -ne 0) { throw 'Требуется Python 3.10 или новее в PATH.' }
    & $python -X utf8 (Join-Path $PSScriptRoot 'taskflow_gateway.py') $Action @Options
    if ($LASTEXITCODE -ne 0) { throw "Сценарий gateway завершился с кодом $LASTEXITCODE." }
}
finally {
    [Console]::OutputEncoding = $previousEncoding
}
