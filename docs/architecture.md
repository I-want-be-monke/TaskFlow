# Архитектура TaskFlow

Blazor WebAssembly обращается к API через тот же HTTPS origin. Nginx завершает TLS и проксирует `/api`; API принимает Forwarded Headers только от настроенного доверенного прокси.

```mermaid
flowchart TD
  Browser["Blazor Client"] --> Proxy["HTTPS: Nginx или Envoy"]
  Proxy --> Api["API: несколько реплик"]
  Api --> Database["PostgreSQL"]
  Migrator["DbMigrator"] --> Database
```

Domain содержит сущности и ограничения. Application реализует сценарии через интерфейсы репозиториев и транзакций. Contracts задаёт транспортные модели и общие значения UI/API. Infrastructure реализует EF Core, Identity, PostgreSQL и JSON-логирование. API содержит HTTP-контракты, композицию middleware, обработку ошибок, health endpoints и защиту запросов.

Изменения задач используют общий порядок блокировок и проверки версий. Конкурентное редактирование возвращает конфликт; пользователь может обновить данные вместо скрытой перезаписи чужого изменения. Запросы списка используют общую проверку пагинации.

PostgreSQL хранит пользователей, проекты, задачи, теги и ключи Data Protection. Cookie-сессия не привязана к процессу API. Мигратор запускается отдельно и использует роль с правами изменения схемы; приложение получает ограниченную роль. Readiness проверяет БД, liveness — жизнеспособность процесса.

Kubernetes содержит отдельные режимы обычного приложения, Gateway v1/v2 и стратегий развёртывания. Они используют собственные namespace и базы. Gateway получает веса через HTTPRoute, а BackendTrafficPolicy исключает передачу запросов неготовым репликам при полном отказе БД.

Vector собирает логи в VictoriaLogs. vmagent собирает метрики API, PostgreSQL и HTTP-проб в VictoriaMetrics. vmalert вычисляет правила, Alertmanager группирует уведомления, приёмник сохраняет события. Grafana подключает метрики и два дашборда через provisioning. Параметры namespace/version/pod позволяют сравнивать реплики.
