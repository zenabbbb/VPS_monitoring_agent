"""Exit 0 if Alertmanager is quiet: no planned-restart/load-test silence active and no unsilenced firing alert.
Long-standing silences for known issues (OPS tickets) do not count."""
import json
import sys
import urllib.request

AM = "http://10.97.0.215:9093/api/v2/"


def get(path):
    with urllib.request.urlopen(AM + path, timeout=20) as r:
        return json.load(r)


sil = [s for s in get("silences") if s["status"]["state"] == "active" and "OPS-" not in s.get("comment", "")]
alerts = [a for a in get("alerts?active=true&silenced=false&inhibited=false")]
if sil or alerts:
    print(f"{len(sil)} temp silences, {len(alerts)} alerts:", sorted({a['labels'].get('alertname') for a in alerts}))
    sys.exit(1)
print("quiet")
