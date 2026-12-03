[CmdletBinding()]
param(
    [string]$MinikubeProfile = 'minikube',
    [string]$Tag = 'metrics'
)

$ErrorActionPreference = 'Stop'
$RepositoryRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$Minikube = (Get-Command minikube -ErrorAction SilentlyContinue).Source
if (-not $Minikube) {
    $Minikube = Join-Path $env:ProgramFiles 'Kubernetes\Minikube\minikube.exe'
}

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw 'Docker CLI не найден.' }
if (-not (Test-Path -LiteralPath $Minikube)) { throw 'minikube не найден.' }

docker info | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw 'Docker Engine недоступен. Перезапустите Docker Desktop и дождитесь, пока команда docker info завершится без ошибки.'
}

& $Minikube -p $MinikubeProfile status | Out-Host
if ($LASTEXITCODE -ne 0) {
    throw "Профиль minikube '$MinikubeProfile' не запущен. Выполните: minikube start -p $MinikubeProfile --driver=docker"
}

Push-Location $RepositoryRoot
try {
    docker build --tag "taskflow-api:$Tag" --file src/TaskFlow.Api/Dockerfile .
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось собрать образ API.' }
    docker build --tag "taskflow-migrator:$Tag" --file src/TaskFlow.DbMigrator/Dockerfile .
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось собрать образ migrator.' }
    docker build --tag "taskflow-frontend:$Tag" --build-arg "TASKFLOW_RELEASE_ID=$Tag" --file src/TaskFlow.Client/Dockerfile .
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось собрать образ frontend.' }

    & $Minikube -p $MinikubeProfile image load "taskflow-api:$Tag"
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось загрузить образ API в minikube.' }
    & $Minikube -p $MinikubeProfile image load "taskflow-migrator:$Tag"
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось загрузить образ migrator в minikube.' }
    & $Minikube -p $MinikubeProfile image load "taskflow-frontend:$Tag"
    if ($LASTEXITCODE -ne 0) { throw 'Не удалось загрузить образ frontend в minikube.' }
    & $Minikube -p $MinikubeProfile image ls | Select-String 'taskflow-(api|migrator|frontend)'
}
finally {
    Pop-Location
}
