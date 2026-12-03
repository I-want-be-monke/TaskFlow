"""Build TaskFlow on Minikube and verify all five strategies through Envoy."""
from argparse import ArgumentParser
import base64
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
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
from tempfile import TemporaryDirectory
import threading
import time
from urllib.parse import urlencode
from uuid import uuid4


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
NAMESPACE = "taskflow-strategies"
GATEWAY_VERSION = "v1.10.0"
RELEASE = "/api/v1/release"
LABEL = "app.kubernetes.io/name"
IMAGE_V1 = "taskflow-api:strategies-v1"
IMAGE_V2 = "taskflow-api:strategies-v2"
IMAGE_DB = "taskflow-migrator:strategies"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(*args, data=None, check=True, timeout=45):
    try:
        result = subprocess.run(args, cwd=ROOT, input=data, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"{' '.join(map(str, args[:4]))} timed out after {timeout}s") from error
    if check and result.returncode:
        raise RuntimeError(f"{' '.join(map(str, args[:4]))}\n{result.stderr or result.stdout}")
    return result


class Evidence:
    def __init__(self, directory):
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.origin = time.monotonic()
        self.section = "setup"
        self.lock = threading.Lock()
        self.console = self.directory / "console.jsonl"
        self.console.write_text("", encoding="utf-8")
        self.requests = self.directory / "requests.jsonl"
        self.requests.write_text("", encoding="utf-8")
        self.summary = {}

    def emit(self, line):
        print(line, flush=True)
        entry = dict(section=self.section, seconds=round(time.monotonic() - self.origin, 3),
                     utc=datetime.now(timezone.utc).isoformat(timespec="milliseconds"), line=line)
        with self.console.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def stage(self, name, title):
        self.section = name
        self.emit(f"\n=== {title} ===")

    def request(self, **data):
        data.update(section=self.section,
                    utc=datetime.now(timezone.utc).isoformat(timespec="milliseconds"))
        # Keep request evidence independent of console formatting. Never store cookies or credentials.
        with self.lock, self.requests.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(data) + "\n")

    def write(self, name, value):
        path = self.directory / name
        if not isinstance(value, str):
            value = json.dumps(value, indent=2, ensure_ascii=False) + "\n"
        path.write_text(value, encoding="utf-8")


class Cluster:
    def __init__(self, profile, evidence):
        self.profile = profile
        self.evidence = evidence
        self.executable = None

    def command(self, *args):
        if self.executable is None:
            client = run("minikube", "-p", self.profile, "kubectl", "--", "version", "--client",
                         "-o", "json")
            version = json.loads(client.stdout)["clientVersion"]["gitVersion"]
            system = platform.system().lower()
            machine = platform.machine().lower()
            arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(machine, machine)
            binary = "kubectl.exe" if system == "windows" else "kubectl"
            homes = [Path.home() / ".minikube"]
            if os.getenv("MINIKUBE_HOME"):
                configured = Path(os.environ["MINIKUBE_HOME"])
                homes = [configured, configured / ".minikube", *homes]
            paths = [home / "cache" / system / arch / version / binary for home in homes]
            self.executable = next((str(p) for p in paths if p.is_file()), None)
            require(self.executable, f"Cannot locate the kubectl {version} downloaded by Minikube.")
        return (self.executable, "--context", self.profile, *args)

    def kube(self, *args, **opts):
        return run(*self.command("-n", NAMESPACE, *args), **opts)

    def show(self, *args, **options):
        self.evidence.emit("$ kubectl -n taskflow-strategies " + " ".join(map(str, args)))
        result = self.kube(*args, **options).stdout.strip()
        if result:
            self.evidence.emit(result)
        return result

    def resource(self, *args):
        return json.loads(self.kube(*args, "-o", "json").stdout)

    def apply(self, name, visible=True):
        path = HERE / name
        result = self.kube("apply", "-f", str(path)).stdout.strip()
        if visible:
            self.evidence.emit(f"$ kubectl apply -f {name}\n{result}")

    def rollout(self, name):
        self.show("rollout", "status", "deployment/taskflow-" + name, "--timeout=180s", timeout=195)

    def route(self, name):
        started = time.monotonic()
        self.apply(f"routes/{name}.yaml")
        until = time.monotonic() + 45
        while time.monotonic() < until:
            route = self.resource("get", "httproute/taskflow")
            generation = route["metadata"]["generation"]
            for parent in route.get("status", {}).get("parents", []):
                if parent["parentRef"]["name"] != "taskflow":
                    continue
                conditions = {c["type"]: c for c in parent["conditions"]}
                if all(conditions.get(k, {}).get("status") == "True"
                       and conditions[k].get("observedGeneration") == generation
                       for k in ("Accepted", "ResolvedRefs")):
                    self.evidence.emit(f"HTTPRoute generation {generation}: Accepted=True, ResolvedRefs=True")
                    self.evidence.write(f"route-{generation:02}-{name}.json", route)
                    return started
            time.sleep(.5)
        raise RuntimeError(f"HTTPRoute {name} was not accepted or has unresolved references")

    def pods(self, track):
        return self.resource("get", "pods", "-l", f"{LABEL}=taskflow-{track}")["items"]

    def api_logs(self, track):
        return self.kube("logs", "-l", f"{LABEL}=taskflow-{track}", "-c", "api",
                         "--prefix=true", "--timestamps=true", "--tail=-1",
                         "--max-log-requests=8").stdout


