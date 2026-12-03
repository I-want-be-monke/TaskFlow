# Эксплуатация

## Локальный запуск

Основная точка входа — `dotnet run --project tools/TaskFlow.DevCli -c Release -- <command>`. Команда `help` показывает параметры. `doctor` проверяет SDK/Docker, `up` разворачивает Compose, `status` и `logs` помогают диагностике. `--env-file <path>` задаёт отдельный конфигурационный файл.

Секреты не нужно помещать в исходники. Для новой копии команда `up` генерирует их автоматически. При конфликте порта или сети измените соответствующие значения в своём env-файле и повторите запуск. Внутренние API/БД не публикуются напрямую в Compose.

Если Docker Desktop открыт, но `docker info` не отвечает успешно, сначала восстановите доступ к движку. Сценарии возвращают ненулевой код при сбое и имеют ограничения времени; повторный запуск сохраняет отдельные результаты.

## Наблюдаемость

| Компонент | Namespace | Service | Port-forward |
|---|---|---|---|
| Frontend | taskflow | taskflow-frontend | 18443:8443 |
| Grafana | monitoring | grafana | 3000:80 |
| VictoriaMetrics | monitoring | vm-single-victoria-metrics-single-server | 8428:8428 |
| vmagent | monitoring | vm-single-victoria-metrics-agent | 8429:8429 |
| VictoriaLogs | taskflow | victoria-logs | 9428:9428 |
| vmalert | taskflow | taskflow-vmalert-metrics | 8881:8880 |
| Alertmanager | taskflow | taskflow-alertmanager | 9093:9093 |
| Приёмник уведомлений | taskflow | taskflow-alert-receiver | 8096:8080 |

Для любой строки: `minikube -p taskflow-monitoring kubectl -- --context taskflow-monitoring -n <namespace> port-forward svc/<service> <ports>`. Оставляйте терминал работающим.

Правила контролируют долю HTTP 5xx >5%, долю запросов дольше 512 мс >5%, память >384 МиБ, Gen2 GC >0.5/с и доступность API; отдельное правило использует логи. Проверка реальных инцидентов: `pwsh -NoProfile -File automation/Monitoring.ps1 -Profile taskflow-monitoring -MonitoringOnly -RunAlerts`. Она временно включает специально защищённые диагностические маршруты, ждёт здорового исходного состояния и восстанавливает прежние параметры после проверки.

Формулы SLI находятся в `kubernetes/slo` и `kubernetes/Slo-Queries.md`. Расчёт SLI на неполном окне не подтверждает достижение длительного SLA. Отсутствие трафика не следует подменять успешными запросами.

## Развёртывание и восстановление

`automation/Monitoring.ps1` устанавливает обычное приложение и наблюдаемость. `automation/taskflow_gateway.py` устанавливает отдельный Gateway-режим. `kubernetes/strategies/demo.py --help` описывает сценарии Rolling, Blue/Green, Canary, A/B и Shadow. Namespace, метки владельца и выделенные профили ограничивают область контролируемых отказов.

При повторной установке сохраняйте Secret и PVC. Для паузы локального кластера используйте `minikube -p <profile> stop`; для возврата — `minikube -p <profile> start`. Перед удалением данных сделайте резервную копию. Сценарии регрессии намеренно перезапускают только выделенные тестовые окружения.

## Измерения и дистрибутив

`pwsh -NoProfile -File automation/Benchmark.ps1 -Baseline <source-path>` сравнивает два API при одинаковых данных и ограниченной нагрузке. Скрипт проверяет TLS, соответствие исходников и данных, сохраняет все отсчёты и учитывает SQL через pg_stat_statements. Для корректного вывода используйте полный CSV и одинаковые условия; локальная задержка не доказывает производительность production.

`dotnet run --project tools/TaskFlow.DevCli -c Release -- pack artifacts/TaskFlow.zip` создаёт дистрибутив без секретов и сборок. Дополнительный вариант с SHA-256 manifest: `python -X utf8 automation/package_verified.py --output artifacts/TaskFlow-verified.zip`.
