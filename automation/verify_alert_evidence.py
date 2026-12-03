"""Validate exact runtime alert lifecycles without locale-dependent JSON dates."""
import argparse
from contextlib import ExitStack
from datetime import datetime
import json
from pathlib import Path
import time

from taskflow_gateway import Cluster
from verify_monitoring import forward, get_json

REQUIRED={"TaskFlowHighHttp5xxRate","TaskFlowHighLatency","TaskFlowHighProcessMemory","TaskFlowFrequentGen2Gc"}


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z","+00:00"))


def validate(folder,rules_url,inbox_url):
    def read(name):return json.loads((folder/name).read_text(encoding="utf-8-sig"))
    def save(name,data):(folder/name).write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    started=timestamp(read("run-start.json")["startedAt"])
    baseline=[r for g in read("rules-baseline.json")["data"]["groups"] for r in g["rules"]]
    if len(baseline)!=5 or any(r["health"]!="ok" or r["state"]!="inactive" for r in baseline):raise RuntimeError("Baseline rules were not healthy and inactive")
    transitions=read("rule-transitions.json")
    for name in REQUIRED:
        states=[entry["states"].get(name) for entry in transitions]
        if "pending" not in states or "firing" not in states or states.index("pending")>=states.index("firing"):raise RuntimeError("Missing ordered Pending/Firing states: "+name)
    def events(messages):
        return [a for m in messages if timestamp(m["receivedAt"])>=started for a in m["payload"]["alerts"] if a["labels"].get("alertname") in REQUIRED]
    firing=[a for a in events(read("notifications-firing.json")) if a["status"]=="firing"]
    if {a["labels"]["alertname"] for a in firing}!=REQUIRED:raise RuntimeError("Missing current FIRING notifications")
    expected={(a["labels"]["alertname"],a["fingerprint"],timestamp(a["startsAt"])) for a in firing}
    values={}
    for metric,threshold in (("rss",384*1024*1024),("gen2_rate",.5),("http5xx_ratio",.05),("slow_ratio",.05)):
        data=read("metric-"+metric+".json")["data"]["result"]
        value=max(float(sample["value"][1]) for sample in data)
        if not value>threshold:raise RuntimeError("The recorded real metric did not exceed its threshold: "+metric)
        values[metric]=dict(observed=value,threshold=threshold)
    deadline=time.monotonic()+240
    while time.monotonic()<deadline:
        rules=get_json(rules_url+"/api/v1/rules")
        messages=get_json(inbox_url+"/api/notifications")
        save("rules-recovery-last.json",rules)
        save("notifications-recovery-last.json",messages)
        current=[r for g in rules["data"]["groups"] for r in g["rules"]]
        resolved={(a["labels"]["alertname"],a["fingerprint"],timestamp(a["startsAt"])) for a in events(messages) if a["status"]=="resolved"}
        if expected<=resolved and len(current)==5 and all(r["health"]=="ok" and r["state"]=="inactive" for r in current):
            save("rules-recovered.json",rules)
            save("notifications-recovered.json",messages)
            result=dict(status="PASS",alerts=[dict(name=name,status="PASS",pending=True,firing=True,resolved=True,matching_fingerprint=True) for name in sorted(REQUIRED)],metrics=values,all_five_rules_recovered=True)
            save("validation.json",result)
            print(json.dumps(result),flush=True)
            return 0
        time.sleep(3)
    raise RuntimeError("Current notifications did not resolve with matching fingerprints, or rules did not recover")


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence",type=Path,required=True)
    parser.add_argument("--profile",default="taskflow-gateway-regression")
    parser.add_argument("--rules")
    parser.add_argument("--inbox")
    args=parser.parse_args()
    try:
        if args.rules and args.inbox:return validate(args.evidence,args.rules,args.inbox)
        if args.rules or args.inbox:parser.error("Supply both endpoint URLs or neither")
        cluster=Cluster(args.profile)
        with ExitStack() as stack:
            rp=stack.enter_context(forward(cluster,"taskflow","taskflow-vmalert-metrics",8880,args.evidence))
            ip=stack.enter_context(forward(cluster,"taskflow","taskflow-alert-receiver",8080,args.evidence))
            return validate(args.evidence,f"http://127.0.0.1:{rp}",f"http://127.0.0.1:{ip}")
    except Exception as error:
        (args.evidence/"validation.json").write_text(json.dumps(dict(status="FAIL",error=str(error)),indent=2)+"\n",encoding="utf-8")
        raise


if __name__=="__main__":
    raise SystemExit(main())