class Client:
    def __init__(self, port, certificate, evidence):
        self.port = port
        self.context = ssl.create_default_context(cafile=str(certificate))
        self.evidence = evidence

    def call(self, path, *, headers=None, data=None, expected=200, label=None):
        connection = http.client.HTTPSConnection("localhost", self.port, context=self.context, timeout=6)
        request_headers = {"Host": "localhost", **(headers or {})}
        method = "GET"
        if data is not None:
            request_headers["Content-Type"] = "application/json"
            method = "POST"
        try:
            connection.request(method, path, None if data is None else json.dumps(data), request_headers)
            response = connection.getresponse()
            payload = response.read()
            result = dict(status=response.status,
                          version=response.getheader("X-TaskFlow-Version"),
                          pod=response.getheader("X-TaskFlow-Pod"), headers=response.getheaders())
        except OSError as error:
            self.evidence.request(label=label, method=method, path=path, status=0, error=str(error))
            raise
        finally:
            connection.close()
        self.evidence.request(label=label, method=method, path=path, status=result["status"],
                              version=result["version"], pod=result["pod"])
        if result["status"] != expected:
            try:
                problem = json.loads(payload).get("code", "")
            except (AttributeError, ValueError):
                problem = ""
            raise RuntimeError(f"{method} {path}: HTTP {result['status']} (expected {expected}) {problem}".rstrip())
        result["body"] = json.loads(payload) if payload else None
        return result

    def probe(self, label, headers=None, identifier=None):
        query = "?" + urlencode({"probe": identifier}) if identifier else ""
        result = self.call(RELEASE + query, headers=headers, label=label)
        body = result["body"]
        require(body["version"] == result["version"] and body["pod"] == result["pod"],
                "Release body and HTTP headers disagree")
        require(("capabilities" in body) == (body["version"] == "v2"), "Unexpected build payload")
        return body

    def sample(self, label, total, headers=None):
        counts = Counter()
        pods = set()
        for _ in range(total):
            result = self.probe(label, headers)
            counts[result["version"]] += 1
            pods.add(result["pod"])
        return counts, pods


def await_release(client, expected, label, started, initial=False):
    deadline = time.monotonic() + 45
    trace = []
    consecutive = 0
    while time.monotonic() < deadline:
        try:
            body = client.probe(label)
        except (OSError, RuntimeError, ValueError) as error:
            if not initial:
                raise
            client.evidence.emit(f"Waiting for Envoy: {error}")
            time.sleep(.5)
            continue
        trace.append(dict(seconds=round(time.monotonic() - started, 3), version=body["version"]))
        consecutive = consecutive + 1 if body["version"] == expected else 0
        if consecutive == 5:
            first = trace[-5]["seconds"]
            client.evidence.emit(f"First {expected} in the confirmed streak: {first:.3f} s since route apply began.")
            return trace
        time.sleep(.12)
    raise RuntimeError(f"Envoy did not converge to {expected}")


