"""Print the firing alerts whose name matches a regex, as an alert notification would show them. Empty if none."""
import json, re, sys, urllib.request

pat = re.compile(f"^({sys.argv[1]})$")
alerts = json.load(urllib.request.urlopen("http://10.97.0.215:9093/api/v2/alerts?active=true&silenced=false&inhibited=false", timeout=20))
out = []
for a in alerts:
    lab = a.get("labels", {})
    if not pat.match(lab.get("alertname", "")):
        continue
    ann = a.get("annotations", {})
    lines = [f"[FIRING] {lab.get('alertname')}"]
    lines.append("  labels: " + ", ".join(f"{k}={v}" for k, v in sorted(lab.items()) if k != "alertname"))
    for k in ("summary", "description"):
        if ann.get(k):
            lines.append(f"  {k}: {ann[k]}")
    lines.append(f"  started: {a.get('startsAt', '')[:19]}Z")
    out.append("\n".join(lines))
print("\n\n".join(out))
