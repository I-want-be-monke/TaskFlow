"""Verify repeat strategies installation without replacing data, secrets or shared keys."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from taskflow_gateway import Cluster, ROOT, run, wait_until

PROFILE="taskflow-strategies-regression"
NS="taskflow-strategies"

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=ROOT/"verification"/"strategies-reinstall")
    parser.add_argument("--keep-profile",action="store_true")
    args=parser.parse_args()
    out=args.output.resolve()
    out.mkdir(parents=True,exist_ok=True)
    c=Cluster(PROFILE)
    def save(name,data):
        (out/name).write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    def sql(statement):
        return c.kube("exec","statefulset/taskflow-postgres","-c","postgres","--","psql","-U","taskflow_bootstrap","-d","taskflow","-qAt","-c",statement,namespace=NS)
    def database_ready():
        try:return sql("SELECT 1;")=="1"
        except RuntimeError:return False
    def fingerprint():
        value={}
        value["pvc"]={p["metadata"]["name"]:dict(uid=p["metadata"]["uid"],volume=p["spec"].get("volumeName")) for p in c.get("pvc",namespace=NS)["items"]}
        value["secrets"]={p["metadata"]["name"]:dict(uid=p["metadata"]["uid"],sha256=hashlib.sha256(json.dumps(p.get("data",{}),sort_keys=True).encode()).hexdigest()) for p in c.get("secrets",namespace=NS)["items"]}
        for key,query in {
            "data_protection_sha256":"SELECT id,friendly_name,xml FROM data_protection_keys ORDER BY id;",
            "projects":"SELECT row_to_json(p)::text FROM projects p ORDER BY id;",
        }.items():
            value[key]=hashlib.sha256(sql(query).encode()).hexdigest()
        return value
    def pods():
        result={}
        for name in ("rolling","blue","green","shadow"):
            d=c.get("deployment/taskflow-"+name,namespace=NS)
            selector=",".join(k+"="+v for k,v in d["spec"]["selector"]["matchLabels"].items())
            result[name]=sorted(p["metadata"]["uid"] for p in c.get("pods","-l",selector,namespace=NS)["items"] if not p["metadata"].get("deletionTimestamp") and any(x.get("type")=="Ready" and x.get("status")=="True" for x in p.get("status",{}).get("conditions",[])))
        return result
    try:
        state=run("minikube","-p",PROFILE,"status",optional=True)
        if state is None:
            run("minikube","-p",PROFILE,"start","--keep-context","--wait-timeout=360s",timeout=600,show=True)
        wait_until(database_ready,"PostgreSQL did not recover after starting the owned profile",180)
        wait_until(lambda:all(len(value)>=2 for value in pods().values()),"The four strategies deployments did not recover two ready pods each",180)
        before=fingerprint()
        old_pods=pods()
        job_before=c.get("job/taskflow-migrator",namespace=NS)["metadata"]["uid"]
        save("before.json",dict(durable=before,pods=old_pods,migrator_job_uid=job_before))
        command=[sys.executable,"-X","utf8",str(ROOT/"kubernetes/strategies/demo.py"),"setup","--profile",PROFILE,"--reuse-images","--output",str(out/"setup")]
        with (out/"setup.log").open("w",encoding="utf-8") as log:
            result=subprocess.run(command,cwd=ROOT,stdout=log,stderr=log,timeout=900)
        if result.returncode:raise RuntimeError("Repeat setup failed; see setup.log")
        after=fingerprint()
        new_pods=pods()
        job_after=c.get("job/taskflow-migrator",namespace=NS)["metadata"]["uid"]
        save("after.json",dict(durable=after,pods=new_pods,migrator_job_uid=job_after))
        if after!=before:raise RuntimeError("Repeat setup changed PVC, Secret, Data Protection keys or project data")
        if job_before==job_after:raise RuntimeError("The migration Job was not executed again")
        if any(len(old_pods[name])<2 or len(new_pods[name])<2 or set(old_pods[name])&set(new_pods[name]) for name in old_pods):
            raise RuntimeError("A deployment did not replace its ready pods on repeat setup")
        summary=dict(status="PASS",durable_objects_unchanged=True,project_data_unchanged=True,migrator_job_recreated=True,all_four_deployments_restarted=True)
        save("summary.json",summary)
        print(json.dumps(summary),flush=True)
        return 0
    except Exception as error:
        save("summary.json",dict(status="FAIL",error=str(error)))
        raise
    finally:
        if not args.keep_profile:
            run("minikube","-p",PROFILE,"stop",timeout=180,show=True)

if __name__=="__main__":raise SystemExit(main())
