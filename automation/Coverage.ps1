param([string]$EvidenceDirectory)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$project = $root
$output = if ($EvidenceDirectory) { [IO.Path]::GetFullPath($EvidenceDirectory) } else { Join-Path $root 'verification/coverage' }
New-Item -ItemType Directory -Path $output -Force | Out-Null
Push-Location $project
try {
    dotnet tool restore
    if ($LASTEXITCODE -ne 0) { throw 'Coverage tool restore failed' }
    dotnet tool run dotnet-coverage collect --settings coverage.settings.xml --output-format cobertura --output (Join-Path $output 'taskflow.cobertura.xml') 'dotnet test --solution TaskFlow.sln --no-build --no-restore -c Release --max-parallel-test-modules 1'
    if ($LASTEXITCODE -ne 0) { throw 'Coverage test execution failed' }
    [xml]$coverage = Get-Content -Raw (Join-Path $output 'taskflow.cobertura.xml')
    [pscustomobject]@{
        status = 'PASS'
        line_rate = $coverage.coverage.'line-rate'
        branch_rate = $coverage.coverage.'branch-rate'
        lines_covered = $coverage.coverage.'lines-covered'
        lines_valid = $coverage.coverage.'lines-valid'
    } | ConvertTo-Json | Set-Content -Encoding utf8 (Join-Path $output 'summary.json')
} finally { Pop-Location }
