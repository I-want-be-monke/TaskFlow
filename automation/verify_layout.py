"""Check portable documentation links, script syntax and rendered manifests."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import unquote

from taskflow_gateway import Cluster, ROOT, PROJECT


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile",default="taskflow-gateway-regression")
    parser.add_argument("--output",type=Path,default=ROOT/"verification"/"layout")
    args=parser.parse_args()
    output=args.output
    output.mkdir(parents=True,exist_ok=True)
    excluded={".git","bin","obj","__pycache__",".runtime","node_modules",".venv",".vs",".idea"}
    files=[]
    for base,dirs,names in os.walk(ROOT):
        dirs[:]=[d for d in dirs if d not in excluded]
        files.extend(Path(base)/name for name in names)
    bad_links=[]
    python_errors=[]
    markdown_count=0
    for path in files:
        if path.suffix==".py":
            try:compile(path.read_text(encoding="utf-8-sig"),str(path),"exec")
            except (SyntaxError,UnicodeError) as error:python_errors.append(dict(file=str(path.relative_to(ROOT)),error=str(error)))
        if path.suffix!=".md":continue
        markdown_count+=1
        for line_no,line in enumerate(path.read_text(encoding="utf-8-sig",errors="replace").splitlines(),1):
            for target in re.findall(r"\[[^\]]*\]\(([^)]+)\)",line):
                target=re.sub(r'\s+"[^"]*"$',"",target.strip()).strip("<>")
                if re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:",target) or target.startswith("#"):continue
                target=unquote(target.split("#",1)[0].split("?",1)[0])
                if not target:continue
                resolved=(path.parent/target).resolve()
                if not resolved.is_relative_to(ROOT) or not resolved.exists():
                    bad_links.append(dict(file=str(path.relative_to(ROOT)),line=line_no,target=target))
    (output/"broken-links.json").write_text(json.dumps(bad_links,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    ps_file=output/"check-powershell.ps1"
    ps_file.write_text("""param([string]$ProjectRoot)
$rows = foreach ($file in Get-ChildItem -LiteralPath $ProjectRoot -Recurse -File -Filter *.ps1) {
    if ($file.FullName -match '\\\\(bin|obj|__pycache__|[.]runtime)\\\\') { continue }
    $tokens = $null; $parseErrors = $null
    [void][System.Management.Automation.Language.Parser]::ParseFile($file.FullName,[ref]$tokens,[ref]$parseErrors)
    [pscustomobject]@{ file=$file.FullName; status=$(if ($parseErrors.Count) { 'FAIL' } else { 'PASS' }); errors=@($parseErrors | ForEach-Object Message) }
}
$rows | ConvertTo-Json -Depth 5 -AsArray
""",encoding="utf-8-sig")
    ps=subprocess.run(["pwsh","-NoProfile","-File",str(ps_file),"-ProjectRoot",str(ROOT)],capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=90)
    if ps.returncode:raise RuntimeError(ps.stdout+ps.stderr)
    powershell=json.loads(ps.stdout)
    (output/"powershell.json").write_text(json.dumps(powershell,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    bash_checks=[]
    git=shutil.which("git")
    bundled_bash=Path(git).resolve().parent.parent/"usr"/"bin"/"bash.exe" if git else None
    bash=str(bundled_bash) if bundled_bash and bundled_bash.is_file() else shutil.which("bash")
    for path in (p for p in files if p.suffix==".sh"):
        if not bash:
            bash_checks.append(dict(file=str(path.relative_to(ROOT)),status="NOT VERIFIED",error="Bash is unavailable"))
            continue
        result=subprocess.run([bash,"--noprofile","--norc","-n",path.as_posix()],capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=20)
        bash_checks.append(dict(file=str(path.relative_to(ROOT)),status="PASS" if result.returncode==0 else "FAIL",error=result.stderr if result.returncode else None))
    (output/"bash.json").write_text(json.dumps(bash_checks,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    cluster=Cluster(args.profile)
    renders=[]
    for label,relative in [("base","kubernetes"),("alerts","kubernetes/alerts"),("grafana","kubernetes/grafana"),("balance","kubernetes/gateway")]:
        result=subprocess.run([*cluster.kubectl,"kustomize",str(PROJECT/relative)],capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=60)
        (output/f"render-{label}.yaml").write_text(result.stdout,encoding="utf-8")
        renders.append(dict(name=label,status="PASS" if result.returncode==0 else "FAIL",error=result.stderr if result.returncode else None))
    summary=dict(markdown_files=markdown_count,broken_links=bad_links,python_errors=python_errors,powershell_errors=[x for x in powershell if x["status"]!="PASS"],bash_errors=[x for x in bash_checks if x["status"]!="PASS"],renders=renders)
    summary["status"]="PASS" if not any((bad_links,python_errors,summary["powershell_errors"],summary["bash_errors"])) and all(x["status"]=="PASS" for x in renders) else "FAIL"
    (output/"summary.json").write_text(json.dumps(summary,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(dict(status=summary["status"],markdown_files=markdown_count,broken_links=len(bad_links),python_errors=len(python_errors),powershell_errors=len(summary["powershell_errors"]),bash_errors=len(summary["bash_errors"]),renders=renders),ensure_ascii=False),flush=True)
    return int(summary["status"]!="PASS")


if __name__=="__main__":
    raise SystemExit(main())