def setup(cluster, runtime, reuse_images):
    evidence = cluster.evidence
    evidence.stage("setup", "Minikube / Envoy Gateway / PostgreSQL")
    run("docker", "version", "--format", "{{.Server.Version}}")
    status = run("minikube", "-p", cluster.profile, "status", check=False)
    if status.returncode:
        args = ["minikube", "-p", cluster.profile, "start", "--driver=docker", "--keep-context"]
        profiles = run("minikube", "profile", "list", "-o", "json", check=False)
        try:
            existing = json.loads(profiles.stdout)
            known = [item["Name"] for key in ("valid", "invalid") for item in (existing.get(key) or [])]
        except (KeyError, ValueError):
            known = []
        if cluster.profile not in known:
            args += ["--cpus=2", "--memory=4096", "--kubernetes-version=v1.37.0"]
        evidence.emit("$ " + " ".join(args))
        evidence.emit(run(*args, timeout=600).stdout.strip())
    cluster.show("get", "nodes", "-o", "wide")
    installed = cluster.kube("-n", "envoy-gateway-system", "get", "deployment/envoy-gateway",
                             "-o", "json", check=False)
    if installed.returncode:
        source = f"https://github.com/envoyproxy/gateway/releases/download/{GATEWAY_VERSION}/install.yaml"
        evidence.emit("$ kubectl apply --server-side -f " + source)
        evidence.emit(run(*cluster.command("apply", "--server-side", "-f", source), timeout=120).stdout.strip())
    else:
        containers = json.loads(installed.stdout)["spec"]["template"]["spec"]["containers"]
        require(any(c["image"].endswith(":" + GATEWAY_VERSION) for c in containers),
                f"Use a Minikube profile with Envoy Gateway {GATEWAY_VERSION} or a fresh profile.")
    evidence.emit(cluster.kube("-n", "envoy-gateway-system", "rollout", "status",
                               "deployment/envoy-gateway", "--timeout=240s", timeout=255).stdout.strip())

    images = [("TaskFlow.Api", IMAGE_V1, "v1"), ("TaskFlow.Api", IMAGE_V2, "v2"),
              ("TaskFlow.DbMigrator", IMAGE_DB, None)]
    if reuse_images:
        loaded = run("minikube", "-p", cluster.profile, "image", "ls").stdout.splitlines()
        names = {name.strip().removeprefix("docker.io/library/") for name in loaded}
        require(all(image in names for _, image, _ in images), "Load all three strategies images first.")
        evidence.emit("Reusing the three strategies images already loaded in Minikube.")
    else:
        for project, image, release in images:
            args = ["docker", "build", "-t", image, "-f", f"src/{project}/Dockerfile"]
            if release:
                args += ["--build-arg", f"TASKFLOW_RELEASE={release}"]
            evidence.emit("$ " + " ".join(args + ["."]))
            result = run(*args, ".", timeout=900)
            evidence.write(f"build-{image.replace(':', '-')}.log", result.stdout + result.stderr)
            evidence.emit(f"$ minikube -p {cluster.profile} image load {image} --overwrite=true")
            evidence.emit(run("minikube", "-p", cluster.profile, "image", "load", image,
                              "--overwrite=true", timeout=300).stdout.strip() or image)

    namespace = dict(apiVersion="v1", kind="Namespace", metadata=dict(name=NAMESPACE))
    cluster.kube("apply", "-f", "-", data=json.dumps(namespace))
    configure_proxy_network(cluster)
    ensure_secrets(cluster, runtime)
    cluster.apply("postgres.yaml")
    cluster.show("rollout", "status", "statefulset/taskflow-postgres", "--timeout=240s", timeout=255)
    # A completed Job must run again when a later release adds migrations.
    cluster.show("delete", "job/taskflow-migrator", "--ignore-not-found", "--timeout=45s", timeout=60)
    cluster.apply("migrator.yaml")
    cluster.show("wait", "--for=condition=complete", "job/taskflow-migrator", "--timeout=180s", timeout=195)
    evidence.write("migration.log", cluster.kube("logs", "job/taskflow-migrator", "-c", "migrator").stdout)
    names=("rolling", "blue", "green", "shadow")
    existing={name for name in names if cluster.kube("get","deployment/taskflow-"+name,"-o","name",check=False).returncode==0}
    initialize_key_ring(cluster)
    for name in names:
        cluster.apply(f"{name}.yaml")
        if name in existing:
            cluster.show("rollout","restart","deployment/taskflow-"+name)
        cluster.rollout(name)
    cluster.apply("gateway.yaml")
    cluster.route("rolling")
    cluster.apply("backend-traffic-policy.yaml")
    until=time.monotonic()+60
    while True:
        policy=cluster.resource("get","backendtrafficpolicy/taskflow-readiness")
        accepted=any(c.get("type")=="Accepted" and c.get("status")=="True" and c.get("observedGeneration")==policy["metadata"]["generation"] for ancestor in policy.get("status",{}).get("ancestors",[]) for c in ancestor.get("conditions",[]))
        if accepted:
            evidence.write("backend-traffic-policy.json",policy)
            break
        require(time.monotonic()<until,"Readiness policy was not accepted")
        time.sleep(1)
    cluster.show("wait", "--for=condition=Programmed", "gateway/taskflow", "--timeout=120s", timeout=135)
    cluster.show("get", "gateway,httproute,deploy", "-o", "wide")
    cluster.show("get", "statefulset,pvc")
    evidence.write("gateway.json", cluster.resource("get", "gateway/taskflow"))


