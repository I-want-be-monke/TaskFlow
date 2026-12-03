"""Validate complete comparison evidence and report raw-sample latency and observed SQL."""
import argparse
import csv
import json
import math
from pathlib import Path

from benchmark_http import loopback_url, statistics_ms


def aggregate(folder):
    result = json.loads((folder / "summary.json").read_text(encoding="utf-8-sig"))
    if result["status"] != "PASS" or result["cleanup"]["status"] != "PASS" or not result["cleanup"]["owned_api_processes_stopped"]:
        raise ValueError("The complete comparison and owned-resource cleanup must pass")
    if result["dataset_before"] != result["dataset_after"]:
        raise ValueError("Business data changed during the comparison")
    if result["source_sha256"]["baseline"] == result["source_sha256"]["current"]:
        raise ValueError("Identical sources are not a before/after comparison")
    urls = [loopback_url(result["deployments"][target]["url"]) for target in ("baseline", "current")]
    if urls[0] == urls[1]:
        raise ValueError("The deployment origins must differ")
    with (folder / "requests.csv").open(encoding="utf-8-sig", newline="") as file:
        rows = list(csv.DictReader(file))
    phases = result["phases"]
    expected_samples = len(phases) * result["samples_per_phase"]
    if len(phases) != 3 * result["rounds"] * 4 or len(rows) != expected_samples:
        raise ValueError("The required phases or raw request samples are incomplete")
    if [phase["phase"] for phase in phases] != list(range(1, len(phases) + 1)):
        raise ValueError("Phase IDs must be unique, complete and ordered")
    groups = {}
    for phase in phases:
        samples = [row for row in rows if int(row["phase"]) == phase["phase"]]
        if (len(samples) != result["samples_per_phase"] or any(row["status"] != "PASS" or row["error"]
                or row["target"] != phase["target"] or row["scenario"] != phase["scenario"] for row in samples)
                or [int(row["sample"]) for row in samples] != list(range(1, len(samples) + 1))):
            raise ValueError("A phase has missing, duplicated or failed request samples")
        raw = [float(row["elapsed_ms"]) for row in samples]
        actual = statistics_ms(raw)
        if any(not math.isclose(actual[key], phase["latency"][key], rel_tol=1e-10, abs_tol=1e-10) for key in actual):
            raise ValueError("Phase latency statistics do not match raw CSV")
        if phase["sql_calls"] != sum(row["calls"] for row in phase["sql"]) or not phase["sql_calls"]:
            raise ValueError("Actual SQL observations are missing or inconsistent")
        group = groups.setdefault(phase["scenario"], {})
        data = group.setdefault(phase["target"], dict(values=[], phases=[], response_sha256=phase["response_sha256"]))
        if data["response_sha256"] != phase["response_sha256"]:
            raise ValueError("A business response changed between phases")
        data["values"].extend(raw)
        data["phases"].append(phase)
    output = []
    for scenario, targets in groups.items():
        if set(targets) != {"baseline", "current"} or targets["baseline"]["response_sha256"] != targets["current"]["response_sha256"]:
            raise ValueError("The baseline/current datasets do not match")
        for target, data in targets.items():
            count = len(data["values"])
            if count != result["rounds"] * 2 * result["samples_per_phase"]:
                raise ValueError("The target measurements are unbalanced")
            sql = sum(p["sql_calls"] for p in data["phases"])
            selects = sum(row["calls"] for p in data["phases"] for row in p["sql"] if row["query"].lstrip().upper().startswith("SELECT"))
            output.append(dict(scenario=scenario, target=target, **statistics_ms(data["values"]),
                               sql_calls_per_request=sql / count, selects_per_request=selects / count))
    return result, dict(status="PASS", requests=len(rows), errors=0, measurements=output,
                        claims_speedup=False, dataset_unchanged=True)


