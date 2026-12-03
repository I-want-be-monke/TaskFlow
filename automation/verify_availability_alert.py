"""Verify real API availability and log alerts with notification recovery."""
import argparse
from contextlib import ExitStack
from datetime import datetime, timezone
import http.client
import json
from pathlib import Path
import time
import urllib.parse

from taskflow_gateway import Cluster, ROOT
from verify_monitoring import forward, get_json


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile",default="taskflow-gateway-regression")
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    if args.profile != "taskflow-gateway-regression":parser.error("Use the owned regression profile")
    output=args.output
    output.mkdir(parents=True,exist_ok=True)
    cluster=Cluster(args.profile)
    cluster.verify_owner()
    summary=[]

    def save(name,data):
        (output/name).write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")

    with ExitStack() as stack:
        rules_port=stack.enter_context(forward(cluster,"taskflow","taskflow-vmalert-metrics",8880,output))
        logs_port=stack.enter_context(forward(cluster,"taskflow","taskflow-vmalert",8880,output))
        inbox_port=stack.enter_context(forward(cluster,"taskflow","taskflow-alert-receiver",8080,output))
        urls={"rules":f"http://127.0.0.1:{rules_port}","logs":f"http://127.0.0.1:{logs_port}","inbox":f"http://127.0.0.1:{inbox_port}"}

        def verify_lifecycle(name,source,trigger,restore,timeout=210):
            started=datetime.now(timezone.utc)
            transitions=[]
            fingerprint=None
            starts_at=None
            saw_pending=False
            def inspect():
                data=get_json(urls[source]+"/api/v1/rules")
                rules=[r for g in data["data"]["groups"] for r in g["rules"] if r["name"]==name]
                if len(rules)!=1 or rules[0].get("health")!="ok":raise RuntimeError(f"Unhealthy or missing rule {name}")
                rule=rules[0]
                messages=get_json(urls["inbox"]+"/api/notifications")
                events=[a for m in messages if datetime.fromisoformat(m["receivedAt"].replace("Z","+00:00"))>=started
                        for a in m["payload"]["alerts"] if a["labels"].get("alertname")==name]
                transitions.append(dict(utc=datetime.now(timezone.utc).isoformat(),state=rule["state"],notifications=[a["status"] for a in events]))
                save(name+"-transitions.json",transitions)
                save(name+"-notifications.json",messages)
                return rule,events
            initial,_=inspect()
            if initial["state"]!="inactive":raise RuntimeError(f"{name} is not inactive before injection")
            try:
                trigger()
                deadline=time.monotonic()+timeout
                while time.monotonic()<deadline:
                    rule,events=inspect()
                    saw_pending|=rule["state"]=="pending"
                    fired=[a for a in events if a["status"]=="firing"]
                    if rule["state"]=="firing" and fired:
                        fingerprint,starts_at=fired[0]["fingerprint"],fired[0]["startsAt"]
                        break
                    time.sleep(3)
                else:raise RuntimeError(f"{name} did not fire and deliver a webhook")
            finally:
                restore()
            deadline=time.monotonic()+timeout
            while time.monotonic()<deadline:
                rule,events=inspect()
                resolved=[a for a in events if a["status"]=="resolved" and a["fingerprint"]==fingerprint and a["startsAt"]==starts_at]
                if rule["state"]=="inactive" and resolved:break
                time.sleep(3)
            else:raise RuntimeError(f"{name} did not resolve with the matching fingerprint")
            if name=="TaskFlowApiUnavailable" and not saw_pending:raise RuntimeError("Pending phase was not observed")
            result=dict(alert=name,status="PASS",pending_observed=saw_pending,firing_delivered=True,resolved_delivered=True,matching_fingerprint=True)
            summary.append(result)
            save("summary.json",summary)
            print(json.dumps(result),flush=True)

        original=cluster.get("deployment/taskflow-api",namespace="taskflow")["spec"]["replicas"]
        def scale_down():
            cluster.kube("scale","deployment/taskflow-api","--replicas=0",namespace="taskflow")
        def scale_up():
            cluster.kube("scale","deployment/taskflow-api",f"--replicas={original}",namespace="taskflow")
            cluster.rollout("deployment/taskflow-api",namespace="taskflow")
        verify_lifecycle("TaskFlowApiUnavailable","rules",scale_down,scale_up)

        def warnings():
            with forward(cluster,"taskflow","taskflow-api",8080,output) as port:
                for _ in range(12):
                    connection=http.client.HTTPConnection("127.0.0.1",port,timeout=5)
                    try:
                        connection.request("GET","/api/v1/projects")
                        response=connection.getresponse()
                        response.read()
                        if response.status!=401:raise RuntimeError(f"Expected controlled 401, got {response.status}")
                    finally:connection.close()
        verify_lifecycle("TaskFlowExcessiveWarnings","logs",warnings,lambda:None)

        vm_port=stack.enter_context(forward(cluster,"monitoring","vm-single-victoria-metrics-single-server",8428,output))
        vm_url=f"http://127.0.0.1:{vm_port}"
        expressions={
            "postgres": '(max(pg_up{app="taskflow-postgres",namespace="taskflow"}) or vector(0)) * (max(up{app="taskflow-postgres",namespace="taskflow"}) or vector(0))',
            "api-probe": '(max(probe_success{job="taskflow-http-probe"}) or vector(0)) * (max(up{job="taskflow-http-probe"}) or vector(0))',
        }
        def wait_signals(expected):
            deadline=time.monotonic()+120
            while time.monotonic()<deadline:
                data={key:get_json(vm_url+"/api/v1/query?"+urllib.parse.urlencode({"query":expr})) for key,expr in expressions.items()}
                if all(value.get("status")=="success" and value["data"]["result"] and float(value["data"]["result"][0]["value"][1])==expected for value in data.values()):return data
                time.sleep(3)
            raise RuntimeError(f"Database and probe signals did not reach {expected}")
        db=cluster.get("statefulset/taskflow-postgres",namespace="taskflow")
        replicas=db["spec"]["replicas"]
        pvc_before=cluster.get("pvc/data-taskflow-postgres-0",namespace="taskflow")
        try:
            cluster.kube("scale","statefulset/taskflow-postgres","--replicas=0",namespace="taskflow")
            cluster.kube("wait","--for=delete","pod/taskflow-postgres-0","--timeout=90s",namespace="taskflow",timeout=100)
            during=wait_signals(0)
            save("database-signals-down.json",dict(queries=expressions,data=during))
        finally:
            cluster.kube("scale","statefulset/taskflow-postgres",f"--replicas={replicas}",namespace="taskflow")
            cluster.rollout("statefulset/taskflow-postgres",namespace="taskflow")
            cluster.rollout("deployment/taskflow-api",namespace="taskflow")
        after=wait_signals(1)
        save("database-signals-recovered.json",dict(queries=expressions,data=after))
        pvc_after=cluster.get("pvc/data-taskflow-postgres-0",namespace="taskflow")
        if pvc_before["metadata"]["uid"]!=pvc_after["metadata"]["uid"] or pvc_before["spec"]["volumeName"]!=pvc_after["spec"]["volumeName"]:raise RuntimeError("Database PVC identity changed")
        summary.append(dict(check="database-sli-signals",status="PASS",during=0,after=1,pvc_preserved=True))
        save("summary.json",summary)
        print(json.dumps(summary[-1]),flush=True)
    return 0


if __name__=="__main__":
    raise SystemExit(main())
