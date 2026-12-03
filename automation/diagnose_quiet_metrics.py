"""Capture raw live no-traffic semantics without changing the application."""
import json
import urllib.parse
from taskflow_gateway import Cluster, ROOT
from verify_monitoring import forward, get_json
out=ROOT/"verification"/"quiet-diagnostic"
out.mkdir(exist_ok=True)
c=Cluster("taskflow-gateway-regression")
with forward(c,"monitoring","vm-single-victoria-metrics-single-server",8428,out) as port:
    selector='http_requests_received_total{app="taskflow-api",namespace="taskflow-gateway",endpoint!~"/health/.*|/metrics"}'
    expressions=[selector,"sum(increase("+selector+"[1m]))","1-(sum(increase("+selector[:-1]+',code=~"5.."}[1m])) or vector(0))/(sum(increase('+selector+"[1m])) > 0)"]
    data=[dict(query=q,result=get_json("http://127.0.0.1:"+str(port)+"/api/v1/query?"+urllib.parse.urlencode({"query":q}))) for q in expressions]
    (out/"samples.json").write_text(json.dumps(data,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(data,indent=2))
