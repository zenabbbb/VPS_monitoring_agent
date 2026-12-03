"""Signals for the build-1 bugs (C5, C7, C8, C9, C11, C13, A geo, B recommendation). Usage: python calib1.py <window e.g. 10m>"""
import sys

import prom

w = sys.argv[1] if len(sys.argv) > 1 else "10m"
Q = {
    "C5 rate cache hit ratio": f'sum(rate(cache_requests_total{{service="rate", result="hit"}}[{w}])) / sum(rate(cache_requests_total{{service="rate"}}[{w}]))',
    "C5 rate-db ops/s": f'sum(rate(mongodb_ss_opcounters{{db="rate"}}[{w}]))',
    "C7/C9 visitor failures by reason": f'sum by (action, reason) (increase(sim_action_failures_total{{reason!="none"}}[{w}]))',
    "C7/C9 visitor actions": f'sum by (action) (increase(sim_actions_total[{w}]))',
    "C9 frontend 429 by route": f'sum by (route) (increase(http_requests_total{{service="frontend", code="429"}}[{w}]))',
    "C9 frontend requests/s max (1m)": f'max_over_time(sum(rate(http_requests_total{{service="frontend"}}[1m]))[{w}:30s])',
    "C8 frontend open fds": 'process_open_fds{service="frontend"}',
    "C8 frontend goroutines": 'go_goroutines{service="frontend"}',
    "C8 frontend RSS MB": 'process_resident_memory_bytes{service="frontend"} / 1e6',
    "C8 fds growth/s (15m)": 'deriv(process_open_fds{service="frontend"}[15m])',
    "C8 RSS growth B/s (15m)": 'deriv(process_resident_memory_bytes{service="frontend"}[15m])',
    "C11 /hotels p95 response bytes": f'histogram_quantile(0.95, sum by (le) (rate(http_response_size_bytes_bucket{{service="frontend", route=~".*hotels.*"}}[{w}])))',
    "C11 profile calls/s": f'sum(rate(grpc_server_request_duration_seconds_count{{service="profile"}}[{w}]))',
    "C13 reservation p95 s (max of 1m)": f'max_over_time(histogram_quantile(0.95, sum by (le) (rate(grpc_server_request_duration_seconds_bucket{{service="reservation"}}[1m])))[{w}:30s])',
    "C13 frontend p95 s (max of 1m)": f'max_over_time(histogram_quantile(0.95, sum by (le) (rate(http_request_duration_seconds_bucket{{service="frontend"}}[1m])))[{w}:30s])',
    "A geo panics": f'sum by (service, method) (increase(app_panics_total{{service="geo"}}[{w}]))',
    "A search/frontend errors": f'sum by (service, method) (increase(grpc_server_requests_total{{service=~"geo|search", code!="OK"}}[{w}]))',
    "B recommendation calls/s": f'sum(rate(grpc_server_request_duration_seconds_count{{service="recommendation"}}[{w}]))',
    "alerts firing": 'ALERTS{alertstate="firing"}',
}
for name, q in Q.items():
    try:
        rows = prom.q(q)
    except Exception as e:  # noqa: BLE001
        print(f"{name}: error {e}")
        continue
    if name == "alerts firing":
        print(name + ":", sorted({r["metric"].get("alertname", "") + "/" + (r["metric"].get("service") or r["metric"].get("action") or r["metric"].get("name") or r["metric"].get("probe") or r["metric"].get("host") or "") for r in rows}))
        continue
    vals = [(",".join(f"{k}={v}" for k, v in r["metric"].items() if k not in ("__name__", "job", "instance", "role")), r["value"][1][:8]) for r in rows]
    print(f"{name}: {vals}")
