"""Signals for round C incidents C7-C17. Usage: python calib_extra.py <window e.g. 10m>
Prometheus signals plus two read-only shell checks on the VMs (nginx status counts)."""
import subprocess
import sys

import prom

w = sys.argv[1] if len(sys.argv) > 1 else "10m"
Q = {
    "C8 frontend open fds": 'process_open_fds{service="frontend"}',
    "C8 frontend goroutines": 'go_goroutines{service="frontend"}',
    "C10 user-db connections": 'mongodb_ss_connections{db="user", conn_type="current"}',
    "C10 vps3 MB available": 'node_memory_MemAvailable_bytes{host="vps3"} / 1e6',
    "C11 reservation results": f'sum by (result) (increase(hotel_business_events_total{{event="make_reservation"}}[{w}]))',
    "C11 profile calls/s": f'sum(rate(grpc_server_requests_total{{service="profile"}}[{w}]))',
    "C16 panics": f'sum by (service, method) (increase(app_panics_total[{w}]))',
    "alerts firing": 'ALERTS{alertstate="firing"}',
}
for name, q in Q.items():
    try:
        rows = prom.q(q)
    except Exception as e:  # noqa: BLE001
        print(f"{name}: error {e}")
        continue
    if name == "alerts firing":
        print(name + ":", sorted({r["metric"].get("alertname", "") + "/" + (r["metric"].get("service") or r["metric"].get("name")
                                  or r["metric"].get("probe") or r["metric"].get("host") or "") for r in rows}))
        continue
    vals = [(",".join(f"{k}={v}" for k, v in r["metric"].items() if k not in ("__name__", "job", "instance", "role")),
             r["value"][1][:8]) for r in rows]
    print(f"{name}: {vals}")

mins = int(w.rstrip("m")) if w.endswith("m") else 10


def sh(vm, cmd):
    r = subprocess.run(["multipass", "exec", vm, "--", "bash", "-c", cmd], capture_output=True, text=True, timeout=60)
    return (r.stdout or r.stderr).strip()


print("C7/C9 nginx status counts (last %d min):" % mins,
      sh("vps1", f"sudo awk -v t=\"$(date -u -d '-{mins} min' +%Y-%m-%dT%H:%M:%S)\" "
                 "'{{ts=substr($2,2,19)}} ts>=t && $4 !~ /^\/partner/ {{print $6}}' /var/log/nginx/hotel_access.log | sort | uniq -c | sort -rn | head -6 | tr '\\n' ' '"))
print("C7 nginx upstream errors (last 200 lines):",
      sh("vps1", "sudo tail -200 /var/log/nginx/hotel_error.log | grep -v 9300 | grep -c upstream"))
