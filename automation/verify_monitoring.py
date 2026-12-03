"""Verify live log, metric and Grafana data, plus the real browser CRUD flow."""
import argparse
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import socket
import ssl
import subprocess
import threading
import time
import urllib.parse
import urllib.request

from taskflow_gateway import Cluster, ROOT, PROJECT


def get_json(url):
    with urllib.request.urlopen(url, timeout=15) as response:
        return json.load(response)


@contextmanager
def forward(cluster, namespace, service, remote_port, output):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    log_path = output / f"forward-{service}.log"
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen([*cluster.kubectl, "-n", namespace, "port-forward",
                                    f"svc/{service}", f"{port}:{remote_port}"], stdout=log, stderr=log)
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f"Port-forward for {service} exited: {log_path.read_text()}")
                if "Forwarding from 127.0.0.1:" in log_path.read_text(encoding="utf-8"):
                    yield port
                    return
                time.sleep(.25)
            raise RuntimeError(f"Port-forward for {service} did not become ready")
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


@contextmanager
def live_traffic(url, output):
    """Keep real classic HTTP activity visible while the versioned APIs remain quiet."""
    stop = threading.Event()
    samples = []
    def work():
        while not stop.is_set():
            try:
                # This test-only TLS exception is restricted to the local generated certificate.
                with urllib.request.urlopen(url+"/api/v1/auth/antiforgery", context=ssl._create_unverified_context(), timeout=10) as response:
                    response.read()
                    samples.append(dict(utc=datetime.now(timezone.utc).isoformat(), status=response.status))
            except Exception as error:
                samples.append(dict(utc=datetime.now(timezone.utc).isoformat(), error=str(error)))
            stop.wait(2)
    worker=threading.Thread(target=work, daemon=True)
    worker.start()
    try:
        yield samples
    finally:
        stop.set()
        worker.join(timeout=12)
        (output/"real-http-traffic.json").write_text(json.dumps(samples,indent=2)+"\n",encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="taskflow-gateway-regression")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--browser", action="store_true")
    options = parser.parse_args()
    output = options.output or ROOT / "verification" / ("monitoring-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    output.mkdir(parents=True, exist_ok=True)
    cluster = Cluster(options.profile)
    results = []

    def save(name, data):
        (output / name).write_text(json.dumps(data, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")

    def check(name, action):
        try:
            detail = action()
            result = dict(check=name, status="PASS", detail=detail)
        except Exception as error:
            result = dict(check=name, status="FAIL", error=str(error))
        results.append(result)
        save("summary.json", results)
        print(json.dumps(result, ensure_ascii=False), flush=True)

    def require(condition, message):
        if not condition:
            raise RuntimeError(message)

    with ExitStack() as stack:
        services = [
            ("vm", "monitoring", "vm-single-victoria-metrics-single-server", 8428),
            ("agent", "monitoring", "vm-single-victoria-metrics-agent", 8429),
            ("logs", "taskflow", "victoria-logs", 9428),
            ("grafana", "monitoring", "grafana", 80),
            ("frontend", "taskflow", "taskflow-frontend", 8443),
            ("inbox", "taskflow", "taskflow-alert-receiver", 8080),
        ]
        ports = {key: stack.enter_context(forward(cluster, ns, name, port, output))
                 for key, ns, name, port in services}
        urls = {key: f"http://127.0.0.1:{port}" for key, port in ports.items()}
        urls["frontend"] = f"https://localhost:{ports['frontend']}"
        save("endpoints.json", urls)
        real_requests = stack.enter_context(live_traffic(urls["frontend"], output))

        def browser():
            settings = output / "browser-config.txt"
            settings.write_text(f"TASKFLOW_HTTPS_PORT={ports['frontend']}\n", encoding="utf-8")
            dashboard = json.loads((PROJECT / "kubernetes" / "grafana" / "dashboards" / "taskflow.json").read_text(encoding="utf-8-sig"))
            env = dict(os.environ, TASKFLOW_E2E_CHANNEL="msedge", TASKFLOW_E2E_EVIDENCE_DIR=str(output),
                       TASKFLOW_E2E_GRAFANA_URL=urls["grafana"]+"/d/"+dashboard["uid"]+"?from=now-15m&to=now&refresh=1h&kiosk",
                       TASKFLOW_E2E_ALERTS_URL=urls["inbox"])
            commands = [
                ["dotnet", "build", "tools/TaskFlow.DevCli", "-c", "Release", "--no-restore", "-m:1", "-nodeReuse:false"],
                ["dotnet", "run", "--project", "tools/TaskFlow.DevCli", "-c", "Release", "--no-build", "--", "browser-e2e", "--skip-browser-install", "--env-file", str(settings)],
            ]
            for index, command in enumerate(commands):
                with (output / f"browser-{index}.log").open("w", encoding="utf-8") as log:
                    result = subprocess.run(command, cwd=PROJECT, env=env, stdout=log, stderr=log, timeout=240)
                require(result.returncode == 0, f"Browser step {index} failed; see browser-{index}.log")
            return "Register/login, Project/Task/Tag CRUD, filtering, refresh, session and logout; screenshot saved"

        if options.browser:
            check("browser-crud", browser)

        def query(expression):
            data = get_json(urls["vm"] + "/api/v1/query?" + urllib.parse.urlencode({"query": expression}))
            require(data.get("status") == "success", str(data))
            return data["data"]["result"]

        # Wait for real events to pass both scraping and the storage query delay.
        # A successful browser click alone does not prove a metric is queryable yet.
        if options.browser:
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                tasks = query('sum(taskflow_tasks_created_total{app="taskflow-api"})')
                rates = query('sum(rate(http_request_duration_seconds_count{app="taskflow-api",endpoint!~"/health/.*|/metrics"}[1m]))')
                if tasks and float(tasks[0]["value"][1]) > 0 and rates and float(rates[0]["value"][1]) > 0:
                    break
                time.sleep(3)

        def targets():
            data = get_json(urls["agent"] + "/api/v1/targets")
            save("targets.json", data)
            active = data["data"]["activeTargets"]
            api = [t for t in active if t.get("labels", {}).get("app") == "taskflow-api"]
            require(len(api) >= 5, f"Expected base API plus four versioned pods, got {len(api)}")
            require(all(t.get("health") == "up" for t in active), "A vmagent target is unhealthy")
            require({t["labels"].get("version") for t in api} >= {"v1", "v2"}, "Missing version labels")
            return dict(active=len(active), api_pods=len(api), versions=sorted({t["labels"].get("version", "base") for t in api}))

        check("vmagent-targets", targets)

        for name, expression in {
            "postgres-up": 'pg_up{app="taskflow-postgres"}',
            "api-up": 'up{app="taskflow-api"}',
            "http-counters": 'http_requests_received_total{app="taskflow-api"}',
            "process-memory": 'process_working_set_bytes{app="taskflow-api"}',
            "dotnet-gc": 'dotnet_collection_count_total{app="taskflow-api"}',
            "business-projects": 'sum(taskflow_projects_created_total{app="taskflow-api"})',
            "business-tasks": 'sum(taskflow_tasks_created_total{app="taskflow-api"})',
        }.items():
            def metric(expression=expression, name=name):
                data = query(expression)
                save(f"metric-{name}.json", dict(query=expression, result=data))
                require(bool(data), f"Empty metric: {expression}")
                if name in ("postgres-up", "api-up"):
                    require(all(float(x["value"][1]) == 1 for x in data), f"Unhealthy {name}")
                if name.startswith("business-"):
                    require(float(data[0]["value"][1]) > 0, "Counter did not reflect real browser operations")
                return dict(series=len(data))
            check(name, metric)

        sli_queries = {
            "api-availability": 'avg_over_time(((max(probe_success{job="taskflow-http-probe"}) or vector(0)) * (max(up{job="taskflow-http-probe"}) or vector(0)))[5m:15s])',
            "http-success": '1-(sum(increase(http_requests_received_total{app="taskflow-api",namespace="taskflow",code=~"5.."}[5m])) or vector(0))/(sum(increase(http_requests_received_total{app="taskflow-api",namespace="taskflow"}[5m])) > 0)',
            "http-fast": 'sum(increase(http_request_duration_seconds_bucket{app="taskflow-api",namespace="taskflow",le="0.512"}[5m]))/(sum(increase(http_request_duration_seconds_count{app="taskflow-api",namespace="taskflow"}[5m])) > 0)',
            "postgres-availability": 'avg_over_time(((max(pg_up{app="taskflow-postgres"}) or vector(0)) * (max(up{app="taskflow-postgres"}) or vector(0)))[5m:15s])',
            "joint-sla": 'avg_over_time(((max(probe_success{job="taskflow-http-probe"}) or vector(0)) * (max(up{job="taskflow-http-probe"}) or vector(0)) * (max(pg_up{app="taskflow-postgres"}) or vector(0)) * (max(up{app="taskflow-postgres"}) or vector(0)))[5m:15s])',
        }
        for name, expression in sli_queries.items():
            def sli(name=name, expression=expression):
                data = query(expression)
                save("sli-"+name+".json", dict(query=expression, result=data))
                require(bool(data) and all(0 <= float(x["value"][1]) <= 1 for x in data), "SLI is empty or outside 0..1")
                return dict(value=float(data[0]["value"][1]))
            check("sli-"+name, sli)
        def absent_cases():
            # Initialize real non-health counters after fresh pod builds, then leave this namespace idle.
            seeded=[]
            for pod in cluster.get("pods", "-l", "app.kubernetes.io/name=taskflow-api")["items"]:
                name=pod["metadata"]["name"]
                status=cluster.kube("exec",name,"-c","api","--","curl","-s","-o","/dev/null","-w","%{http_code}","http://127.0.0.1:8080/api/v1/release")
                require(status=="200", "Could not seed a release counter in "+name)
                seeded.append(dict(pod=name,status=status))
            save("quiet-window-seed.json",seeded)
            empty_selector = 'http_requests_received_total{app="taskflow-api",namespace="taskflow-no-traffic-regression"}'
            no_traffic = "1-(sum(increase("+empty_selector+"[5m])) or vector(0))/(sum(increase("+empty_selector+"[5m])) > 0)"
            missing_probe = 'max(probe_success{job="taskflow-missing-probe-regression"}) or vector(0)'
            empty, missing = query(no_traffic), query(missing_probe)
            save("sli-absent-cases.json", dict(no_traffic_query=no_traffic,no_traffic_result=empty,missing_probe_query=missing_probe,missing_probe_result=missing))
            require(not empty and missing and float(missing[0]["value"][1]) == 0, "Missing-data semantics are incorrect")
            quiet = 'http_requests_received_total{app="taskflow-api",namespace="taskflow-gateway",endpoint!~"/health/.*|/metrics"}'
            quiet_errors = 'http_requests_received_total{app="taskflow-api",namespace="taskflow-gateway",endpoint!~"/health/.*|/metrics",code=~"5.."}'
            denominator = "sum(increase("+quiet+"[1m]))"
            percentage = "1-(sum(increase("+quiet_errors+"[1m])) or vector(0))/("+denominator+" > 0)"
            # Include the full idle window, scrape intervals and VictoriaMetrics query delay.
            deadline = time.monotonic()+180
            while time.monotonic()<deadline:
                raw, increase, ratio = query(quiet), query(denominator), query(percentage)
                if raw and increase and float(increase[0]["value"][1]) == 0 and not ratio:
                    save("sli-live-no-traffic.json",dict(counter_query=quiet,counter=raw,increase_query=denominator,increase=increase,percentage_query=percentage,percentage=ratio))
                    return "Live versioned APIs with unchanged business counters yield no HTTP percentage; missing availability probe yields zero"
                time.sleep(3)
            raise RuntimeError("A quiet one-minute business-traffic window was not observed on the live versioned APIs")
        check("sli-absent-data", absent_cases)

        def logs():
            expression = '_time:30m service.name:TaskFlow.Api | stats by (service.version) count() as logs'
            request = urllib.request.Request(urls["logs"] + "/select/logsql/query",
                                             data=urllib.parse.urlencode({"query": expression}).encode())
            with urllib.request.urlopen(request, timeout=20) as response:
                rows = [json.loads(line) for line in response.read().decode().splitlines() if line]
            save("logs-by-version.json", dict(query=expression, result=rows))
            require({row.get("service.version") for row in rows} >= {"v1", "v2"}, "Logs from both releases were not delivered")
            metadata_query = '_time:30m service.name:TaskFlow.Api | limit 5'
            request = urllib.request.Request(urls["logs"]+"/select/logsql/query",data=urllib.parse.urlencode({"query":metadata_query}).encode())
            with urllib.request.urlopen(request,timeout=20) as response:
                samples=[json.loads(line) for line in response.read().decode().splitlines() if line]
            save("logs-metadata.json",dict(query=metadata_query,result=samples))
            require(samples and all(row.get("kubernetes.pod_name") and row.get("kubernetes.pod_namespace") and row.get("schema_version") == "2" for row in samples), "Structured log metadata is missing")
            return rows

        check("victoria-logs-both-versions", logs)

        def dashboards():
            health = get_json(urls["grafana"] + "/api/health")
            require(health.get("database") == "ok", "Grafana database is unhealthy")
            discovered = get_json(urls["grafana"] + "/api/search?type=dash-db")
            save("grafana-dashboards.json", discovered)
            provisioned = {d["uid"] for d in discovered}
            all_queries = []
            for path in (PROJECT / "kubernetes" / "grafana" / "dashboards").glob("*.json"):
                dashboard = json.loads(path.read_text(encoding="utf-8-sig"))
                require(dashboard["uid"] in provisioned, f"Dashboard {path.name} was not provisioned")
                for panel in dashboard["panels"]:
                    for target in panel.get("targets", []):
                        expression = target.get("expr", "")
                        if not expression or target.get("hide"):
                            continue
                        replacements = {"$__rate_interval":"1m", "$__interval":"15s", "$__range":"10m",
                                        "${sla_window:raw}":"5m", "$namespace":".*", "$version":".*", "$pod":".*",
                                        "$instance":".*", "$datname":"taskflow", "$db":"taskflow"}
                        for key,value in replacements.items():
                            expression=expression.replace(key,value)
                        if "$" in expression:
                            all_queries.append(dict(dashboard=path.name,panel=panel.get("title"),status="NOT VERIFIED",query=expression,reason="unresolved dashboard variable"))
                            continue
                        try:
                            data=query(expression)
                            item = dict(dashboard=path.name,panel=panel.get("title"),status="PASS" if data else "FAIL",query=expression,series=len(data))
                            if not data and re.search(r">\s*0", expression):
                                underlying = query(re.sub(r">\s*0", "", expression))
                                if underlying:
                                    item.update(status="NOT APPLICABLE", reason="No positive activity matches this panel's filter; underlying metric exists", underlying_series=len(underlying))
                            all_queries.append(item)
                        except Exception as error:
                            all_queries.append(dict(dashboard=path.name,panel=panel.get("title"),status="FAIL",query=expression,error=str(error)))
            save("grafana-panel-queries.json", all_queries)
            bad=[item for item in all_queries if item["status"] not in ("PASS","NOT APPLICABLE")]
            require(not bad, f"{len(bad)}/{len(all_queries)} Grafana queries need attention; see grafana-panel-queries.json")
            return dict(dashboards=len(provisioned),queries=len(all_queries))

        check("grafana-provisioning-and-panels", dashboards)
        check("real-http-traffic", lambda: require(real_requests and all(x.get("status")==200 for x in real_requests), "Real monitoring traffic failed"))
    return int(any(r["status"] != "PASS" for r in results))


if __name__ == "__main__":
    raise SystemExit(main())
