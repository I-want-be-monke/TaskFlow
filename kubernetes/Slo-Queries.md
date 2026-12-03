# Запросы SLI в VictoriaMetrics

Откройте `http://127.0.0.1:8428/vmui/`, выберите график за последние 10–15 минут и шаг 15 секунд. Вставляйте запросы в поле Query по одному; для сопоставления добавьте постоянную линию `vector(0.995)`, `vector(0.95)` или `vector(0.99)` в соседний запрос. Доля 1 соответствует 100 %.

## Исходные индикаторы

```promql
probe_success{job="taskflow-http-probe"}
```

```promql
sum by (code) (rate(http_requests_received_total{app="taskflow-api"}[1m]))
```

```promql
sum by (le) (rate(http_request_duration_seconds_bucket{app="taskflow-api"}[1m]))
```

```promql
pg_up{app="taskflow-postgres"}
```

## Диагностическое окно 5 минут: SLI и пороги

Доступность API, SLO 0,995:

```promql
avg_over_time(((max(probe_success{job="taskflow-http-probe"}) or vector(0)) * (max(up{job="taskflow-http-probe"}) or vector(0)))[5m:15s])
```

Успешность HTTP, SLO 0,995:

```promql
1 - (sum(increase(http_requests_received_total{app="taskflow-api",code=~"5.."}[5m])) or vector(0)) / (sum(increase(http_requests_received_total{app="taskflow-api"}[5m])) > 0)
```

Быстрота HTTP, SLO 0,95:

```promql
sum(increase(http_request_duration_seconds_bucket{app="taskflow-api",le="0.512"}[5m])) / (sum(increase(http_request_duration_seconds_count{app="taskflow-api"}[5m])) > 0)
```

Доступность PostgreSQL, SLO 0,995:

```promql
avg_over_time(((max(pg_up{app="taskflow-postgres"}) or vector(0)) * (max(up{app="taskflow-postgres"}) or vector(0)))[5m:15s])
```

Общий SLA приложения 0,99 (API и БД одновременно):

```promql
avg_over_time(((max(probe_success{job="taskflow-http-probe"}) or vector(0)) * (max(up{job="taskflow-http-probe"}) or vector(0)) * (max(pg_up{app="taskflow-postgres"}) or vector(0)) * (max(up{app="taskflow-postgres"}) or vector(0)))[5m:15s])
```

## Основное окно 7 суток

Те же пять запросов с заменой `[5m:15s]` на `[7d:15s]` и `[5m]` на `[7d]`. Пороговые линии неизменны. До накопления полных 7 суток это лишь оценка доступной части окна. Когда запросов нет, обе HTTP-доли отображаются как пустой ряд. Сравнение знаменателя с нулём исключает деление на ноль; при исчезновении самой цели API `probe_success` подставляется как 0.

Ожидаемые демонстрационные изменения: `mode=slow` увеличивает bucket с `le="+Inf"`, но не bucket `le="0.512"`; `mode=fail` увеличивает ряд с `code="503"`; остановка API даёт `probe_success=0`. После восстановления `probe_success=1`, но среднее за 5 минут возвращается к 1 постепенно, по мере выхода плохих отсчётов из окна.

