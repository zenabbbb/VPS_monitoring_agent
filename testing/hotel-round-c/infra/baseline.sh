#!/usr/bin/env bash
# On mon: print baseline values of the expressions the alerts use.
q() { curl -s localhost:9090/api/v1/query --data-urlencode "query=$1" | python3 -c '
import sys, json
r = json.load(sys.stdin)["data"]["result"]
for x in r:
    l = x["metric"]; v = float(x["value"][1])
    key = " ".join(f"{k}={l[k]}" for k in ("host","service","db","cache","method","route","name") if k in l)
    print(f"   {v:12.3f}  {key}")'; }
echo "== mongo ops/s by db";          q 'sum by (db) (rate(mongodb_ss_opcounters[2m]))'
echo "== mongo scanned docs/s";       q 'rate(mongodb_ss_metrics_queryExecutor_scannedObjects[2m])'
echo "== mongo connections current";  q 'mongodb_ss_connections{conn_type="current"}'
echo "== cache hit ratio";            q 'sum by (cache) (rate(memcached_commands_total{command="get",status="hit"}[2m])) / sum by (cache) (rate(memcached_commands_total{command="get"}[2m]))'
echo "== cache evictions/s";          q 'rate(memcached_items_evicted_total[2m])'
echo "== http p95 s";                 q 'histogram_quantile(0.95, sum by (route, le) (rate(http_request_duration_seconds_bucket[2m])))'
echo "== grpc p95 s";                 q 'histogram_quantile(0.95, sum by (service, method, le) (rate(grpc_server_request_duration_seconds_bucket[2m])))'
echo "== grpc errors/s";              q 'sum by (service, method, code) (rate(grpc_server_requests_total{code!="OK"}[2m]))'
echo "== error logs 5m";              q 'sum by (service) (increase(app_log_messages_total{level=~"error|fatal|panic"}[5m]))'
echo "== in flight";                  q 'sum by (service) (requests_in_flight)'
echo "== RSS MB";                     q 'process_resident_memory_bytes{job="hotel"} / 1e6'
echo "== mem available %";            q '100 * node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes'
echo "== resp size p95";              q 'histogram_quantile(0.95, sum by (route, le) (rate(http_response_size_bytes_bucket[5m])))'
