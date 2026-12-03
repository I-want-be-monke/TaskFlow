"""Compare a source baseline with TaskFlow using owned PostgreSQL and loopback HTTPS APIs."""
import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import time
import uuid

from benchmark_http import Client, run_comparison
from package_verified import distribution_files, digest
from taskflow_gateway import ROOT, PROJECT

OWNER_LABEL = "taskflow.benchmark.owner"
BUILD_FILES = {"global.json", "Directory.Build.props", "Directory.Build.targets", "Directory.Packages.props", "TaskFlow.sln", ".editorconfig"}
SCENARIOS = [("projects-25", "/api/v1/projects?page=1&pageSize=25"),
             ("tasks-25", "/api/v1/tasks?page=1&pageSize=25"),
             ("tasks-100", "/api/v1/tasks?page=1&pageSize=100")]


def project_root(path):
    path = path.resolve()
    if not (path / "TaskFlow.sln").is_file():
        path /= "TaskFlow"
    if not (path / "TaskFlow.sln").is_file():
        raise ValueError("A TaskFlow source project is required")
    return path


def source_signature(path):
    rows = [(p.relative_to(path).as_posix(), digest(p)) for p in distribution_files(path)
            if p.relative_to(path).parts[0] == "src" or p.relative_to(path).as_posix() in BUILD_FILES]
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def dataset_sql(owner):
    owner = str(uuid.UUID(owner))
    return f"""
INSERT INTO projects(id,owner_user_id,name,description,status,created_at,updated_at,version)
SELECT md5('bench-project-'||n)::uuid,'{owner}'::uuid,'Benchmark project '||n,'controlled fixture','Active',
       '2026-01-01'::timestamptz+n*interval '1 second','2026-01-01'::timestamptz+n*interval '1 second',1
FROM generate_series(1,100) n;
INSERT INTO task_items(id,project_id,title,description,status,priority,due_at,created_at,updated_at,version)
SELECT md5('bench-task-'||n)::uuid,md5('bench-project-'||((n-1)%100+1))::uuid,'Benchmark task '||n,
       'controlled fixture','Todo','Medium',NULL,'2026-01-01'::timestamptz+n*interval '1 second',
       '2026-01-01'::timestamptz+n*interval '1 second',1 FROM generate_series(1,1000) n;
INSERT INTO tags(id,owner_user_id,name,normalized_name,created_at,updated_at,version)
SELECT md5('bench-tag-'||n)::uuid,'{owner}'::uuid,'Benchmark tag '||n,'BENCHMARK TAG '||n,
       '2026-01-01'::timestamptz,'2026-01-01'::timestamptz,1 FROM generate_series(1,100) n;
INSERT INTO task_tags(task_id,tag_id,created_at)
SELECT md5('bench-task-'||n)::uuid,md5('bench-tag-'||((n-1)%100+1))::uuid,'2026-01-01'::timestamptz
FROM generate_series(1,1000) n;
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--rounds", type=int, choices=(1, 2), default=1)
    parser.add_argument("--samples", type=int, default=12)
    parser.add_argument("--rps", type=float, default=1)
    args = parser.parse_args()
    if not 6 <= args.samples <= 30 or not .5 <= args.rps <= 1:
        parser.error("Use 6..30 samples and 0.5..1 request/second")
    if len(SCENARIOS) * args.rounds * 4 * (args.samples + 4) / args.rps > 850:
        parser.error("The requested comparison exceeds the 15 minute measurement budget")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    out = (args.output or ROOT / "verification/performance" / stamp).resolve()
    out.mkdir(parents=True, exist_ok=False)
    work = ROOT.parent / ".taskflow-work" / ("benchmark-" + stamp)
    work.mkdir(parents=True, exist_ok=False)
    baseline = project_root(args.baseline)
    if baseline == PROJECT:
        raise ValueError("Baseline must be a different source tree")
    signatures = {"baseline": source_signature(baseline), "current": source_signature(PROJECT)}
    if signatures["baseline"] == signatures["current"]:
        raise ValueError("Baseline and current source trees are identical")
    migrations = lambda base: {p.relative_to(base).as_posix(): digest(p) for p in (base / "src").rglob("*.cs")
                                if "Migrations" in p.parts}
    if not migrations(baseline) or migrations(baseline) != migrations(PROJECT):
        raise ValueError("A shared-database comparison requires identical migration sources")
    processes, streams = [], []
    owner = uuid.uuid4().hex
    name = "taskflow-perf-" + owner[:12]
    passwords = {key: secrets.token_urlsafe(24) for key in ("admin", "app", "migrator", "certificate")}
    commands = []
    database_created = False
    result = dict(status="NOT VERIFIED", created_utc=datetime.now(timezone.utc).isoformat(),
                  source_sha256=signatures, source_paths=dict(baseline=str(baseline), current=str(PROJECT)),
                  harness_sha256={file: digest(ROOT / "scripts" / file) for file in
                                  ("benchmark_compare.py", "benchmark_http.py", "New-BenchmarkCertificate.ps1")},
                  method="Sequential loopback HTTPS, per-request connection, ABBA/BAAB, common database",
                  rps=args.rps, rounds=args.rounds, samples_per_phase=args.samples)

    def save():
        (out / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    def run(label, command, *, cwd=ROOT, env=None, stdin=None, timeout=300):
        start = time.monotonic()
        completed = subprocess.run(command, cwd=cwd, env=env, input=stdin, capture_output=True,
                                   text=True, encoding="utf-8", errors="replace", timeout=timeout)
        log = completed.stdout + completed.stderr
        for password in passwords.values():
            log = log.replace(password, "[REDACTED]")
        (out / (label + ".log")).write_text(log, encoding="utf-8")
        commands.append(dict(step=label, command=command, exit_code=completed.returncode,
                             seconds=round(time.monotonic() - start, 3)))
        (out / "commands.json").write_text(json.dumps(commands, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if completed.returncode:
            raise RuntimeError(label + " failed; inspect its preserved log")
        return completed.stdout.strip()

    def sql(label, statement):
        return run(label, ["docker", "exec", "-i", name, "psql", "-X", "-U", "taskflow_bootstrap",
                           "-d", "taskflow", "-v", "ON_ERROR_STOP=1", "-qAt"], stdin=statement, timeout=30)

    def business_snapshot(label):
        return json.loads(sql(label, "SELECT json_build_object(" + ",".join(
            f"'{table}',(SELECT json_build_object('count',count(*),'hash',md5(coalesce(string_agg(row_to_json(t)::text,'' ORDER BY {order}),''))) FROM {table} t)"
            for table, order in (("projects", "id"), ("task_items", "id"), ("tags", "id"), ("task_tags", "task_id,tag_id"))) + ");"))

    def process_resources(label):
        ids = ",".join(str(process.pid) for process in processes)
        command = f"Get-Process -Id {ids} | Select-Object Id,CPU,WorkingSet64,PeakWorkingSet64 | ConvertTo-Json -AsArray"
        return json.loads(run(label, ["pwsh", "-NoProfile", "-Command", command], timeout=20))

    def connection(role):
        return f"Host=127.0.0.1;Port={db_port};Database=taskflow;Username=taskflow_{role};Password={passwords[role]};SSL Mode=Disable"

    save()
    try:
        docker_deadline = time.monotonic() + 90
        attempt = 0
        while True:
            attempt += 1
            try:
                run("docker-version-" + str(attempt), ["docker", "version", "--format", "{{.Server.Version}}"], timeout=20)
                break
            except (RuntimeError, subprocess.TimeoutExpired):
                if time.monotonic() >= docker_deadline:
                    raise
                time.sleep(5)
        result["docker_resources"] = json.loads(run("docker-resources", ["docker", "info", "--format",
            '{"memory_bytes":{{.MemTotal}},"cpus":{{.NCPU}},"os":"{{.OSType}}"}'], timeout=20))
        result["dotnet_runtimes"] = run("dotnet-runtimes", ["dotnet", "--list-runtimes"], timeout=20)
        published = {}
        for target, original in (("baseline", baseline), ("current", PROJECT)):
            copy = work / target
            for source in distribution_files(original):
                relative = source.relative_to(original)
                if relative.parts[0] != "src" and relative.as_posix() not in BUILD_FILES:
                    continue
                dest = copy / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, dest)
            published[target] = work / (target + "-published")
            csproj = "src/TaskFlow.Api/TaskFlow.Api.csproj"
            run(target + "-restore", ["dotnet", "restore", csproj, "--locked-mode"], cwd=copy)
            run(target + "-publish", ["dotnet", "publish", csproj, "-c", "Release", "--no-restore",
                "-p:UseSharedCompilation=false", "-o", str(published[target])], cwd=copy)
            if source_signature(copy) != signatures[target]:
                raise RuntimeError("Publishing modified its source copy")
        run("migrator-restore", ["dotnet", "restore", "src/TaskFlow.DbMigrator", "--locked-mode"], cwd=work / "current")
        run("migrator-publish", ["dotnet", "publish", "src/TaskFlow.DbMigrator", "-c", "Release", "--no-restore",
            "-p:UseSharedCompilation=false", "-o", str(work / "migrator")], cwd=work / "current")
        env_file = work / "database.env"
        env_file.write_text("POSTGRES_DB=taskflow\nPOSTGRES_USER=taskflow_bootstrap\nPOSTGRES_PASSWORD=" + passwords["admin"] +
            "\nTASKFLOW_APP_DB_PASSWORD=" + passwords["app"] + "\nTASKFLOW_MIGRATOR_DB_PASSWORD=" + passwords["migrator"] + "\n", encoding="utf-8")
        compose = (PROJECT / "docker-compose.yml").read_text(encoding="utf-8-sig")
        image = re.search(r"(?m)^    image: (postgres:[^\s]+)$", compose)
        if not image:
            raise RuntimeError("Cannot determine the project's pinned PostgreSQL image")
        mounts = ["--mount", "type=tmpfs,destination=/var/lib/postgresql"]
        for source, target in (("deploy/postgres/docker-entrypoint-initdb.d/10-create-roles.sh", "10-create-roles.sh"),
                               ("deploy/postgres/least-privilege.sql", "20-least-privilege.sql")):
            mounts += ["--mount", f"type=bind,source={PROJECT/source},target=/docker-entrypoint-initdb.d/{target},readonly"]
        run("database-start", ["docker", "run", "--detach", "--name", name, "--label", OWNER_LABEL + "=" + owner,
            "--memory=512m", "--cpus=1", "--publish", "127.0.0.1::5432", "--env-file", str(env_file), *mounts,
            image[1], "postgres", "-c", "shared_buffers=64MB", "-c", "max_connections=30",
            "-c", "shared_preload_libraries=pg_stat_statements"], timeout=120)
        database_created = True
        deadline = time.monotonic() + 90
        while True:
            ready = subprocess.run(["docker", "exec", name, "pg_isready", "-h", "127.0.0.1", "-U", "taskflow_bootstrap", "-d", "taskflow"],
                                   capture_output=True, timeout=10)
            if ready.returncode == 0:
                break
            state = json.loads(run("database-state", ["docker", "inspect", "--format", "{{json .State}}", name], timeout=15))
            if not state["Running"]:
                raise RuntimeError("Owned PostgreSQL exited during initialization")
            if time.monotonic() >= deadline:
                raise TimeoutError("Owned PostgreSQL did not become ready")
            time.sleep(1)
        bindings = json.loads(run("database-port", ["docker", "inspect", "--format", "{{json .NetworkSettings.Ports}}", name]))["5432/tcp"]
        if not bindings or any(item["HostIp"] != "127.0.0.1" for item in bindings):
            raise RuntimeError("The owned database must expose a loopback-only host port")
        db_port = int(bindings[0]["HostPort"])
        env = dict(os.environ, ConnectionStrings__Postgres=connection("migrator"), DOTNET_ENVIRONMENT="Production")
        run("migrate", ["dotnet", str(work / "migrator/TaskFlow.DbMigrator.dll")], env=env, timeout=90)
        sql("statistics-extension", "CREATE EXTENSION pg_stat_statements;")
        cert_env = dict(os.environ, TASKFLOW_BENCH_CERT_PASSWORD=passwords["certificate"])
        run("certificate", ["pwsh", "-NoProfile", "-File", str(ROOT / "scripts/New-BenchmarkCertificate.ps1"),
                           "-OutputDirectory", str(work / "certificate")], env=cert_env, timeout=30)
        clients = {}
        for target in ("baseline", "current"):
            port = free_port()
            dll = published[target] / "TaskFlow.Api.dll"
            api_env = dict(os.environ, ASPNETCORE_ENVIRONMENT="Production", ASPNETCORE_URLS=f"https://127.0.0.1:{port}",
                ConnectionStrings__Postgres=connection("app"), Auth__AllowRegistration="true",
                Kestrel__Certificates__Default__Path=str(work / "certificate/localhost.pfx"),
                Kestrel__Certificates__Default__Password=passwords["certificate"], Proxy__KnownProxies__0="127.0.0.1")
            stream = (out / (target + "-api.log")).open("w", encoding="utf-8")
            streams.append(stream)
            process = subprocess.Popen(["dotnet", str(dll)], cwd=published[target], env=api_env, stdout=stream, stderr=stream)
            processes.append(process)
            result.setdefault("deployments", {})[target] = dict(pid=process.pid, url=f"https://127.0.0.1:{port}", assembly_sha256=digest(dll))
            client = Client(result["deployments"][target]["url"], work / "certificate/localhost.crt", timeout=5)
            deadline = time.monotonic() + 60
            while True:
                if process.poll() is not None:
                    raise RuntimeError(target + " API exited during startup")
                try:
                    client.json("/api/v1/auth/antiforgery")
                    break
                except (OSError, RuntimeError):
                    if time.monotonic() >= deadline:
                        raise TimeoutError(target + " HTTPS API did not become ready")
                    time.sleep(1)
            clients[target] = client
        user, password = "bench-" + owner[:12], "Aa!1" + secrets.token_urlsafe(20)
        identity = clients["baseline"].authenticate(user, password, register=True)
        owner_id = identity.get("id", identity.get("userId"))
        if not owner_id:
            raise RuntimeError("Registration did not return the synthetic owner's ID")
        sql("seed", dataset_sql(owner_id))
        sql("analyze", "VACUUM ANALYZE;")
        result["dataset_before"] = business_snapshot("dataset-before")
        clients["current"].authenticate(user, password)
        result["process_resources_before"] = process_resources("process-resources-before")
        captures = []
        def capture_sql(*, reset):
            if reset:
                sql("sql-reset-" + str(len(captures) + 1), "SELECT pg_stat_statements_reset();")
                return None
            rows = json.loads(sql("sql-phase-" + str(len(captures) + 1), """SELECT coalesce(json_agg(s),'[]'::json) FROM
                (SELECT queryid::text,calls,rows,total_exec_time,query FROM pg_stat_statements
                 WHERE userid=(SELECT oid FROM pg_roles WHERE rolname='taskflow_app')
                 ORDER BY queryid) s;"""))
            captures.append(rows)
            return rows
        with (out / "requests.csv").open("w", encoding="utf-8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=["phase", "scenario", "target", "sample", "elapsed_ms", "status", "error"])
            writer.writeheader()
            def record(row):
                writer.writerow(row)
                file.flush()
            phases = run_comparison(clients, SCENARIOS, rounds=args.rounds, samples=args.samples, rps=args.rps,
                                    capture_sql=capture_sql, record_sample=record, deadline=time.monotonic() + 900)
        result["phases"] = phases
        result["process_resources_after"] = process_resources("process-resources-after")
        result["dataset_after"] = business_snapshot("dataset-after")
        if result["dataset_before"] != result["dataset_after"]:
            raise RuntimeError("The benchmark changed business data")
        for target, original in (("baseline", baseline), ("current", PROJECT)):
            if source_signature(original) != signatures[target]:
                raise RuntimeError("The benchmark changed an original source tree")
        result["status"] = "PASS"
    except Exception as error:
        result.update(status="FAIL", error=type(error).__name__ + ": " + str(error))
        if database_created:
            try:
                run("database-failure-logs", ["docker", "logs", "--tail", "100", name], timeout=15)
            except Exception:
                pass  # Preserve the original failure; cleanup still runs.
        save()
        raise
    finally:
        cleanup_errors = []
        for process in processes:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(10)
        for stream in streams:
            stream.close()
        try:
            inspected = subprocess.run(["docker", "inspect", "--format", '{{index .Config.Labels "' + OWNER_LABEL + '"}}', name],
                                       capture_output=True, text=True, timeout=15)
            if inspected.returncode == 0:
                if inspected.stdout.strip() != owner:
                    raise RuntimeError("Refusing to remove a container without this run's owner label")
                run("database-cleanup", ["docker", "rm", "--force", "--volumes", name], timeout=30)
            elif database_created:
                raise RuntimeError("Cannot confirm cleanup of the container created by this run")
        except Exception as error:
            cleanup_errors.append(type(error).__name__)
        for path in (work / "database.env", work / "certificate/localhost.pfx"):
            if path.exists():
                path.unlink()
        result["cleanup"] = dict(status="FAIL" if cleanup_errors else "PASS", errors=cleanup_errors,
                                 owned_api_processes_stopped=all(p.poll() is not None for p in processes))
        if cleanup_errors:
            result["status"] = "FAIL"
        save()
    print(json.dumps(dict(status=result["status"], evidence=str(out), measured_requests=len(result["phases"]) * args.samples)))
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
