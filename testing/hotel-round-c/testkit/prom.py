"""Query Prometheus on mon from this PC.  python prom.py '<promql>'   |   python prom.py fired 70m"""
import json
import sys
import urllib.parse
import urllib.request

URL = "http://10.97.0.215:9090/api/v1/query?query="


def q(expr):
    with urllib.request.urlopen(URL + urllib.parse.quote(expr), timeout=30) as r:
        return json.load(r)["data"]["result"]


if __name__ == "__main__":
    if sys.argv[1] == "firing":
        res = q('ALERTS{alertstate="firing"}')
        print(len(res), "firing now")
        for x in res:
            print("  ", {k: v for k, v in x["metric"].items() if k not in ("__name__", "alertstate", "severity")})
    elif sys.argv[1] == "fired":
        w = sys.argv[2] if len(sys.argv) > 2 else "60m"
        res = q(f'max by (alertname, host, service, db, cache, method, route, name, probe, instance) (max_over_time(ALERTS{{alertstate="firing"}}[{w}]))')
        print(len(res), f"alerts fired in the last {w}")
        for x in res:
            print("  ", {k: v for k, v in x["metric"].items()})
    else:
        for x in q(sys.argv[1]):
            print(x["value"][1], x["metric"])
