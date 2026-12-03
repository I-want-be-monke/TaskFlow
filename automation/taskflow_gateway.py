"""Развёртывание и проверка двух версий TaskFlow в выделенном Minikube."""

import argparse
import base64
import contextlib
import csv
from datetime import datetime, timezone
from http.cookies import SimpleCookie
import http.client
import ipaddress
import json
import os
from pathlib import Path
import platform
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT
MANIFESTS = PROJECT / "kubernetes" / "gateway"
NAMESPACE = "taskflow-gateway"
ENVOY_NAMESPACE = "envoy-gateway-system"
KUBERNETES = "v1.37.0"
ENVOY = "v1.10.0"
VERSIONS = {"v1": 90, "v2": 10}
RELEASE_PATH = "/api/v1/release"
SELECTOR = (
    f"gateway.envoyproxy.io/owning-gateway-namespace={NAMESPACE},"
    "gateway.envoyproxy.io/owning-gateway-name=taskflow"
)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(*args, timeout=30, stdin=None, show=False, optional=False, cwd=ROOT, log=None):
    command = [str(arg) for arg in args]
    if show:
        print(f"> {Path(command[0]).name} {' '.join(command[1:])}", flush=True)
    result = subprocess.run(
        command, cwd=cwd, input=stdin, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )
    if log:
        log.write_text(result.stdout + result.stderr, encoding="utf-8")
    if show:
        print((result.stdout + result.stderr).rstrip(), flush=True)
    if result.returncode and not optional:
        description = f"{Path(command[0]).name} {command[1]}: код {result.returncode}"
        if stdin is not None:
            raise RuntimeError(description + ". Ошибка применения ресурса из stdin.")
        raise RuntimeError(description + "\n" + (result.stderr or result.stdout).strip())
    return result.stdout.strip() if result.returncode == 0 else None


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def wait_until(action, message, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = action()
        if result:
            return result
        time.sleep(1)
    raise RuntimeError(message)


class Cluster:
    def __init__(self, profile):
        self.profile = profile
        self.minikube = ["minikube", "-p", profile]
        arch = "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "amd64"
        data = Path(os.environ.get("MINIKUBE_HOME", Path.home()))
        cache = data if data.name == ".minikube" else data / ".minikube"
        client = cache / "cache" / "windows" / arch / KUBERNETES / "kubectl.exe"
        self.kubectl = (
            [str(client)] if client.is_file() else self.minikube + ["kubectl", "--"]
        ) + ["--context", profile]

    def kube(self, *args, namespace=NAMESPACE, **kwargs):
        prefix = self.kubectl + (["-n", namespace] if namespace else [])
        return run(*prefix, *args, **kwargs)

    def get(self, *args, namespace=NAMESPACE):
        return json.loads(self.kube("get", *args, "-o", "json", namespace=namespace))

    def apply(self, name):
        return self.kube("apply", "-f", MANIFESTS / name, show=True)

    def rollout(self, resource, namespace=NAMESPACE):
        self.kube("rollout", "status", resource, "--timeout=210s",
                  namespace=namespace, timeout=225, show=True)

    def wait(self, condition, resource, namespace=NAMESPACE, seconds=120):
        self.kube("wait", f"--for=condition={condition}", resource,
                  f"--timeout={seconds}s", namespace=namespace, timeout=seconds + 15, show=True)

    def verify_owner(self):
        self.kube("get", f"namespace/{NAMESPACE}", namespace=None)
        owner = self.get(f"namespace/{NAMESPACE}", namespace=None)
        require(owner["metadata"].get("labels", {}).get("app.kubernetes.io/part-of") == NAMESPACE,
                "В выбранном профиле отсутствует метка стенда gateway.")


def openssl_path():
    git = shutil.which("git")
    candidate = Path(git).resolve().parent.parent / "usr" / "bin" / "openssl.exe" if git else None
    binary = str(candidate) if candidate and candidate.is_file() else shutil.which("openssl")
    require(binary, "Установите OpenSSL или Git for Windows с OpenSSL.")
    return binary


def create_secret(cluster, name, kind, values):
    if cluster.kube("get", f"secret/{name}", "-o", "name", "--ignore-not-found"):
        return
    secret = {"apiVersion": "v1", "kind": "Secret", "type": kind,
              "metadata": {"name": name, "namespace": NAMESPACE}, "stringData": values()}
    cluster.kube("create", "-f", "-", stdin=json.dumps(secret))
    print(f"Создан Secret {name}", flush=True)


def setup_secrets(cluster, openssl):
    def database():
        passwords = {key: secrets.token_hex(24) for key in
                     ("postgres-superuser-password", "app-db-password", "migrator-db-password")}
        for role in ("app", "migrator"):
            passwords[f"{role}-connection"] = (
                f"Host=taskflow-postgres;Port=5432;Database=taskflow;"
                f"Username=taskflow_{role};Password={passwords[role + '-db-password']};SSL Mode=Disable"
            )
        return passwords

    def certificate():
        with tempfile.TemporaryDirectory(prefix="taskflow-tls-") as temp:
            key = Path(temp) / "tls.key"
            cert = Path(temp) / "tls.crt"
            config = Path(temp) / "openssl.cnf"
            config.write_text(
                "[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=server\n"
                "[dn]\nCN=localhost\n"
                "[server]\nsubjectAltName=DNS:localhost\nbasicConstraints=critical,CA:TRUE\n"
                "keyUsage=critical,digitalSignature,keyEncipherment,keyCertSign\n"
                "extendedKeyUsage=serverAuth\n",
                encoding="ascii",
            )
            run(openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "365",
                "-config", config, "-keyout", key, "-out", cert)
            return {"tls.key": key.read_text(encoding="ascii"), "tls.crt": cert.read_text(encoding="ascii")}

    create_secret(cluster, "taskflow-db-credentials", "Opaque", database)
    create_secret(cluster, "taskflow-local-tls", "kubernetes.io/tls", certificate)


def apply_config(cluster):
    nodes = cluster.get("nodes", namespace=None)["items"]
    networks = sorted({cidr for node in nodes
                       for cidr in node["spec"].get("podCIDRs", [])
                       if ipaddress.ip_network(cidr).version == 4})
    require(networks, "У узла Minikube отсутствует IPv4 Pod CIDR.")
    cfg = {"apiVersion": "v1", "kind": "ConfigMap",
           "metadata": {"name": "taskflow-proxy-network", "namespace": NAMESPACE},
           "data": {f"Proxy__KnownNetworks__{i}": cidr for i, cidr in enumerate(networks)}}
    cluster.kube("apply", "-f", "-", stdin=json.dumps(cfg))
    print("Сети подов для Forwarded Headers:", ", ".join(networks), flush=True)
    postgres = PROJECT / "deploy" / "postgres"
    init = {"apiVersion": "v1", "kind": "ConfigMap",
            "metadata": {"name": "taskflow-postgres-init", "namespace": NAMESPACE},
            "data": {
                "10-create-roles.sh": (postgres / "docker-entrypoint-initdb.d/10-create-roles.sh")
                    .read_text(encoding="utf-8"),
                "20-least-privilege.sql": (postgres / "least-privilege.sql").read_text(encoding="utf-8"),
            }}
    cluster.kube("apply", "-f", "-", stdin=json.dumps(init))


def build_images(cluster, evidence):
    def loaded_id(tag):
        output = run(*cluster.minikube, "ssh", "--",
                     f"sudo crictl inspecti docker.io/library/{tag}", optional=True, timeout=20)
        return json.loads(output)["status"]["id"] if output else None

    retryable = ("tls handshake timeout", "connection reset by peer", "i/o timeout",
                 "temporary failure in name resolution", "502 bad gateway", "503 service unavailable")
    images = []
    for release in (*VERSIONS, "migrator"):
        is_api = release in VERSIONS
        tag = f"taskflow-api:gateway-{release}" if is_api else "taskflow-migrator:gateway"
        project = "TaskFlow.Api" if is_api else "TaskFlow.DbMigrator"
        options = ["--build-arg", f"TASKFLOW_RELEASE={release}"] if is_api else []
        for attempt in range(1, 4):
            try:
                run("docker", "build", "--progress", "plain", "-f", f"src/{project}/Dockerfile",
                    "-t", tag, *options, ".", cwd=PROJECT, timeout=900, show=True,
                    log=evidence / f"image-{release}-{attempt}.log")
                break
            except RuntimeError as error:
                if attempt == 3 or not any(reason in str(error).lower() for reason in retryable):
                    raise
                print(f"Временная сетевая ошибка при сборке {tag}. Попытка {attempt + 1}/3.", flush=True)
                time.sleep(3 * attempt)
        image_id = run("docker", "image", "inspect", "--format", "{{.Id}}", tag)
        transferred = loaded_id(tag) != image_id
        if transferred:
            run(*cluster.minikube, "image", "load", tag, "--overwrite=true", timeout=300, show=True)
            require(loaded_id(tag) == image_id, f"Образ {tag} в Minikube отличается от сборки.")
        else:
            print(f"В Minikube уже загружен {tag} с ID {image_id}.", flush=True)
        images.append({"tag": tag, "id": image_id, "transferred": transferred})
    write_json(evidence / "images.json", images)


def seed_keys(cluster):
    def count():
        return int(cluster.kube(
            "exec", "statefulset/taskflow-postgres", "-c", "postgres", "--",
            "psql", "-qAt", "-v", "ON_ERROR_STOP=1", "-U", "taskflow_bootstrap",
            "-d", "taskflow", "-c", "SELECT count(*) FROM data_protection_keys;",
        ))

    if not count():
        first = json.loads(cluster.kube(
            "create", "--dry-run=client", "-f", MANIFESTS / "deployment-v1.yaml", "-o", "json",
        ))
        first["spec"]["replicas"] = 1
        cluster.kube("apply", "-f", "-", stdin=json.dumps(first))
        cluster.rollout("deployment/taskflow-v1")
        wait_until(count, "Первая реплика не создала ключи Data Protection.", 30)
    print("В PostgreSQL доступен общий набор ключей Data Protection.", flush=True)


def install(cluster, args, evidence):
    for dependency in ("docker", "minikube", "helm"):
        require(shutil.which(dependency), f"{dependency} отсутствует в PATH.")
    binary = openssl_path()
    daemon = run("docker", "info", "--format", "{{.OSType}}")
    require(daemon == "linux", "Для стенда нужен запущенный Docker Desktop в режиме Linux.")
    run("docker", "version", "--format", "client {{.Client.Version}}, server {{.Server.Version}}", show=True)
    run("helm", "version", "--short", show=True)
    run("minikube", "version", show=True)
    run(binary, "version", show=True)
    if run(*cluster.minikube, "status", optional=True) is None:
        run(*cluster.minikube, "start", "--driver=docker", "--container-runtime=containerd",
            f"--kubernetes-version={KUBERNETES}", f"--cpus={args.cpus}", f"--memory={args.memory}",
            "--keep-context", "--wait-timeout=360s", timeout=600, show=True)
    cluster = Cluster(cluster.profile)
    versions = json.loads(cluster.kube("version", "-o", "json", namespace=None))
    write_json(evidence / "kubernetes-versions.json", versions)
    require(versions["serverVersion"]["gitVersion"] == KUBERNETES,
            f"Для выделенного профиля требуется Kubernetes {KUBERNETES}.")
    require(abs(int(versions["clientVersion"]["minor"]) - int(versions["serverVersion"]["minor"])) <= 1,
            "Клиент kubectl несовместим с API-сервером.")
    cluster.apply("namespace.yaml")
    cluster.verify_owner()
    run("helm", "upgrade", "--install", "taskflow-envoy", "oci://docker.io/envoyproxy/gateway-helm",
        "--version", ENVOY, "-n", ENVOY_NAMESPACE, "--create-namespace",
        "--kube-context", cluster.profile, "--wait", "--timeout", "300s", timeout=370,
        show=True, log=evidence / "helm.log")
    cluster.rollout("deployment/envoy-gateway", ENVOY_NAMESPACE)
    api = cluster.get("crd", "httproutes.gateway.networking.k8s.io", namespace=None)
    require(api["metadata"]["annotations"]["gateway.networking.k8s.io/bundle-version"] == "v1.6.1"
            and any(v["name"] == "v1" and v["served"] for v in api["spec"]["versions"]),
            "Ожидался Gateway API v1.6.1 с доступным HTTPRoute v1.")
    setup_secrets(cluster, binary)
    apply_config(cluster)
    cluster.kube("apply", "--dry-run=server", "-k", MANIFESTS,
                 show=True, timeout=90, log=evidence / "server-dry-run.log")
    cluster.apply("app-config.yaml")
    build_images(cluster, evidence)
    cluster.apply("postgres.yaml")
    cluster.rollout("statefulset/taskflow-postgres")
    cluster.kube("delete", "job/taskflow-migrator", "--ignore-not-found", "--timeout=45s",
                 timeout=60, show=True)
    cluster.apply("migrator.yaml")
    try:
        cluster.wait("Complete", "job/taskflow-migrator", seconds=185)
    finally:
        output = cluster.kube("logs", "job/taskflow-migrator", "-c", "migrator", optional=True)
        if output is not None:
            (evidence / "migration.log").write_text(output + "\n", encoding="utf-8")
    existing = {version for version in VERSIONS if cluster.kube(
        "get", f"deployment/taskflow-{version}", "-o", "name", "--ignore-not-found",
    )}
    seed_keys(cluster)
    for version in VERSIONS:
        cluster.apply(f"service-{version}.yaml")
        cluster.apply(f"deployment-{version}.yaml")
    for version in VERSIONS:
        resource = f"deployment/taskflow-{version}"
        if version in existing:
            cluster.kube("rollout", "restart", resource, show=True)
        cluster.rollout(resource)
    cluster.apply("gateway.yaml")
    cluster.apply("httproute.yaml")
    cluster.apply("backend-traffic-policy.yaml")
    proxy_name = verify_route(cluster, evidence)
    with forward(cluster, proxy_name, args.port, evidence) as client:
        release = wait_release(client)
        print(f"Gateway отвечает: HTTP {release.status} / {release.version} / {release.pod}", flush=True)


def current_condition(resource, conditions, kind):
    generation = resource["metadata"]["generation"]
    return any(item["type"] == kind and item["status"] == "True"
               and item.get("observedGeneration") == generation for item in conditions)


def verify_route(cluster, evidence):
    cluster.verify_owner()
    cluster.wait("Accepted", "gatewayclass/taskflow-gateway", namespace=None)
    cluster.wait("Programmed", "gateway/taskflow")

    def route_state():
        route = cluster.get("httproute/taskflow")
        for parent in route.get("status", {}).get("parents", []):
            if (parent["parentRef"]["name"] == "taskflow"
                    and parent.get("controllerName") == "gateway.envoyproxy.io/gatewayclass-controller"
                    and all(current_condition(route, parent["conditions"], kind)
                            for kind in ("Accepted", "ResolvedRefs"))):
                return route
        return None

    route = wait_until(route_state, "HTTPRoute не получил актуальные Accepted и ResolvedRefs.", 90)
    refs = route["spec"]["rules"][0]["backendRefs"]
    require({ref["name"]: (ref["port"], ref["weight"]) for ref in refs}
            == {f"taskflow-{version}": (8080, weight) for version, weight in VERSIONS.items()}
            and len(route["spec"]["rules"]) == 1 and len(refs) == 2,
            "Маршрут не соответствует требованиям gateway.")
    write_json(evidence / "httproute.json", route)
    def policy_state():
        policy = cluster.get("backendtrafficpolicy/taskflow-readiness")
        require(policy["spec"].get("healthCheck",{}).get("panicThreshold")==0,
                "Gateway must honour readiness when all API endpoints are unhealthy.")
        for ancestor in policy.get("status",{}).get("ancestors",[]):
            if ancestor.get("controllerName")=="gateway.envoyproxy.io/gatewayclass-controller" and current_condition(policy,ancestor.get("conditions",[]),"Accepted"):
                return policy
        return None
    policy=wait_until(policy_state,"BackendTrafficPolicy did not receive current Accepted status.",90)
    write_json(evidence / "backend-traffic-policy.json",policy)
    gateway = cluster.get("gateway/taskflow")
    gateway_class = cluster.get("gatewayclass/taskflow-gateway", namespace=None)
    require(current_condition(gateway_class, gateway_class["status"]["conditions"], "Accepted"),
            "GatewayClass не получил актуальный статус Accepted.")
    require(all(current_condition(gateway, gateway["status"]["conditions"], kind)
                for kind in ("Accepted", "Programmed")), "У Gateway устаревшие или неполные статусы.")
    write_json(evidence / "gateway.json", gateway)
    write_json(evidence / "gatewayclass.json", gateway_class)

    all_targets = set()
    for version in VERSIONS:
        name = f"taskflow-{version}"
        selector = {"app.kubernetes.io/name": "taskflow-api", "app.kubernetes.io/version": version}
        svc = cluster.get(f"service/{name}")
        dep = cluster.get(f"deployment/{name}")
        require(svc["spec"]["type"] == "ClusterIP" and svc["spec"]["clusterIP"] != "None"
                and svc["spec"]["selector"] == selector
                and dep["spec"]["selector"]["matchLabels"] == selector,
                f"{name}: проверьте тип Service и селекторы.")
        def ready_targets():
            deployment=cluster.get(f"deployment/{name}")
            slices=cluster.get("endpointslices","-l",f"kubernetes.io/service-name={name}")
            expected=cluster.get("pods","-l",",".join(f"{k}={v}" for k,v in selector.items()))
            pods={p["metadata"]["name"] for p in expected["items"] if not p["metadata"].get("deletionTimestamp") and any(c.get("type")=="Ready" and c.get("status")=="True" for c in p.get("status",{}).get("conditions",[]))}
            ready={e["targetRef"]["name"] for item in slices["items"] for e in (item.get("endpoints") or []) if e.get("conditions",{}).get("ready")}
            if deployment.get("status",{}).get("availableReplicas",0)>=2 and len(ready)>=2 and ready<=pods and not(ready&all_targets):
                return slices,ready
            return None
        slices,ready=wait_until(ready_targets,f"{name}: two ready pods and matching EndpointSlices did not recover.",180)
        all_targets.update(ready)
        write_json(evidence / f"endpoints-{version}.json", slices)
        print(f"{name} / ClusterIP / {version} / готовые поды: {', '.join(sorted(ready))}", flush=True)

    proxies = cluster.get("service", "-l", SELECTOR, namespace=ENVOY_NAMESPACE)["items"]
    require(len(proxies) == 1, "Ожидался один Service прокси данного Gateway.")
    deployments = cluster.get("deploy", "-l", SELECTOR, namespace=ENVOY_NAMESPACE)["items"]
    require(len(deployments) == 1, "Ожидался один Deployment прокси данного Gateway.")
    cluster.rollout("deployment/" + deployments[0]["metadata"]["name"], ENVOY_NAMESPACE)
    return proxies[0]["metadata"]["name"]


class Response:
    def __init__(self, raw, payload):
        self.status = raw.status
        self.version = raw.getheader("X-TaskFlow-Version")
        self.pod = raw.getheader("X-TaskFlow-Pod")
        self.headers = raw.getheaders()
        self.payload = payload

    def json(self):
        return json.loads(self.payload)

    def known_release(self):
        if self.status != 200 or self.version not in VERSIONS or not self.pod:
            return False
        try:
            body = self.json()
        except (ValueError, UnicodeError):
            return False
        return (isinstance(body, dict) and body.get("version") == self.version
                and body.get("pod") == self.pod
                and (("capabilities" in body) == (self.version == "v2")))


class Client:
    def __init__(self, port, certificate):
        self.port = port
        self.tls = ssl.create_default_context(cafile=str(certificate))

    def request(self, path, method="GET", data=None, headers=None, timeout=4):
        connection = http.client.HTTPSConnection("localhost", self.port, context=self.tls, timeout=timeout)
        request_headers = {"Host": "localhost", "Connection": "close", "Cache-Control": "no-cache"}
        request_headers.update(headers or {})
        payload = None
        if data is not None:
            request_headers["Content-Type"] = "application/json"
            payload = json.dumps(data)
        try:
            connection.request(method, path, body=payload, headers=request_headers)
            with connection.getresponse() as raw:
                return Response(raw, raw.read())
        finally:
            connection.close()


@contextlib.contextmanager
def forward(cluster, proxy_name, port, evidence):
    certificate = cluster.kube("get", "secret/taskflow-local-tls", "-o", r"jsonpath={.data.tls\.crt}")
    with tempfile.TemporaryDirectory(prefix="taskflow-port-") as temp:
        certfile = Path(temp) / "localhost.crt"
        certfile.write_bytes(base64.b64decode(certificate, validate=True))
        output = evidence / "port-forward.log"
        args = cluster.kubectl + [
            "-n", ENVOY_NAMESPACE, "port-forward", "--address", "127.0.0.1",
            f"svc/{proxy_name}", f"{port}:443",
        ]
        with output.open("w", encoding="utf-8") as file:
            # kubectl may be started through minikube. A matching cached kubectl avoids a child wrapper.
            flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
            proc = subprocess.Popen(args, cwd=ROOT, stdout=file, stderr=subprocess.STDOUT,
                                    creationflags=flags, stdin=subprocess.DEVNULL)
            try:
                def listening():
                    state = output.read_text(encoding="utf-8", errors="replace")
                    require(proc.poll() is None, "port-forward завершился:\n" + state)
                    return f"Forwarding from 127.0.0.1:{port}" in state
                wait_until(listening, "port-forward не открыл порт за 30 секунд.", 30)
                yield Client(port, certfile)
            finally:
                if proc.poll() is None:
                    if os.name == "nt" and len(cluster.kubectl) > 3:
                        run("taskkill", "/PID", proc.pid, "/T", "/F", optional=True)
                    else:
                        proc.terminate()
                    proc.wait(timeout=10)


def wait_release(client):
    def call():
        try:
            response = client.request(RELEASE_PATH)
            return response if response.known_release() else None
        except (OSError, http.client.HTTPException):
            return None
    return wait_until(call, "Gateway не вернул проверяемый ответ за 30 секунд.", 30)


def measure(client, count, folder):
    folder.mkdir()
    print(f"Прогон: {folder.name} / https://localhost:{client.port}{RELEASE_PATH}", flush=True)
    started_at = datetime.now(timezone.utc)
    before = time.perf_counter()
    fields = ("number", "time_utc", "status", "version", "pod", "result", "elapsed_ms",
              "cache_control", "response", "error")
    counts = dict.fromkeys((*VERSIONS, "http_error", "timeout", "transport_error", "unknown"), 0)
    with (folder / "requests.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for number in range(1, count + 1):
            start = time.perf_counter()
            row = {"number": number, "time_utc": datetime.now(timezone.utc).isoformat()}
            try:
                response = client.request(RELEASE_PATH)
                row.update(status=response.status, version=response.version, pod=response.pod,
                           response=response.payload.decode("utf-8", errors="replace"),
                           cache_control=dict((k.lower(), v) for k, v in response.headers).get("cache-control"))
                if response.known_release():
                    state = response.version
                elif response.status != 200:
                    state = "http_error"
                else:
                    state = "unknown"
            except TimeoutError as error:
                state = "timeout"
                row["error"] = str(error)
            except (OSError, http.client.HTTPException) as error:
                state = "transport_error"
                row["error"] = str(error)
            counts[state] += 1
            row.update(result=state, elapsed_ms=round((time.perf_counter() - start) * 1000, 2))
            writer.writerow(row)
            stream.flush()
    elapsed = round(time.perf_counter() - before, 3)
    results = {
        version: {"weight": weight, "expected": count * weight / 100, "count": counts[version],
                  "percent": round(100 * counts[version] / count, 2),
                  "delta_pp": round(100 * counts[version] / count - weight, 2)}
        for version, weight in VERSIONS.items()
    }
    errors = {key: value for key, value in counts.items() if key not in VERSIONS}
    summary = {
        "url": f"https://localhost:{client.port}{RELEASE_PATH}", "started_utc": started_at.isoformat(),
        "finished_utc": datetime.now(timezone.utc).isoformat(), "duration_seconds": elapsed,
        "total": count, "versions": results, "errors": errors,
    }
    write_json(folder / "summary.json", summary)
    lines = [
        f"$ GET {summary['url']}  x {count}",
        f"Начало (UTC): {summary['started_utc']}",
        f"Длительность: {elapsed:.3f} с",
        "",
        "Версия | Вес   | Ожидалось | Ответов | Доля   | Отклонение, п.п.",
        "-------+-------+-----------+---------+--------+-----------------",
    ]
    for version, value in results.items():
        lines.append(f"{version:<6} | {value['weight']:>3}%  | {value['expected']:>9.0f} | "
                     f"{value['count']:>7} | {value['percent']:>5.1f}% | {value['delta_pp']:+.1f}")
    lines += ["", f"HTTP-ошибки: {errors['http_error']} | тайм-ауты: {errors['timeout']} | "
              f"ошибки транспорта: {errors['transport_error']} | неизвестные: {errors['unknown']}"]
    table = "\n".join(lines)
    (folder / "summary.txt").write_text(table + "\n", encoding="utf-8")
    print(table, flush=True)
    return not any(errors.values()) and all(counts[version] > 0 for version in VERSIONS)


def smoke(client, evidence):
    cookies = SimpleCookie()
    lines = []
    def call(path, status, method="GET", data=None, token=None):
        headers = {"Cookie": "; ".join(f"{key}={item.value}" for key, item in cookies.items())}
        if token:
            headers["X-XSRF-TOKEN"] = token
        response = client.request("/api/v1/" + path, method, data, headers)
        line = f"{method} /api/v1/{path} -> HTTP {response.status} / {response.version} / {response.pod}"
        print(line, flush=True)
        lines.append(line)
        (evidence / "shared-state.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
        require(response.status == status and (status == 401 or response.version in VERSIONS),
                f"Проверка состояния: ожидался HTTP {status}: {line}")
        for name, value in response.headers:
            if name.lower() == "set-cookie":
                cookies.load(value)
        return response

    call("projects", 401)
    token = call("auth/antiforgery", 200).json()["requestToken"]
    user = "gateway-" + uuid4().hex[:16]
    call("auth/register", 201, "POST", {"userName": user, "password": "Aa7!" + secrets.token_hex(16)}, token)
    token = call("auth/antiforgery", 200).json()["requestToken"]
    title = "gateway shared state " + uuid4().hex[:8]
    project = call("projects", 201, "POST", {"name": title, "description": "Gateway smoke test"}, token)
    created = project.json()
    item_path = "projects/" + created["id"]
    title += " updated"
    updated = call(item_path, 200, "PUT",
                   {"name": title, "description": "Gateway smoke test", "version": created["version"]},
                   token).json()
    seen = {"v1": set(), "v2": set()}
    for _ in range(70):
        reply = call(item_path, 200)
        item = reply.json()
        require(item["id"] == created["id"] and item["name"] == title
                and item["version"] == updated["version"], "Проект различается между подами.")
        seen[reply.version].add(reply.pod)
        if len(seen["v1"]) >= 2 and seen["v2"]:
            break
    require(len(seen["v1"]) >= 2 and seen["v2"], "Одна сессия не наблюдалась на двух подах v1 и поде v2.")
    call(f"{item_path}?version={updated['version']}", 204, "DELETE", token=token)
    call(item_path, 404)
    write_json(evidence / "shared-state.json", {"authenticated_reads": {v: sorted(p) for v, p in seen.items()},
                                               "created_project": created["id"], "deleted": True})


def snapshot(cluster, evidence):
    commands = [
        ("minikube", (*cluster.minikube, "status")),
        ("workloads", (*cluster.kubectl, "-n", NAMESPACE, "get", "deploy,pods,svc,endpointslices,pvc")),
        ("gateway", (*cluster.kubectl, "-n", NAMESPACE, "get", "gatewayclass,gateway,httproute")),
        ("controller", (*cluster.kubectl, "-n", ENVOY_NAMESPACE, "logs", "deployment/envoy-gateway", "--tail=120")),
    ]
    for label, command in commands:
        run(*command, show=label != "controller", log=evidence / f"{label}.log")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "demo", "test", "stop"))
    parser.add_argument("--profile", default=NAMESPACE)
    parser.add_argument("--port", type=int, default=18889, choices=range(1024, 65536), metavar="1024..65535")
    parser.add_argument("--cpus", type=int, default=2, choices=range(2, 9), metavar="2..8")
    parser.add_argument("--memory", type=int, default=4096, choices=range(3072, 8193), metavar="3072..8192")
    parser.add_argument("--runs", type=int, default=1, choices=range(1, 11), metavar="1..10")
    parser.add_argument("--count", type=int, default=200, choices=range(100, 201), metavar="100..200")
    parser.add_argument("--delete", action="store_true")
    args = parser.parse_args()
    require(args.profile == NAMESPACE or args.profile.startswith(NAMESPACE + "-"),
            "Имя выделенного профиля должно начинаться с taskflow-gateway.")
    require(all(c in "abcdefghijklmnopqrstuvwxyz0123456789-" for c in args.profile)
            and args.profile[-1] != "-" and len(args.profile) <= 40, "Недопустимое имя профиля.")
    cluster = Cluster(args.profile)
    if args.action == "stop":
        known = json.loads(run("minikube", "profile", "list", "-o", "json") or "{}")
        entries = (known.get("valid") or []) + (known.get("invalid") or [])
        if not any(profile["Name"] == args.profile for profile in entries):
            print("Профиль gateway отсутствует.")
            return
        run(*cluster.minikube, "delete" if args.delete else "stop", timeout=180, show=True)
        return
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + args.action
    evidence = ROOT / "logs" / stamp
    evidence.mkdir(parents=True)
    print(f"Журналы: logs/{stamp}", flush=True)
    if args.action == "install":
        install(cluster, args, evidence)
        return
    proxy_name = verify_route(cluster, evidence)
    snapshot(cluster, evidence)
    root = ROOT / "results"
    root.mkdir(exist_ok=True)
    with forward(cluster, proxy_name, args.port, evidence) as client:
        if args.action == "demo":
            release = wait_release(client)
            print(f"Ответ TaskFlow через Envoy: HTTP {release.status} {release.payload.decode('utf-8')}",
                  flush=True)
        passed = True
        for index in range(1, args.runs + 1):
            current = measure(client, args.count, root / f"{stamp}-{index:02}")
            passed = passed and current
        if args.action == "demo":
            smoke(client, evidence)
        require(passed, "Один из прогонов содержит ошибки или отсутствуют ответы одной версии.")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, subprocess.TimeoutExpired, ValueError) as error:
        print(f"Ошибка gateway: {error}", file=sys.stderr, flush=True)
        sys.exit(1)

