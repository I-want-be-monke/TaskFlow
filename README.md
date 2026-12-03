# TaskFlow

Веб-приложение для управления проектами, задачами и тегами. REST API на ASP.NET Core, интерфейс на Blazor WebAssembly и PostgreSQL. Поддерживаются фильтрация, пагинация, архивирование проектов и защита от конкурентного редактирования.

## Возможности

- Регистрация и cookie-аутентификация, antiforgery-защита изменяющих запросов, ограничение частоты и размера запросов.
- Изоляция данных пользователей, валидация, согласованные Problem Details и числовые версии объектов.
- Отдельный процесс миграций, ограниченные роли БД, общие ключи Data Protection для нескольких реплик.
- Docker Compose и Kubernetes, liveness/readiness, HTTPS через frontend или Envoy Gateway.
- Структурированные логи, метрики, SLI, Grafana и уведомления через Alertmanager.
- Rolling Update, Blue/Green, Canary, A/B и Shadow routing.

## Требования

.NET SDK **10.0.402**, Docker Engine с Linux-контейнерами и Docker Compose. Для локальной автоматизации: PowerShell 7, Python 3.12 и Git с OpenSSL. Для Kubernetes: Minikube 1.39.0, Helm 4.3.1; сценарии выбирают Kubernetes/kubectl 1.37.0. Для проверки интерфейса нужен Microsoft Edge либо установленный Playwright Chromium.

## Быстрый запуск

Из корня репозитория:

```powershell
dotnet run --project tools/TaskFlow.DevCli -c Release -- doctor
dotnet run --project tools/TaskFlow.DevCli -c Release -- up
```

Команда `up` собирает frontend/API/migrator, создаёт PostgreSQL и применяет миграции. Секреты генерируются в игнорируемом локальном env-файле. Имена Compose-проекта, порт и подсеть по умолчанию зависят от расположения копии; URL выводится после запуска. Для локального HTTPS создаётся самоподписанный сертификат. Откройте показанный URL и зарегистрируйте пользователя.

```powershell
dotnet run --project tools/TaskFlow.DevCli -c Release -- status
dotnet run --project tools/TaskFlow.DevCli -c Release -- logs --tail 50
dotnet run --project tools/TaskFlow.DevCli -c Release -- down
```

`down` сохраняет данные. Параметр `--volumes` удаляет том этой копии приложения и предназначен для явного сброса её данных.

## Проверки

```powershell
pwsh -NoProfile -File automation/Regression.ps1 -Scope Local
dotnet run --project tools/TaskFlow.DevCli -c Release -- smoke
dotnet run --project tools/TaskFlow.DevCli -c Release -- edge-smoke
$env:TASKFLOW_E2E_CHANNEL = 'msedge'
dotnet run --project tools/TaskFlow.DevCli -c Release -- browser-e2e --skip-browser-install
```

`Local` выполняет проверки автоматизации, Release, .NET-тесты, аудит NuGet и статические проверки. Интеграционные тесты используют настоящий PostgreSQL через Testcontainers, поэтому Docker должен быть доступен. `smoke` проверяет HTTPS, аутентификацию, CRUD и сохранение данных/сессии после перезапуска API. Браузерный сценарий выполняет операции через интерфейс. Артефакты каждого запуска сохраняются отдельно и не добавляются в Git.

## Kubernetes и наблюдаемость

```powershell
pwsh -NoProfile -File automation/Monitoring.ps1 -Profile taskflow-monitoring
minikube -p taskflow-monitoring kubectl -- --context taskflow-monitoring -n taskflow port-forward svc/taskflow-frontend 18443:8443
```

Интерфейс: `https://localhost:18443`. Сценарий устанавливает API/frontend/PostgreSQL, VictoriaLogs/Vector, VictoriaMetrics/vmagent, postgres_exporter, vmalert, Alertmanager, приёмник уведомлений и Grafana. Повторная установка сохраняет Secret, PVC и ключи сессий.

Для Grafana откройте отдельный терминал:

```powershell
minikube -p taskflow-monitoring kubectl -- --context taskflow-monitoring -n monitoring port-forward svc/grafana 3000:80
```

Grafana: `http://localhost:3000`. Два дашборда подключаются через provisioning; доступны фильтры namespace/version/pod.

## Gateway и стратегии

```powershell
python -X utf8 automation/taskflow_gateway.py install --profile taskflow-gateway --cpus 4 --memory 4096
python -X utf8 automation/taskflow_gateway.py demo --profile taskflow-gateway --runs 6 --count 200
python -X utf8 kubernetes/strategies/demo.py all --profile taskflow-strategies-regression
```

Gateway распределяет запросы между v1/v2 с весами 90/10. Сценарий стратегий использует отдельный профиль. Тяжёлые проверки выполняйте последовательно. Полная регрессия со сбоями, алертами и стратегиями: `pwsh -NoProfile -File automation/Regression.ps1 -Scope Full -BalanceRuns 6`.

## Структура

| Каталог | Назначение |
|---|---|
| `src/` | Domain, Application, Contracts, Infrastructure, API, Client и DbMigrator |
| `tests/` | Модульные, архитектурные, CLI и PostgreSQL-интеграционные тесты |
| `tools/TaskFlow.DevCli/` | Жизненный цикл приложения, smoke, аудит, CI и сборка дистрибутива |
| `deploy/` | Конфигурация Nginx и начальная настройка ролей PostgreSQL |
| `kubernetes/` | Приложение, мониторинг, алерты, Grafana, Gateway и стратегии |
| `automation/` | Ограниченные по времени сценарии установки, диагностики и регрессии |

Подробнее: [архитектура](docs/architecture.md), [эксплуатация](docs/operations.md), [безопасность](docs/security.md), [изменения](CHANGELOG.md).