def configure_proxy_network(cluster):
    networks = set()
    for node in cluster.resource("get", "nodes")["items"]:
        spec = node["spec"]
        for cidr in spec.get("podCIDRs") or [spec.get("podCIDR")]:
            if cidr:
                networks.add(str(ipaddress.ip_network(cidr)))
    require(networks, "Minikube did not report any Pod CIDRs.")
    manifest = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "taskflow-proxy-network", "namespace": NAMESPACE},
        "data": {f"Proxy__KnownNetworks__{index}": value for index, value in enumerate(sorted(networks))},
    }
    cluster.kube("apply", "-f", "-", data=json.dumps(manifest))


def initialize_key_ring(cluster):
    def count_keys():
        result = cluster.kube("exec", "statefulset/taskflow-postgres", "-c", "postgres", "--",
                              "psql", "-U", "taskflow_bootstrap", "-d", "taskflow", "-qAt", "-c",
                              "SELECT count(*) FROM data_protection_keys;")
        return int(result.stdout.strip())

    if count_keys() == 0:
        # Bootstrap the shared key ring before any other process creates or caches an initial key.
        manifest = (HERE / "rolling.yaml").read_text(encoding="utf-8")
        require(manifest.count("\n  replicas: 2\n") == 1, "Expected one Rolling Deployment.")
        cluster.kube("apply", "-f", "-", data=manifest.replace("\n  replicas: 2\n", "\n  replicas: 1\n"))
        cluster.rollout("rolling")
        require(count_keys() > 0, "The first rolling pod did not initialize the shared key ring.")
        cluster.evidence.emit("Initialized the PostgreSQL Data Protection key ring with one pod.")
    else:
        cluster.evidence.emit("Reusing the PostgreSQL Data Protection key ring.")


def ensure_secrets(cluster, runtime):
    def create_once(name, secret_type, data):
        if cluster.kube("get", "secret", name, "-o", "name", check=False).returncode:
            item = dict(apiVersion="v1", kind="Secret", type=secret_type,
                        metadata=dict(name=name, namespace=NAMESPACE), stringData=data)
            cluster.kube("create", "-f", "-", data=json.dumps(item))

    create_once("taskflow-db-credentials", "Opaque", {
        key: secrets.token_hex(24) for key in (
            "postgres-superuser-password", "app-db-password", "migrator-db-password")
    })

    certificate = runtime / "localhost.crt"
    if cluster.kube("get", "secret", "taskflow-local-tls", "-o", "name", check=False).returncode:
        binary = shutil.which("openssl")
        if not binary and os.name == "nt":
            candidate = Path(os.getenv("ProgramFiles", r"C:\Program Files")) / "Git/usr/bin/openssl.exe"
            binary = str(candidate) if candidate.is_file() else None
        require(binary, "OpenSSL is required to generate the local HTTPS certificate.")
        with TemporaryDirectory() as scratch:
            key = Path(scratch) / "localhost.key"
            config = Path(scratch) / "openssl.cnf"
            config.write_text(
                "[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=server\n"
                "[dn]\nCN=localhost\n"
                "[server]\nsubjectAltName=DNS:localhost\n"
                "basicConstraints=critical,CA:TRUE\n"
                "keyUsage=critical,digitalSignature,keyEncipherment,keyCertSign\n"
                "extendedKeyUsage=serverAuth\n",
                encoding="ascii",
            )
            run(binary, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "90",
                "-config", str(config), "-keyout", str(key), "-out", str(certificate))
            create_once("taskflow-local-tls", "kubernetes.io/tls",
                        {"tls.crt": certificate.read_text(encoding="ascii"),
                         "tls.key": key.read_text(encoding="ascii")})
    else:
        encoded = cluster.kube("get", "secret/taskflow-local-tls", "-o",
                               "jsonpath={.data.tls\\.crt}").stdout
        certificate.write_bytes(base64.b64decode(encoded))


