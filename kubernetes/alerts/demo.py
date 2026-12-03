"""Generate real HTTP/runtime incidents and verify the notification chain."""
import argparse
import concurrent.futures
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REQUIRED = {
    "TaskFlowHighHttp5xxRate", "TaskFlowHighLatency",
    "TaskFlowHighProcessMemory", "TaskFlowFrequentGen2Gc",
}


def get_json(url):
    with urllib.request.urlopen(url, timeout=12) as response:
        return json.load(response)


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


def wait_for_baseline(rules_url, output, *, timeout=360, interval=5, fetch=None, clock=None, pause=None):
    """Start controlled load only after all five healthy rules actually recover."""
    fetch = fetch or get_json
    clock = clock or time.monotonic
    pause = pause or time.sleep
    deadline = clock() + timeout
    snapshots = []
    while True:
        baseline = fetch(rules_url + "/api/v1/rules")
        rules = [r for g in baseline["data"]["groups"] for r in g["rules"]]
        if len(rules) != 5 or {r["name"] for r in rules} != REQUIRED | {"TaskFlowApiUnavailable"} or any(r["health"] != "ok" for r in rules):
            raise RuntimeError("Expected five healthy rules before the demonstration")
        states = {r["name"]: r["state"] for r in rules}
        snapshots.append({"utc": datetime.now(timezone.utc).isoformat(), "states": states})
        save(output / "baseline-transitions.json", snapshots)
        if all(r["state"] == "inactive" for r in rules):
            save(output / "rules-baseline.json", baseline)
            return baseline
        remaining = deadline - clock()
        if remaining <= 0:
            raise RuntimeError("All five rules did not recover before the baseline timeout: " + json.dumps(states))
        print("Waiting for a clean alert baseline: " + json.dumps(states), flush=True)
        pause(min(interval, remaining))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--api", default="http://127.0.0.1:8080")
    parser.add_argument("--rules", default="http://127.0.0.1:8881")
    parser.add_argument("--inbox", default="http://127.0.0.1:8096")
    parser.add_argument("--vm", default="http://127.0.0.1:8428")
    parser.add_argument("--evidence", default=str(Path(__file__).with_name("evidence")))
    parser.add_argument("--hold-seconds", type=int, default=70)
    parser.add_argument("--baseline-timeout", type=int, default=360)
    args = parser.parse_args()
    if not 1 <= args.baseline_timeout <= 600:
        parser.error("--baseline-timeout must be between 1 and 600 seconds")
    output = Path(args.evidence)
    output.mkdir(parents=True, exist_ok=True)
    wait_for_baseline(args.rules, output, timeout=args.baseline_timeout)
    started = datetime.now(timezone.utc).isoformat()
    save(output / "run-start.json", {"startedAt": started})
    stop = threading.Event()
    counts = {"ok": 0, "slow": 0, "fail": 0, "network_error": 0}
    lock = threading.Lock()

    def request(mode):
        try:
            with urllib.request.urlopen(args.api + "/internal/slo-demo?mode=" + mode, timeout=10) as r:
                status = r.status
        except urllib.error.HTTPError as error:
            status = error.code
            error.close()
        except (OSError, TimeoutError):
            with lock:
                counts["network_error"] += 1
            return
        expected = 503 if mode == "fail" else 200
        if status != expected:
            raise RuntimeError(f"Unexpected {mode} status {status}")
        with lock:
            counts[mode] += 1

    def worker(mode):
        while not stop.is_set():
            request(mode)
            stop.wait(0.25)

    # Warm all metric label sets before rate() evaluates the first increases.
    for mode in ("ok", "fail", "slow"):
        request(mode)
    with urllib.request.urlopen(args.api + "/metrics", timeout=12) as response:
        metrics = response.read().decode()
    for metric in ("process_working_set_bytes", "dotnet_collection_count_total", 'le="0.512"'):
        if metric not in metrics:
            raise RuntimeError("Missing real metric: " + metric)
    (output / "metrics-before.txt").write_text(metrics, encoding="utf-8")
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=10)
    futures = [pool.submit(worker, mode) for mode in ("fail", "slow", "slow", "slow", "ok")]

    def runtime_pressure():
        with urllib.request.urlopen(args.api + "/internal/alert-demo/runtime?seconds=300", timeout=330) as response:
            return json.load(response)

    runtime = pool.submit(runtime_pressure)
    transitions = []
    print("Generating real HTTP 503, delayed responses, RSS and Gen2 GC pressure.", flush=True)
    try:
        deadline = time.monotonic() + 250
        while time.monotonic() < deadline:
            for future in futures:
                if future.done():
                    future.result()
            if runtime.done():
                runtime.result()
            data = get_json(args.rules + "/api/v1/rules")
            all_rules = [r for g in data["data"]["groups"] for r in g["rules"]]
            states = {r["name"]: r["state"] for r in all_rules}
            transitions.append({"utc": datetime.now(timezone.utc).isoformat(), "states": states})
            save(output / "rule-transitions.json", transitions)
            messages = get_json(args.inbox + "/api/notifications")
            delivered = {a["labels"]["alertname"] for m in messages if m["receivedAt"] >= started
                         for a in m["payload"]["alerts"] if a["status"] == "firing"}
            print("states=" + json.dumps(states) + " delivered=" + str(len(REQUIRED & delivered)), flush=True)
            if REQUIRED <= delivered and all(states.get(name) == "firing" for name in REQUIRED):
                save(output / "rules-firing.json", data)
                save(output / "notifications-firing.json", messages)
                save(output / "http-load-counts.json", counts)
                for label, query in {
                    "rss": 'process_working_set_bytes{app="taskflow-api"}',
                    "gen2_rate": 'rate(dotnet_collection_count_total{app="taskflow-api",generation="2"}[2m])',
                    "http5xx_ratio": 'sum(rate(http_requests_received_total{app="taskflow-api",code=~"5.."}[2m])) / sum(rate(http_requests_received_total{app="taskflow-api"}[2m]))',
                    "slow_ratio": '1-sum(rate(http_request_duration_seconds_bucket{app="taskflow-api",le="0.512"}[2m]))/sum(rate(http_request_duration_seconds_count{app="taskflow-api"}[2m]))',
                }.items():
                    save(output / ("metric-" + label + ".json"), get_json(args.vm + "/api/v1/query?query=" + urllib.parse.quote(query)))
                print("READY_FOR_SCREENSHOTS: all four real alerts are FIRING and delivered.", flush=True)
                time.sleep(args.hold_seconds)
                break
            time.sleep(10)
        else:
            raise RuntimeError("Not all four alerts fired and were delivered before timeout")
    finally:
        stop.set()
        for future in futures:
            future.result()
        pool.shutdown(wait=True)
        if runtime.done():
            runtime.result()
        save(output / "http-load-counts.json", counts)
    print("LOAD_FINISHED: restart API with demo flags removed, then verify RESOLVED.", flush=True)


if __name__ == "__main__":
    main()
