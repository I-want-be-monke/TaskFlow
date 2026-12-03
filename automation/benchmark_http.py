"""Bounded, sequential HTTPS measurements; no application or infrastructure changes."""
import hashlib
import http.cookiejar
import json
import math
import ssl
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request


def loopback_url(value):
    parsed = urllib.parse.urlsplit(value)
    if (parsed.scheme != "https" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
            or parsed.username or parsed.password or parsed.path not in {"", "/"}
            or parsed.query or parsed.fragment or not parsed.port):
        raise ValueError("An HTTPS loopback origin with an explicit port is required")
    return value.rstrip("/")


def fingerprint(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def page_fingerprint(value):
    if (not isinstance(value, dict) or not isinstance(value.get("items"), list)
            or not value["items"] or type(value.get("totalCount")) is not int
            or value["totalCount"] < len(value["items"])):
        raise ValueError("A populated, valid paged business response is required")
    return fingerprint(value)


def statistics_ms(values):
    if not values or any(not math.isfinite(value) or value < 0 for value in values):
        raise ValueError("Finite nonnegative latency samples are required")
    ordered = sorted(values)
    return dict(samples=len(values), mean_ms=statistics.mean(values),
                median_ms=statistics.median(values), p95_ms=ordered[math.ceil(.95 * len(values)) - 1],
                min_ms=ordered[0], max_ms=ordered[-1])


def phase_order(round_number, scenario_number):
    return ("baseline", "current", "current", "baseline") if (round_number + scenario_number) % 2 == 0 else (
        "current", "baseline", "baseline", "current")


class Pacer:
    def __init__(self, rps, deadline, *, clock=time.monotonic, pause=time.sleep):
        if not .5 <= rps <= 1:
            raise ValueError("Use 0.5..1 request/second for this local comparison")
        self.interval, self.deadline = 1 / rps, deadline
        self.clock, self.pause, self.next_request = clock, pause, clock()

    def wait(self):
        now = self.clock()
        scheduled = max(now, self.next_request)
        if scheduled >= self.deadline:
            raise TimeoutError("The benchmark time budget expired")
        if scheduled > now:
            self.pause(scheduled - now)
        if self.clock() >= self.deadline:
            raise TimeoutError("The benchmark time budget expired")
        self.next_request = self.clock() + self.interval


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


class Client:
    def __init__(self, url, ca_file, timeout=10):
        self.url = loopback_url(url)
        self.timeout = timeout
        context = ssl.create_default_context(cafile=str(ca_file))
        self.cookies = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), NoRedirect(),
            urllib.request.HTTPSHandler(context=context), urllib.request.HTTPCookieProcessor(self.cookies))

    def json(self, path, *, payload=None, token=None, expected=200):
        parsed = urllib.parse.urlsplit(path)
        if parsed.scheme or parsed.netloc or not path.startswith("/") or path.startswith("//"):
            raise ValueError("Only relative API paths are allowed")
        headers = {"Accept": "application/json", "Cache-Control": "no-cache"}
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")
        if token:
            headers["X-XSRF-TOKEN"] = token
        request = urllib.request.Request(self.url + path, data=data, headers=headers)
        with self.opener.open(request, timeout=self.timeout) as response:
            if response.status != expected:
                raise RuntimeError("Unexpected HTTP status: " + str(response.status))
            body = response.read(2 * 1024 * 1024 + 1)
            if len(body) > 2 * 1024 * 1024:
                raise RuntimeError("The benchmark response size limit was exceeded")
            if response.headers.get_content_type() != "application/json":
                raise RuntimeError("Expected an API JSON response")
        return json.loads(body)

    def authenticate(self, username, password, *, register=False):
        token = self.json("/api/v1/auth/antiforgery")["requestToken"]
        return self.json("/api/v1/auth/" + ("register" if register else "login"),
                         payload=dict(userName=username, password=password), token=token,
                         expected=201 if register else 200)


def measure_page(client, path, expected_hash):
    started = time.perf_counter()
    value = client.json(path)
    elapsed = (time.perf_counter() - started) * 1000
    actual = page_fingerprint(value)
    if actual != expected_hash:
        raise RuntimeError("The business response changed; timings are not comparable")
    return elapsed


def run_comparison(clients, scenarios, *, rounds, samples, rps, capture_sql, record_sample,
                   deadline, warmup=4):
    if clients["baseline"].url == clients["current"].url:
        raise ValueError("Baseline and current must be separate deployments")
    if not 1 <= rounds <= 2 or not 6 <= samples <= 30 or not 1 <= warmup <= 12:
        raise ValueError("The comparison is limited to 1..2 rounds, 6..30 samples and 1..12 warmups")
    pacer = Pacer(rps, deadline)
    phases = []
    for scenario_number, (name, path) in enumerate(scenarios):
        pages = {}
        for target, client in clients.items():
            pacer.wait()
            pages[target] = client.json(path)
        hashes = {target: page_fingerprint(value) for target, value in pages.items()}
        if hashes["baseline"] != hashes["current"]:
            raise RuntimeError("Baseline/current fixtures differ: " + name)
        for round_number in range(rounds):
            for target in phase_order(round_number, scenario_number):
                client = clients[target]
                for _ in range(warmup):
                    pacer.wait()
                    measure_page(client, path, hashes[target])
                capture_sql(reset=True)
                phase_id = len(phases) + 1
                latencies = []
                for sample in range(samples):
                    pacer.wait()
                    try:
                        latency = measure_page(client, path, hashes[target])
                    except Exception as error:
                        record_sample(dict(phase=phase_id, scenario=name, target=target, sample=sample + 1,
                                           elapsed_ms="", status="FAIL", error=type(error).__name__))
                        raise
                    latencies.append(latency)
                    record_sample(dict(phase=phase_id, scenario=name, target=target, sample=sample + 1,
                                       elapsed_ms=latency, status="PASS", error=""))
                sql = capture_sql(reset=False)
                calls = sum(row["calls"] for row in sql)
                if calls <= 0:
                    raise RuntimeError("No actual application SQL observations were collected")
                phases.append(dict(phase=phase_id, scenario=name, path=path, target=target,
                                   round=round_number + 1, response_sha256=hashes[target],
                                   total_rows=pages[target]["totalCount"], latency=statistics_ms(latencies),
                                   sql_calls=calls, sql_calls_per_request=calls / samples, sql=sql))
    return phases