def render(result, summary):
    rows = "\n".join(f"| {r['scenario']} | {r['target']} | {r['samples']} | {r['mean_ms']:.3f} | {r['median_ms']:.3f} | {r['p95_ms']:.3f} | {r['sql_calls_per_request']:.2f} | {r['selects_per_request']:.2f} |"
                     for r in summary["measurements"])
    pids = {row["pid"]: target for target, row in result["deployments"].items()}
    before = {row["Id"]: row for row in result["process_resources_before"]}
    resources = "\n".join(f"| {pids[row['Id']]} | {row['CPU']-before[row['Id']]['CPU']:.3f} | {before[row['Id']]['WorkingSet64']/1048576:.2f} | {row['WorkingSet64']/1048576:.2f} | {row['PeakWorkingSet64']/1048576:.2f} |"
                          for row in result["process_resources_after"])
    return f"""# Контролируемое сравнение API до и после рефакторинга

Результат: PASS — {summary['requests']} измеренных HTTPS-запросов, ошибок 0; данные не изменились. Это успешное выполнение диагностического эксперимента, а не утверждение об ускорении или production-нагрузке.

Исходник baseline скопирован из `{result['source_paths']['baseline']}`, текущий — из `{result['source_paths']['current']}`. Оригиналы не используются для сборки и проверены по SHA-256 до/после. API опубликованы Release одним SDK и исполняются одним .NET runtime; версии сохранены в summary.json. PID, URL и контрольная сумма каждой реально запущенной сборки сохранены в deployments.

Один отдельный PostgreSQL, 1 CPU/512 МиБ; 100 проектов, 1000 задач, 100 тегов, 1000 связей. Миграции baseline/current совпадают. Два API слушают только localhost по HTTPS с одним временным сертификатом; клиент проверяет сертификат и не использует перенаправления или внешние прокси. Системное хранилище сертификатов не меняется.

Запросы выполняются последовательно, не более {result['rps']} RPS на весь эксперимент. Для каждого endpoint применены ABBA/BAAB и четыре непротоколируемых в latency прогрева перед фазой. Измеряется полное клиентское время TLS-запроса, чтения и разбора JSON, с новым соединением на запрос. Каждая бизнес-страница непустая; полное содержимое baseline/current совпало по SHA-256. Изменение ответа или HTTP-ошибка останавливает эксперимент с FAIL, а частичный CSV сохраняется.

| Сценарий | Версия | n | Среднее, мс | Медиана, мс | p95, мс | SQL/HTTP | SELECT/HTTP |
|---|---|---|---|---|---|---|---|
{rows}

Mean/median/p95 пересчитаны из всех исходных строк requests.csv; p95 — nearest rank. Процентили фаз не усредняются. pg_stat_statements сбрасывается в выделенной БД после прогрева каждой фазы. SQL/HTTP включает DISCARD ALL при возврате соединений в пул; SELECT/HTTP показывает отдельно запросы чтения. Сопоставление tasks-25 и tasks-100 позволяет увидеть увеличение числа SQL-вызовов при росте страницы; вывод ограничен этими сценариями.

| API | CPU за эксперимент, с | RSS до, МиБ | RSS после, МиБ | Пиковый RSS процесса, МиБ |
|---|---|---|---|---|
{resources}

CPU включает измерения, прогревы и предварительные проверки, но не старт приложения/регистрацию. Пиковый RSS включает старт процесса. Фоновые процессы компьютера не отключались, размер выборки невелик; небольшая разница задержек не доказывает устойчивого улучшения. Это прямой API-контур на Windows, а не Gateway/Kubernetes или тест интерфейса.

Перед завершением сравнены все бизнес-таблицы, остановлены только два собственных API-процесса и удалён только контейнер с уникальной меткой владельца этого запуска. Постоянные тома не создаются; временные парольный env-файл и закрытый ключ удаляются. Существующие приложения, профили Minikube и данные не используются.

Доказательства: [summary.json](summary.json), [aggregate.json](aggregate.json), [requests.csv](requests.csv), [commands.json](commands.json); индивидуальные журналы SQL, сборок и ресурсов находятся рядом.
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    result, summary = aggregate(args.evidence)
    (args.evidence / "aggregate.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (args.evidence / "Отчёт.md").write_text(render(result, summary), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
