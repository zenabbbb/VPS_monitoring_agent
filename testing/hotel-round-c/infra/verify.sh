#!/usr/bin/env bash
# Quick end-to-end check, run on vps1.
echo "== consul health"
curl -s localhost:8500/v1/health/state/any | python3 -c '
import sys, json
for c in json.load(sys.stdin):
    print(c["ServiceName"] or c["Name"], c["Status"])' | sort | uniq -c
echo "== site through nginx"
curl -s -o /dev/null -w 'home %{http_code}\n' localhost/
curl -s -w ' <- search %{http_code}\n' 'localhost/hotels?inDate=2015-04-10&outDate=2015-04-12&lat=38.0235&lon=-122.095' | cut -c1-200
curl -s -w ' <- recommendations %{http_code}\n' 'localhost/recommendations?require=rate&lat=38.0235&lon=-122.095' | cut -c1-200
curl -s -X POST -w ' <- login %{http_code}\n' 'localhost/user?username=Cornell_1&password=1111111111'
curl -s -X POST -w ' <- reserve %{http_code}\n' 'localhost/reservation?inDate=2015-04-10&outDate=2015-04-12&hotelId=5&customerName=Cornell_1&username=Cornell_1&password=1111111111&number=1'
curl -s -w ' <- review %{http_code}\n' 'localhost/review?username=Cornell_1&password=1111111111&hotelId=1' | cut -c1-150
curl -s -w ' <- restaurants %{http_code}\n' 'localhost/restaurants?username=Cornell_1&password=1111111111&hotelId=1' | cut -c1-150
echo "== metrics"
for p in 9080 9082; do curl -s localhost:$p/metrics | grep -c '^grpc_\|^http_' ; done
