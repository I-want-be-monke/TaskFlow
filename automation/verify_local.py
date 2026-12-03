"""Bounded local Release, test and dependency checks with durable evidence."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import time


ROOT = Path(__file__).resolve().parents[1]
PROJECT = ROOT


def audit_problem(report):
    if report.get("errors") or any(p.get("level", "").casefold() == "error" for p in report.get("problems", [])):
        return "audit errors"
    if not report.get("projects"):
        return "no audited projects"
    for project in report["projects"]:
        for framework in project.get("frameworks", []):
            for kind in ("topLevelPackages", "transitivePackages"):
                if any(p.get("vulnerabilities") for p in framework.get(kind, [])):
                    return "reported vulnerabilities"
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--project", type=Path, default=PROJECT)
    parser.add_argument("--stage", choices=("all", "build", "tests", "audit", "static"), default="all")
    options = parser.parse_args()
    evidence = options.output or ROOT / "verification" / "runs" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    evidence.mkdir(parents=True, exist_ok=True)
    steps = []

    def check(name, arguments, timeout):
        start = time.monotonic()
        print(f"Starting {name}; timeout {timeout}s", flush=True)
        with (evidence / f"{name}.log").open("w", encoding="utf-8") as log:
            process = subprocess.Popen(arguments, cwd=options.project, stdout=log, stderr=subprocess.STDOUT)
            try:
                exit_code = process.wait(timeout=timeout)
                reason = None
            except subprocess.TimeoutExpired:
                # Kill only this check's process tree, including MSBuild workers.
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                               capture_output=True, timeout=30, check=False)
                process.wait(timeout=30)
                exit_code, reason = process.returncode, "timeout"
        if name == "nuget-audit" and exit_code == 0:
            report = json.loads((evidence / f"{name}.log").read_text(encoding="utf-8-sig"))
            reason = audit_problem(report)
            if reason:
                exit_code = 1
        result = dict(step=name, status="PASS" if exit_code == 0 else "FAIL",
                      exit_code=exit_code, reason=reason, seconds=round(time.monotonic()-start, 3),
                      command=arguments, log=f"{name}.log")
        steps.append(result)
        (evidence / "summary.json").write_text(json.dumps(steps, indent=2)+"\n", encoding="utf-8")
        print(f"{name}: {result['status']} ({result['seconds']}s); {evidence / result['log']}", flush=True)
        if exit_code:
            print("\n".join((evidence / result['log']).read_text(encoding="utf-8", errors="replace").splitlines()[-20:]), flush=True)
        return exit_code == 0

    if options.stage in ("all", "build"):
        check("release", ["dotnet", "build", "TaskFlow.sln", "-c", "Release", "-m:1", "-nodeReuse:false", "-p:UseSharedCompilation=false"], 600)
    if options.stage in ("all", "tests") and not any(s["status"] == "FAIL" for s in steps):
        check("dotnet-tests", ["dotnet", "test", "--solution", "TaskFlow.sln", "-c", "Release", "--no-build", "--no-restore"], 600)
    if options.stage in ("all", "audit"):
        check("nuget-audit", ["dotnet", "package", "list", "--project", "TaskFlow.sln", "--vulnerable", "--include-transitive", "--format", "json"], 180)
    if options.stage in ("all", "static"):
        check("static", ["dotnet", "run", "--project", "tools/TaskFlow.DevCli", "-c", "Release", "--no-build", "--", "verify-static", "all"], 120)
    return int(any(s["status"] == "FAIL" for s in steps))


if __name__ == "__main__":
    raise SystemExit(main())
