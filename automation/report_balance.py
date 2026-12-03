"""Build the gateway report only from a completed six-series live verification."""
import argparse
import csv
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
from taskflow_gateway import ROOT

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log",type=Path,default=ROOT/"verification"/"balance-final.log")
    args=parser.parse_args()
    runner=json.loads(args.log.with_suffix(args.log.suffix+".json").read_text(encoding="utf-8-sig"))
    if runner["status"]!="PASS": raise RuntimeError("The live balance check did not pass")
    raw=args.log.read_text(encoding="utf-8-sig")
    match=re.search(r"Журналы: logs/([^\s]+)",raw)
    if not match: raise RuntimeError("Cannot locate this run's evidence")
    stamp=match.group(1)
    folders=[ROOT/"results"/(stamp+"-"+str(i).zfill(2)) for i in range(1,7)]
    summaries=[json.loads((folder/"summary.json").read_text(encoding="utf-8-sig")) for folder in folders]
    if any(s["total"]!=200 or any(s["errors"].values()) for s in summaries): raise RuntimeError("A required 200-request series is incomplete or failed")
    shared=json.loads((ROOT/"logs"/stamp/"shared-state.json").read_text(encoding="utf-8-sig"))
    if len(shared["authenticated_reads"]["v1"])<2 or not shared["authenticated_reads"]["v2"] or not shared["deleted"]: raise RuntimeError("Shared-state smoke is incomplete")
    one=sum(s["versions"]["v1"]["count"] for s in summaries)
    two=sum(s["versions"]["v2"]["count"] for s in summaries)
    rows=[]
    latencies=[]
    for i,(folder,s) in enumerate(zip(folders,summaries),1):
        a,b=s["versions"]["v1"],s["versions"]["v2"]
        rows.append(f"| {i} | 200 | {a['count']} | {a['percent']:.1f}% | {b['count']} | {b['percent']:.1f}% | 0 | {s['duration_seconds']:.3f} |")
        with (folder/"requests.csv").open(encoding="utf-8-sig",newline="") as stream:
            requests=list(csv.DictReader(stream))
        if len(requests)!=200 or any(r["status"]!="200" or r["result"] not in ("v1","v2") for r in requests): raise RuntimeError("Raw CSV does not match the successful summary")
        latencies.extend(float(r["elapsed_ms"]) for r in requests)
    latencies.sort()
    aggregate=dict(status="PASS",run=stamp,total=1200,v1=one,v2=two,v1_percent=100*one/1200,v2_percent=100*two/1200,errors=0,mean_ms=sum(latencies)/len(latencies),p95_ms=latencies[int(.95*len(latencies))-1],series=[str(f.relative_to(ROOT)) for f in folders])
    (ROOT/"verification"/"balance-aggregate.json").write_text(json.dumps(aggregate,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    report="# Gateway traffic distribution\n\n"+"\n".join(rows)+"\n"
    (ROOT/"verification"/"traffic-distribution.md").write_text(report,encoding="utf-8")
    print(json.dumps(aggregate,ensure_ascii=False))

if __name__=="__main__":main()
