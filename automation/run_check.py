"""Run one regression command with a time limit and unmodified output log."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import time


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cwd", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command or not 1 <= args.timeout <= 3600:
        parser.error("A command and a timeout in 1..3600 seconds are required")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    started = datetime.now(timezone.utc).isoformat()
    start = time.monotonic()
    print(f"Running {command[0]}; evidence {args.output}; limit {args.timeout}s", flush=True)
    with args.output.open("w", encoding="utf-8") as stream:
        process = subprocess.Popen(command, cwd=args.cwd, stdout=stream, stderr=subprocess.STDOUT)
        try:
            code = process.wait(args.timeout)
            reason = None
        except subprocess.TimeoutExpired:
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], timeout=30,
                           capture_output=True, check=False)
            process.wait(timeout=30)
            code, reason = 124, "timeout"
    summary = dict(started=started, seconds=round(time.monotonic()-start,3), command=command,
                   exit_code=code, status="PASS" if code == 0 else "FAIL", reason=reason)
    args.output.with_suffix(args.output.suffix+".json").write_text(json.dumps(summary,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(summary), flush=True)
    print("\n".join(args.output.read_text(encoding="utf-8",errors="replace").splitlines()[-15:]), flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
