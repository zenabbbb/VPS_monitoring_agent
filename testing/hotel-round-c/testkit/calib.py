"""Print the signals that show whether a round C bug has any effect. Usage: python calib.py <window e.g. 10m>"""
import sys

import prom

w = sys.argv[1] if len(sys.argv) > 1 else "10m"
Q = {
    "C1 search goroutines now": 'go_goroutines{service="search"}',
    "C1 search RSS MB": 'process_resident_memory_bytes{service="search"} / 1e6',
    "C1 search goroutine growth": f'delta(go_goroutines{{service="search"}}[{w}])',
    "C2 panics by service": f'sum by (service, method) (increase(app_panics_total[{w}]))',
    "C2 cache errors": f'sum by (service) (increase(cache_requests_total{{result="error"}}[{w}]))',
    "C4 frontend 5xx by route": f'sum by (route, code) (increase(http_requests_total{{service="frontend", code=~"5.."}}[{w}]))',
    "C4 frontend p99 by route": f'histogram_quantile(0.99, sum by (route, le) (rate(http_request_duration_seconds_bucket{{service="frontend"}}[{w}])))',
    "C5 rate cache hit ratio": f'sum(rate(cache_requests_total{{service="rate", result="hit"}}[{w}])) / sum(rate(cache_requests_total{{service="rate"}}[{w}]))',
    "C5 rate-db ops/s": f'sum(rate(mongodb_ss_opcounters{{db="rate"}}[{w}]))',
    "alerts firing": 'ALERTS{alertstate="firing"}',
}
for name, q in Q.items():
    try:
        rows = prom.q(q)
    except Exception as e:  # noqa: BLE001
        print(f"{name}: error {e}")
        continue
    if name == "alerts firing":
        print(name + ":", sorted({r["metric"].get("alertname", "") + "/" + (r["metric"].get("service") or r["metric"].get("name") or r["metric"].get("probe") or r["metric"].get("host") or "") for r in rows}))
        continue
    vals = [(",".join(f"{k}={v}" for k, v in r["metric"].items() if k not in ("__name__", "job", "instance", "role")), r["value"][1][:8]) for r in rows]
    print(f"{name}: {vals}")
