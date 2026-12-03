"""Scan runtime, migrator, frontend and both release images with the pinned Trivy."""
import argparse
import json
from pathlib import Path
import subprocess
from taskflow_gateway import ROOT

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=ROOT/"verification"/"containers")
    args=parser.parse_args()
    output=args.output.resolve()
    output.mkdir(parents=True,exist_ok=True)
    scanner="aquasec/trivy:0.70.0"
    cache="taskflow-refactoring-trivy-cache"
    subprocess.run(["docker","volume","create",cache],check=True,timeout=30)
    summary=[]
    images=[(name,"taskflow-"+name+":refactor") for name in ("api","migrator","frontend")]
    images.extend([("api-v1","taskflow-api:gateway-v1"),("api-v2","taskflow-api:gateway-v2")])
    for name,image in images:
        inspect=subprocess.run(["docker","image","inspect",image,"--format","{{.Id}}"],capture_output=True,text=True,check=True,timeout=30)
        probe=["docker","run","--rm","--entrypoint","apk",image,"info","-v","brotli-libs","openssl","libssl3","libcrypto3","busybox","busybox-binsh","ssl_client"] if name=="frontend" else ["docker","run","--rm","--entrypoint","dotnet",image,"--list-runtimes"]
        runtime=subprocess.run(probe,capture_output=True,text=True,check=True,timeout=30)
        (output/(name+"-runtime.txt")).write_text(runtime.stdout+runtime.stderr,encoding="utf-8")
        command=["docker","run","--rm","-v","/var/run/docker.sock:/var/run/docker.sock","-v",cache+":/root/.cache/","-v",str(output)+":/reports",scanner,"image","--scanners","vuln","--severity","HIGH,CRITICAL","--format","json","--output","/reports/"+name+".json",image]
        with (output/(name+".log")).open("w",encoding="utf-8") as log:
            result=subprocess.run(command,stdout=log,stderr=log,timeout=900)
        if result.returncode:
            summary.append(dict(image=image,status="FAIL",reason="Scanner failed",exit_code=result.returncode))
        else:
            report=json.loads((output/(name+".json")).read_text(encoding="utf-8"))
            findings=[v for item in report.get("Results",[]) for v in item.get("Vulnerabilities",[])]
            critical=[v for v in findings if v["Severity"]=="CRITICAL" and v.get("FixedVersion")]
            summary.append(dict(image=image,image_id=inspect.stdout.strip(),status="FAIL" if critical else "PASS",gate="No fixable CRITICAL vulnerabilities",high=sum(v["Severity"]=="HIGH" for v in findings),critical=sum(v["Severity"]=="CRITICAL" for v in findings),fixable_critical=len(critical)))
        (output/"summary.json").write_text(json.dumps(summary,indent=2)+"\n",encoding="utf-8")
        print(json.dumps(summary[-1]),flush=True)
    return int(any(x["status"]!="PASS" for x in summary))

if __name__=="__main__":
    raise SystemExit(main())
