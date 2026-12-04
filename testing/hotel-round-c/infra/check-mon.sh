#!/usr/bin/env bash
# On mon: traffic counters, Prometheus target health, firing alerts.
echo "== traffic"
curl -s localhost:9300/metrics | grep -v '^#' | grep -v 'reason="none"'
echo "== targets"
curl -s localhost:9090/api/v1/targets | python3 -c '
import sys, json
t = json.load(sys.stdin)["data"]["activeTargets"]
bad = [x for x in t if x["health"] != "up"]
print(len(t), "targets,", len(bad), "not up")
for x in bad:
    print(" ", x["labels"]["job"], x["labels"].get("instance"), x["health"], x["lastError"][:150])'
echo "== alerts"
curl -s localhost:9090/api/v1/alerts | python3 -c '
import sys, json
for a in json.load(sys.stdin)["data"]["alerts"]:
    l = a["labels"]
    print(" ", a["state"], l["alertname"], {k: v for k, v in l.items() if k in ("host", "service", "db", "cache", "method", "route", "name", "probe", "job", "instance")})'