def forward(cluster, port, runtime):
    selector = ("gateway.envoyproxy.io/owning-gateway-namespace=" + NAMESPACE
                + ",gateway.envoyproxy.io/owning-gateway-name=taskflow")
    until = time.monotonic() + 90
    service = None
    while time.monotonic() < until:
        items = cluster.resource("get", "svc", "-A", "-l", selector)["items"]
        if items:
            service = items[0]["metadata"]
            break
        time.sleep(1)
    require(service, "Envoy proxy Service was not created.")
    deployment = cluster.kube("-n", service["namespace"], "get", "deployment",
                              "-l", selector, "-o", "name").stdout.splitlines()
    require(len(deployment) == 1, "Expected one Envoy proxy Deployment for this Gateway.")
    cluster.evidence.emit(cluster.kube("-n", service["namespace"], "rollout", "status",
                                       deployment[0], "--timeout=120s", timeout=135).stdout.strip())
    command = cluster.command("-n", service["namespace"], "port-forward", "--address", "127.0.0.1",
                              "svc/" + service["name"], f"{port}:443")
    cluster.evidence.emit("$ kubectl " + " ".join(command[1:]))
    log = runtime / "port-forward.log"
    with log.open("w", encoding="utf-8") as stream:
        process = subprocess.Popen(command, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT)
    stop = time.monotonic() + 30
    while time.monotonic() < stop:
        state = log.read_text(encoding="utf-8", errors="replace")
        if "Forwarding from 127.0.0.1:" in state:
            return process
        if process.poll() is not None:
            break
        time.sleep(.15)
    process.terminate()
    raise RuntimeError("Envoy port-forward did not start: " + state)



def capture_state(cluster, client):
    ev = cluster.evidence
    ev.stage("state", "Shared state across replicas and versions")
    cookies = {}

    def state_call(path, label, data=None, token=None, audience=None, expected=200):
        request_headers = {"Cookie": "; ".join(f"{n}={v}" for n, v in cookies.items())}
        if token:
            request_headers["X-XSRF-TOKEN"] = token
        if audience:
            request_headers["X-TaskFlow-Audience"] = audience
        result = client.call(path, headers=request_headers, data=data, expected=expected, label=label)
        for name, value in result["headers"]:
            if name.lower() == "set-cookie":
                cookie, _, _ = value.partition(";")
                key, _, secret = cookie.partition("=")
                cookies[key] = secret
        ev.emit(f"{label}: HTTP {result['status']}  {result['version']}  {result['pod']}")
        return result

    cluster.route("blue")
    await_release(client, "v1", "state-wait-blue", time.monotonic())
    token_path = "/api/v1/auth/antiforgery"
    token = state_call(token_path, "GET CSRF token")["body"]["requestToken"]
    user = "strategies-" + uuid4().hex[:12]
    result = state_call("/api/v1/auth/register", "POST register", token=token, expected=201,
                        data={"userName": user, "password": "Aa7!" + secrets.token_hex(16)})
    require(result["body"]["userName"] == user, "Registration did not return the test user")
    token = state_call(token_path, "GET authenticated CSRF token")["body"]["requestToken"]
    item = "strategies shared project"
    created = state_call("/api/v1/projects", "POST project", token=token, expected=201,
                         data={"name": item, "description": "Shared PostgreSQL and cookie keys"})
    project = created["body"]["id"]
    url = "/api/v1/projects/" + project
    pods = {created["pod"]}
    for _ in range(12):
        read = state_call(url, "GET same project with same session")
        require(read["body"]["id"] == project and read["body"]["name"] == item,
                "An API replica did not find the same project")
        pods.add(read["pod"])
        if len(pods) >= 2:
            break
    require(len(pods) >= 2, "Expected successful requests to at least two blue pods.")

    started = cluster.route("green")
    await_release(client, "v2", "state-wait-green", started)
    read = state_call(url, "GET same project after switching to v2")
    require(read["version"] == "v2" and read["body"]["id"] == project and read["body"]["name"] == item,
            "v2 did not accept the same session or return the same project.")
    ev.emit(f"Project {project} accessible from {len(pods)} blue pods and {read['pod']}.")
    ev.summary["shared_state"] = dict(project=project, blue_pods=sorted(pods), green_pod=read["pod"])


