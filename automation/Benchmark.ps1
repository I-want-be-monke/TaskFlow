[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$Baseline,
    [ValidateRange(1,2)][int]$Rounds = 1,
    [ValidateRange(6,30)][int]$Samples = 12,
    [ValidateRange(0.5,1.0)][double]$Rps = 1.0
)
$ErrorActionPreference = 'Stop'
$source = (Resolve-Path -LiteralPath $Baseline -ErrorAction Stop).ProviderPath
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$python = (Get-Command python -ErrorAction Stop).Source
$stamp = [DateTimeOffset]::UtcNow.ToString("yyyyMMdd'T'HHmmssfffffff'Z'")
$evidence = Join-Path $root "verification/performance/$stamp"
$runner = Join-Path $PSScriptRoot 'run_check.py'
$rate = $Rps.ToString([Globalization.CultureInfo]::InvariantCulture)
& $python -X utf8 $runner --timeout 3600 --output "$evidence.log" -- $python -X utf8 `
    (Join-Path $PSScriptRoot 'benchmark_compare.py') --baseline $source --output $evidence `
    --rounds $Rounds --samples $Samples --rps $rate
if ($LASTEXITCODE -ne 0) { throw "Performance comparison failed; evidence: $evidence" }
& $python -X utf8 $runner --timeout 120 --output "$evidence-report.log" -- $python -X utf8 `
    (Join-Path $PSScriptRoot 'report_performance.py') --evidence $evidence
if ($LASTEXITCODE -ne 0) { throw "Performance evidence validation failed: $evidence" }
Write-Host "Performance report: $evidence"
