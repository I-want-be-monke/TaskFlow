"""Execute the preserved metrics and slo entry points against the owned live cluster."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
from taskflow_gateway import Cluster, PROJECT, ROOT
from verify_monitoring import forward

c=Cluster("taskflow-gateway-regression")
c.verify_owner()
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument("--output",type=Path,default=ROOT/"verification"/"observability-scenarios")
out=parser.parse_args().output
out.mkdir(parents=True,exist_ok=True)
env=dict(os.environ)
env["PATH"]=str(Path(c.kubectl[0]).parent)+os.pathsep+env["PATH"]
results=[]
with forward(c,"monitoring","vm-single-victoria-metrics-single-server",8428,out) as vm, forward(c,"monitoring","vm-single-victoria-metrics-agent",8429,out) as agent:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0))
        api=listener.getsockname()[1]
    commands=[
        ("metrics",["pwsh","-NoProfile","-File",str(PROJECT/"kubernetes"/"metrics"/"Show-Metrics.ps1"),"-MinikubeProfile",c.profile,"-PauseSeconds","0","-VmUrl",f"http://127.0.0.1:{vm}","-AgentUrl",f"http://127.0.0.1:{agent}"]),
        ("slo",["pwsh","-NoProfile","-File",str(PROJECT/"kubernetes"/"slo"/"Run-Scenario.ps1"),"-MinikubeProfile",c.profile,"-ApiUrl",f"http://127.0.0.1:{api}","-VmUrl",f"http://127.0.0.1:{vm}","-DownSeconds","60"]),
    ]
    for name,command in commands:
        with (out/(name+".log")).open("w",encoding="utf-8") as log:
            process=subprocess.run(command,cwd=ROOT,env=env,stdout=log,stderr=log,timeout=900)
        results.append(dict(check=name,status="PASS" if process.returncode==0 else "FAIL",exit_code=process.returncode))
        (out/"summary.json").write_text(json.dumps(results,indent=2)+"\n",encoding="utf-8")
        print(json.dumps(results[-1]),flush=True)
        if process.returncode: raise SystemExit(process.returncode)