def rolling(cluster, client):
    ev = cluster.evidence
    ev.stage("rolling", "01 / Rolling Update")
    started = cluster.route("rolling")
    await_release(client, "v1", "rolling-baseline", started, initial=True)
    before, old_pods = client.sample("rolling-before", 20)
    require(before == {"v1": 20} and len(old_pods) == 2, "Rolling baseline should contain two v1 pods.")
    ev.emit("Before: 20/20 HTTP 200 from v1, two old pods.")
    cluster.show("get", "deploy/taskflow-rolling", "-o", "wide")
    cluster.show("get", "pods", "-l", f"{LABEL}=taskflow-rolling", "-o", "wide")

    stop = threading.Event()
    trace = []
    images = []
    mixed = False
    old_pod_images = {}

    def traffic():
        while not stop.is_set() and len(trace) < 1200:
            elapsed = round(time.monotonic() - started, 3)
            try:
                body = client.probe("rolling-live")
                trace.append(dict(seconds=elapsed, status=200, version=body["version"], pod=body["pod"]))
            except (OSError, RuntimeError, ValueError, http.client.HTTPException) as error:
                trace.append(dict(seconds=elapsed, status="error", error=str(error)))
            stop.wait(.14)

    started = time.monotonic()
    thread = threading.Thread(target=traffic)
    thread.start()
    try:
        cluster.show("set", "image", "deployment/taskflow-rolling", f"api={IMAGE_V2}")
        with ThreadPoolExecutor(max_workers=1) as pool:
            rollout = pool.submit(cluster.kube, "rollout", "status", "deployment/taskflow-rolling",
                                  "--timeout=180s", timeout=195)
            while not rollout.done():
                snapshot = {}
                for pod in cluster.pods("rolling"):
                    status = next((s for s in pod["status"].get("containerStatuses", []) if s["name"] == "api"), {})
                    version = pod["spec"]["containers"][0]["image"].rsplit("-", 1)[-1]
                    status_text = "Terminating" if "deletionTimestamp" in pod["metadata"] else (
                        "Ready" if status.get("ready") else "Starting")
                    snapshot[pod["metadata"]["name"]] = {"version": version, "status": status_text}
                ready_versions = {p["version"] for p in snapshot.values() if p["status"] == "Ready"}
                mixed |= ready_versions == {"v1", "v2"}
                if snapshot != old_pod_images:
                    elapsed = round(time.monotonic() - started, 3)
                    images.append(dict(seconds=elapsed, pods=snapshot))
                    ev.emit(f"+{elapsed:6.2f} s  " + " | ".join(
                        f"{name.removeprefix('taskflow-rolling-')} {value['version']} {value['status']}"
                        for name, value in sorted(snapshot.items())))
                    old_pod_images = snapshot
                time.sleep(.6)
            ev.emit(rollout.result().stdout.strip())
        after, new_pods = client.sample("rolling-after", 20)
    finally:
        stop.set()
        thread.join()
        ev.write("rolling-trace.json", dict(pods=images, requests=trace))

    require(mixed, "No snapshot showed Ready pods for both versions.")
    counts = Counter(x.get("version", "error") for x in trace)
    require(counts["v1"] and counts["v2"] and not counts["error"], "Rolling live traffic had failures or missed a version.")
    observed_versions = [item["version"] for item in trace]
    require("v1" in observed_versions[observed_versions.index("v2") + 1:], "Live traffic did not show both versions together.")
    require(after == {"v2": 20} and len(new_pods) == 2 and old_pods.isdisjoint(new_pods),
            "Rolling final state should contain two new v2 pods.")
    ev.emit(f"During: {counts['v1']} v1 + {counts['v2']} v2 responses, 0 failures; both versions were Ready.")
    ev.emit("After: 20/20 HTTP 200 from v2, two new pods.")
    ev.summary["rolling"] = dict(before=dict(before), during=dict(counts), after=dict(after),
                                 mixed_ready=True, new_pods=sorted(new_pods))


