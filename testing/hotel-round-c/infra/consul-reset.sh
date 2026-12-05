#!/usr/bin/env bash
# On vps1: remove every srv-* registration from the Consul agent (services re-register on restart).
curl -s localhost:8500/v1/agent/services | python3 -c '
import sys, json
for k, v in json.load(sys.stdin).items():
    if v["Service"].startswith("srv-"):
        print(k)' | while read -r id; do curl -s -X PUT "localhost:8500/v1/agent/service/deregister/$id"; done
rm -f "$0"
echo "deregistered"
