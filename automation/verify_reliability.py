"""Controlled recovery checks in the explicitly owned regression cluster."""
import argparse
from datetime import datetime, timezone
import hashlib
from http.cookies import SimpleCookie
import json
from pathlib import Path
import secrets
import socket
import time
from types import SimpleNamespace
from uuid import uuid4

from taskflow_gateway import Cluster, NAMESPACE, ROOT, forward, install, run, verify_route, wait_until


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", default="taskflow-gateway-regression")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--reinstall", action="store_true")
    parser.add_argument("--restart-cluster", action="store_true")
    parser.add_argument("--request-interval", type=float, default=.75,
                        help="Protected requests are paced below the unchanged 100/minute user budget.")
    args = parser.parse_args()
    if not .65 <= args.request_interval <= 5:
        parser.error("--request-interval must be between .65 and 5 seconds")
    if args.profile != "taskflow-gateway-regression":
        parser.error("Fault injection is restricted to taskflow-gateway-regression")
    evidence = args.output or ROOT / "verification" / ("recovery-"+datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ"))
    evidence.mkdir(parents=True,exist_ok=True)
    cluster = Cluster(args.profile)
    cluster.verify_owner()
    results = []

    def save(name, data):
        (evidence/name).write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")

    def require(value,message):
        if not value:
            raise RuntimeError(message)

    def step(name, action):
        print(f"Starting {name}",flush=True)
        try:
            result=dict(check=name,status="PASS",detail=action())
        except Exception as error:
            result=dict(check=name,status="FAIL",error=str(error))
        results.append(result)
        save("summary.json",results)
        print(json.dumps(result,ensure_ascii=False),flush=True)
        require(result["status"] == "PASS",f"Recovery stage {name} failed")

    def durable_state():
        state={}
        for ns in ("taskflow-gateway","taskflow","monitoring"):
            items=cluster.get("pvc",namespace=ns)["items"]
            state[ns+"/pvc"]={v["metadata"]["name"]:dict(uid=v["metadata"]["uid"],volume=v["spec"].get("volumeName")) for v in items}
            items=cluster.get("secret",namespace=ns)["items"]
            state[ns+"/secrets"]={v["metadata"]["name"]:dict(uid=v["metadata"]["uid"],sha256=hashlib.sha256(json.dumps(v.get("data",{}),sort_keys=True).encode()).hexdigest()) for v in items if v["type"] != "helm.sh/release.v1"}
        keys=cluster.kube("exec","statefulset/taskflow-postgres","-c","postgres","--","psql","-U","taskflow_bootstrap","-d","taskflow","-qAt","-c","SELECT id, friendly_name, xml FROM data_protection_keys ORDER BY id;")
        state["data-protection-sha256"]=hashlib.sha256(keys.encode()).hexdigest()
        return state

    def database_ready():
        result=cluster.kube("exec","statefulset/taskflow-postgres","-c","postgres","--","psql","-U","taskflow_bootstrap","-d","taskflow","-qAt","-c","SELECT 1;",optional=True,timeout=20)
        return result=="1"
    wait_until(database_ready,"PostgreSQL did not recover after starting the owned profile",180)
    original=durable_state()
    save("durable-before.json",original)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0))
        port=listener.getsockname()[1]
    cookies=SimpleCookie()
    client=None
    last_request=0.0
    paced_requests=[]

    def pace():
        nonlocal last_request
        delay=args.request_interval-(time.monotonic()-last_request)
        if delay>0:
            time.sleep(delay)
        last_request=time.monotonic()
        paced_requests.append(datetime.now(timezone.utc).isoformat())
        save("request-pacing.json",dict(interval_seconds=args.request_interval,request_times=paced_requests))

    def call(path,status=200,method="GET",data=None,token=None):
        pace()
        headers={"Cookie":"; ".join(f"{k}={v.value}" for k,v in cookies.items())}
        if token:
            headers["X-XSRF-TOKEN"]=token
        response=client.request("/api/v1/"+path,method,data,headers)
        for key,value in response.headers:
            if key.lower()=="set-cookie":cookies.load(value)
        require(response.status==status,f"{method} {path}: expected {status}, got {response.status}")
        return response

    proxy=verify_route(cluster,evidence)
    with forward(cluster,proxy,port,evidence) as active:
        client=active
        token=call("auth/antiforgery").json()["requestToken"]
        call("auth/register",201,"POST",dict(userName="recovery-"+uuid4().hex[:12],password="Aa7!"+secrets.token_hex(16)),token)
        token=call("auth/antiforgery").json()["requestToken"]
        title="Recovery "+uuid4().hex[:12]
        project=call("projects",201,"POST",dict(name=title,description="Isolated recovery regression"),token).json()
        path="projects/"+project["id"]

        def shared_read():
            seen={"v1":set(),"v2":set()}
            for _ in range(100):
                response=call(path)
                data=response.json()
                require(data["id"]==project["id"] and data["name"]==title,"Project changed across replicas")
                seen[response.version].add(response.pod)
                if len(seen["v1"])>=2 and seen["v2"]:return {k:sorted(v) for k,v in seen.items()}
            raise RuntimeError("The preserved session did not reach both releases and two v1 replicas")

        step("shared-session-before",shared_read)

        def pod_recovery():
            pods=cluster.get("pods","-l","app.kubernetes.io/version=v1")["items"]
            victim=pods[0]["metadata"]
            cluster.kube("delete","pod/"+victim["name"],"--wait=false")
            for _ in range(30):call(path)
            cluster.rollout("deployment/taskflow-v1")
            replacement=cluster.get("pods","-l","app.kubernetes.io/version=v1")["items"]
            require(all(p["metadata"]["uid"]!=victim["uid"] for p in replacement),"Old pod UID is still present")
            return dict(deleted=victim["name"],reads_without_errors=30,session=shared_read())

        step("application-pod-recovery",pod_recovery)

        def version_outage():
            try:
                cluster.kube("scale","deployment/taskflow-v2","--replicas=0")
                wait_until(lambda:not cluster.get("pods","-l","app.kubernetes.io/version=v2")["items"],"v2 pods were not terminated",90)
                statuses={}
                for _ in range(100):
                    pace()
                    response=client.request("/api/v1/"+path,headers={"Cookie":"; ".join(f"{k}={v.value}" for k,v in cookies.items())})
                    require(response.status in (200,503),f"Unexpected status {response.status} during v2 outage")
                    if response.status==200:require(response.version=="v1","Unavailable v2 still answered")
                    statuses[str(response.status)]=statuses.get(str(response.status),0)+1
                require(statuses.get("200",0)>0 and statuses.get("503",0)>0,"Expected healthy v1 and failed weighted v2 backend")
            finally:
                cluster.kube("scale","deployment/taskflow-v2","--replicas=2")
                cluster.rollout("deployment/taskflow-v2")
            return dict(during_outage=statuses,after_recovery=shared_read(),behavior="Weighted backends do not automatically fail over; the unavailable backend returns 503")

        step("one-release-unavailable",version_outage)

        def database_outage():
            try:
                cluster.kube("scale","statefulset/taskflow-postgres","--replicas=0")
                cluster.kube("wait","--for=delete","pod/taskflow-postgres-0","--timeout=90s",timeout=100)
                def no_ready_endpoints():
                    slices=cluster.get("endpointslices")["items"]
                    return not any(e.get("conditions",{}).get("ready") for s in slices if s["metadata"].get("labels",{}).get("kubernetes.io/service-name") in ("taskflow-v1","taskflow-v2") for e in s.get("endpoints",[]))
                wait_until(no_ready_endpoints,"Unready API endpoints were not removed",90)
                pod=cluster.get("pods","-l","app.kubernetes.io/version=v1")["items"][0]["metadata"]["name"]
                live=cluster.kube("exec",pod,"-c","api","--","curl","-s","-o","/dev/null","-w","%{http_code}","http://127.0.0.1:8080/health/live")
                ready=cluster.kube("exec",pod,"-c","api","--","curl","-s","-o","/dev/null","-w","%{http_code}","http://127.0.0.1:8080/health/kubernetes-ready")
                require(live=="200" and ready=="503",f"Health statuses live={live}, ready={ready}")
                gateway_statuses=[]
                def gateway_unready():
                    try:
                        response=client.request("/api/v1/"+path,headers={"Cookie":"; ".join(f"{k}={v.value}" for k,v in cookies.items())},timeout=20)
                    except TimeoutError:
                        gateway_statuses.append("timeout-during-endpoint-propagation")
                        save("gateway-during-database-outage.json",dict(statuses=gateway_statuses,liveness=live,readiness=ready))
                        return False
                    gateway_statuses.append(response.status)
                    save("gateway-during-database-outage.json",dict(statuses=gateway_statuses,liveness=live,readiness=ready))
                    return response.status==503
                # EndpointSlice changes must propagate through the controller to Envoy.
                wait_until(gateway_unready,"Gateway did not reject requests after all API endpoints became unready",45)
                save("gateway-during-database-outage.json",dict(statuses=gateway_statuses,liveness=live,readiness=ready))
            finally:
                cluster.kube("scale","statefulset/taskflow-postgres","--replicas=1")
                cluster.rollout("statefulset/taskflow-postgres")
                for version in ("v1","v2"):cluster.rollout("deployment/taskflow-"+version)
            return dict(liveness=live,readiness=ready,session=shared_read())

        step("database-outage-and-recovery",database_outage)

        if args.reinstall:
            def reinstall():
                folder=evidence/"reinstall"
                folder.mkdir(exist_ok=True)
                with socket.socket() as listener:
                    listener.bind(("127.0.0.1",0))
                    install_port=listener.getsockname()[1]
                install(cluster,SimpleNamespace(cpus=4,memory=4096,port=install_port),folder)
                current=durable_state()
                save("durable-after-reinstall.json",current)
                require(current==original,"PVC, Secret or Data Protection keys changed during reinstall")
                return dict(durable_objects_unchanged=True,session=shared_read())
            step("repeat-install",reinstall)

    if args.restart_cluster:
        step("cluster-stop",lambda:run(*cluster.minikube,"stop",timeout=180,show=True))
        step("cluster-start",lambda:run(*cluster.minikube,"start","--keep-context","--wait-timeout=360s",timeout=600,show=True))
        cluster.rollout("statefulset/taskflow-postgres")
        for version in ("v1","v2"):cluster.rollout("deployment/taskflow-"+version)
        proxy=verify_route(cluster,evidence)
        with forward(cluster,proxy,port,evidence) as active:
            client=active
            step("session-after-cluster-restart",shared_read)
            current=durable_state()
            save("durable-after-restart.json",current)
            require(current==original,"Durable objects changed after Minikube restart")
            step("durability-after-cluster-restart",lambda:dict(unchanged=True))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