def blue_green(cluster, client):
    ev = cluster.evidence
    ev.stage("blue-green", "02 / Blue / Green and rollback")
    original_pods = {}
    for track in ("blue", "green"):
        cluster.rollout(track)
        original_pods[track] = {pod["metadata"]["uid"] for pod in cluster.pods(track)}
    cluster.show("get", "deploy/taskflow-blue", "deploy/taskflow-green")
    phases = []
    transitions = []
    for route, version in (("blue", "v1"), ("green", "v2"), ("blue", "v1")):
        started = cluster.route(route)
        trace = await_release(client, version, "blue-green-transition", started)
        counts, pods = client.sample(f"blue-green-{route}", 35)
        require(counts == {version: 35}, f"Expected all requests on {route}.")
        ev.emit(f"{route.upper()}: {counts[version]}/35 HTTP 200 from {version}.")
        phases.append(dict(route=route, counts=dict(counts), pods=sorted(pods)))
        transitions.append(trace)
    for track, ids in original_pods.items():
        require(len(ids) == 2 and ids == {pod["metadata"]["uid"] for pod in cluster.pods(track)},
                f"Blue/Green changed pods in {track}.")
    ev.emit("Switch and rollback changed HTTPRoute only; both sets of 2 pod UIDs are unchanged.")
    ev.write("blue-green-transitions.json", transitions)
    ev.summary["blue_green"] = dict(phases=phases, pod_uids_unchanged=True)


def canary(cluster, client):
    ev = cluster.evidence
    ev.stage("canary", "03 / Canary ramp")
    phases = []
    for blue, green in ((90, 10), (50, 50), (0, 100)):
        name = f"canary-{blue}-{green}"
        started = cluster.route(name)
        if blue == 0:
            await_release(client, "v2", "canary-promotion", started)
        else:
            # Route status precedes delivery to the data plane. Detect the configured distribution
            # using a separate warm-up sample before taking and reporting the full measurement.
            until = time.monotonic() + 30
            while True:
                warmup, _ = client.sample(f"{name}-warmup", 48)
                rate = warmup["v2"] / 48
                if warmup["v1"] and warmup["v2"] and abs(rate - green / 100) < .22:
                    break
                require(time.monotonic() < until, f"{name} did not converge")
                time.sleep(.5)
        total = 300
        counts, pods = client.sample(name, total)
        observed = counts["v2"] / total
        tolerance = {10: .06, 50: .10, 100: 0}[green]
        require(sum(counts[v] for v in ("v1", "v2")) == total
                and abs(observed - green / 100) <= tolerance
                and (green == 100 or counts["v1"] and counts["v2"]),
                f"{name}: outside tolerance: {dict(counts)}")
        ev.emit(f"Configured {blue}/{green} | {total} HTTP 200: "
                f"{counts['v1']} v1 ({100 - observed * 100:.1f}%) / {counts['v2']} v2 ({observed * 100:.1f}%).")
        phases.append(dict(weights=dict(v1=blue, v2=green), actual=dict(counts), pods=sorted(pods)))
    ev.summary["canary"] = phases


def ab(cluster, client):
    ev = cluster.evidence
    ev.stage("ab", "04 / A/B by audience")
    cluster.route("ab")
    outcomes = {}
    for tag, expected in ((None, "v1"), ("beta", "v2"), ("control", "v1")):
        h = {"X-TaskFlow-Audience": tag} if tag else None
        until = time.monotonic() + 25
        while client.probe("ab-warmup", h)["version"] != expected:
            require(time.monotonic() < until, f"A/B did not converge for {tag}")
            time.sleep(.2)
        counts, pods = client.sample("ab-" + (tag or "no-header"), 40, h)
        require(counts == {expected: 40}, f"A/B returned incorrect version for {tag}")
        tag_name = tag or "(absent)"
        ev.emit(f"X-TaskFlow-Audience: {tag_name:<9}  ->  40/40 HTTP 200 from {expected}.")
        outcomes[tag_name] = dict(counts=dict(counts), pods=sorted(pods))
    ev.summary["ab"] = outcomes


def find_probes(raw, expected_ids, track):
    results = {}
    for line in raw.splitlines():
        start = line.find("{")
        if start < 0:
            continue
        try:
            entry = json.loads(line[start:])
        except ValueError:
            continue
        key = entry.get("release_probe_id")
        if key in expected_ids and entry.get("release_track") == track:
            require(key not in results, f"Duplicate request copy {key} on track {track}")
            results[key] = entry
    return results


def shadow(cluster, client):
    ev = cluster.evidence
    ev.stage("shadow", "05 / Shadow mirroring")
    started = cluster.route("blue")
    await_release(client, "v1", "shadow-baseline", started)
    control = str(uuid4())
    client.probe("shadow-control-with-mirror-off", identifier=control)
    cluster.route("shadow")
    # Identify a real mirror log before taking the sample, since Accepted refers to the control plane.
    until = time.monotonic() + 30
    while True:
        warmup = str(uuid4())
        body = client.probe("shadow-warmup", identifier=warmup)
        require(body["version"] == "v1" and body["track"] == "blue", "Client got shadow output.")
        if find_probes(cluster.api_logs("shadow"), {warmup}, "shadow"):
            break
        require(time.monotonic() < until, "Envoy did not deliver a mirrored test request.")
        time.sleep(.3)

    tracked = {}
    for _ in range(12):
        key = str(uuid4())
        tracked[key] = client.probe("shadow-primary", identifier=key)
        require(tracked[key]["version"] == "v1" and tracked[key]["track"] == "blue",
                "Client got shadow output.")
    ev.emit("Client: 12/12 HTTP 200 from blue/v1, 0 from shadow/v2.")
    ids = set(tracked)
    until = time.monotonic() + 30
    while True:
        primary = cluster.api_logs("blue")
        mirrored = cluster.api_logs("shadow")
        a = find_probes(primary, ids, "blue")
        b = find_probes(mirrored, ids, "shadow")
        if a.keys() == b.keys() == ids:
            break
        require(time.monotonic() < until, f"Expected 12 matching IDs, found {len(a)} blue and {len(b)} shadow")
        time.sleep(.3)
    require(find_probes(primary, {control}, "blue") and not find_probes(mirrored, {control}, "shadow"),
            "The no-mirror control must appear only in the blue logs.")
    require(all(x["service.version"] == "v1" for x in a.values())
            and all(x["service.version"] == "v2" for x in b.values()), "Wrong log versions.")
    ev.write("shadow-blue.log", primary)
    ev.write("shadow-copy.log", mirrored)
    for key in list(tracked)[:4]:
        ev.emit(f"{key} -> blue/v1 + shadow/v2")
    ev.emit("Logs: 12 IDs in both tracks, exactly one copy per track; control logged only by blue.")
    ev.summary["shadow"] = dict(matched_ids=list(tracked), control_id=control, client_versions={"v1": 12},
                                main_count=len(a), copy_count=len(b))


def demonstrate(cluster, runtime, port):
    ev = cluster.evidence
    process = forward(cluster, port, runtime)
    try:
        client = Client(port, runtime / "localhost.crt", ev)
        # Reset only this scenario deployment to make replays start with the same rolling baseline.
        cluster.apply("rolling.yaml")
        cluster.rollout("rolling")
        rolling(cluster, client)
        blue_green(cluster, client)
        canary(cluster, client)
        ab(cluster, client)
        shadow(cluster, client)
        capture_state(cluster, client)
        ev.stage("result", "TaskFlow / all checks passed")
        cluster.show("get", "deploy,sts,pvc")
        ev.write("summary.json", ev.summary)
        ev.emit("PASS: Rolling, Blue/Green, Canary, A/B, Shadow and shared state.")
    finally:
        process.terminate()
        process.wait(timeout=10)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("all", "setup", "test"), nargs="?", default="all")
    parser.add_argument("--profile", default="taskflow-strategies")
    parser.add_argument("--port", type=int, default=18888)
    parser.add_argument("--reuse-images", action="store_true", help="Reuse the three images in Minikube.")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    runtime = HERE / ".runtime"
    runtime.mkdir(exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    output = args.output or runtime / "evidence" / timestamp
    if output.is_dir() and any(output.iterdir()):
        output = output / timestamp
    evidence = Evidence(output)
    print(f"Evidence: {evidence.directory}", flush=True)
    cluster = Cluster(args.profile, evidence)
    try:
        if args.mode in ("all", "setup"):
            setup(cluster, runtime, args.reuse_images)
        if args.mode in ("all", "test"):
            require((runtime / "localhost.crt").is_file(), "Run setup before testing.")
            demonstrate(cluster, runtime, args.port)
    except (OSError, RuntimeError, ValueError, http.client.HTTPException) as error:
        evidence.emit(f"FAILED: {error}")
        evidence.write("failure.json", dict(section=evidence.section, error=str(error)))
        raise SystemExit(1) from error


if __name__ == "__main__":
    main()
