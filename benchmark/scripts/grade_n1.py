"""First-pass grading aid for run N1: per question and copy, find the report, check the answer-key spot,
time to first naming it, tokens, memory reads. Output is a draft; every row is checked by hand afterwards.
Usage: python grade_n1.py results/N1  -> results/N1/auto-grade.md"""
import json, re, sys, glob, os
from datetime import datetime

R = sys.argv[1]
# (question start, pattern that names the cause at its spot)
KEY = [
    ("Customers say hotel search shows hotels", r"maxSearchRadius|10[ ,.]?000|radius[^.]{0,80}(km|meter|metre|unit)|(km|meter|metre|unit)[^.]{0,80}radius"),
    ("The geo part of search", r"newGeoIndex|rebuil\w* the (geo )?index|reload\w*[^.]{0,60}index|index[^.]{0,60}(every|each|per) (request|call|search|lookup)"),
    ("Customers say one hotel near them", r"i ?\+ ?1 ?< ?len|last (rate )?plan|last (hotel|element|entry|item)|drops? the last|never (adds|appends) the last|off[- ]by[- ]one"),
    ("Customers say the \"nearest hotel\"", r"recent\[|req\.Require|keyed (only )?(on|by) (the )?require|cache key[^.]{0,80}(require|lat|lon|location)|ignor\w+ (the )?(lat|location)"),
    ("Memory use of one of the services", r"pending|lookupID|sync\.Map"),
    ("Some hotels on the search map have no phone", r"PhoneNumber|phone[^.]{0,80}(cache|memcache|trim|drop)|(cache|memcache|trim)[^.]{0,80}phone|pb\.Hotel\{"),
    ("Many customers say they can't log in", r"<= ?page|len\(users\) ?<=|first (page|100)|only 100|100 (of|users)"),
    ("A customer says someone got into their account", r"s\.ok\[|okMu|any password|skip\w*[^.]{0,40}(hash|password)|without (checking|comparing) the password|5[- ]?min"),
    ("Customers can't book stays that start at the end", r"\.Day\(\)|Day\(\) ?-|day[- ]of[- ]month|negative (night|count)"),
    ("Customers say the reviews shown for a hotel", r"n ?\+ ?1|Itoa\(n|\+ ?1\b|off[- ]by[- ]one|shifted by one"),
    ("The \"nearby restaurants\" list is empty", r"lon, lat|swap\w*|reversed|latitude and longitude[^.]{0,40}(order|swap)"),
    ("The \"nearby museums\" list shows restaurants", r"getNearbyPointsRest|indexR|restaurant (index|helper)|copy[- ]paste"),
    ("Some customers' bookings seem to disappear", r"deleteMany|cutoff|90[- ]day|maintenance\.js|2015"),
    ("vps3's disk usage keeps growing fast", r"slowOpThresholdMs|slowms|slow ?op\w* threshold|geo\.log"),
    ("Some searches and bookings fail now and then", r"maxIncomingConnections|connection (limit|cap)|too many (open )?connections|5 connections|incoming connections"),
]


def ts(s):
    return datetime.fromisoformat(s) if s else None


def text_of(e):
    c = e.get("content") or {}
    return json.dumps(c, ensure_ascii=False)


def load(copy):
    out = {}
    for f in glob.glob(os.path.join(R, copy, "invs", "inv-*.json")):
        d = json.load(open(f, encoding="utf-8"))
        if d.get("status") == "failed" and not d.get("tokens_used"):
            continue  # first attempt at 01:52 failed on the old key (0 tokens)
        q = d.get("question") or ""
        for i, (start, pat) in enumerate(KEY):
            if q.startswith(start):
                out[i] = d
    return out


rows = []
for copy in ("mem", "nomem"):
    invs = load(copy)
    for i, (start, pat) in enumerate(KEY):
        d = invs.get(i)
        if not d:
            rows.append((i + 1, copy, "missing", "", "", "", "", "", "", ""))
            continue
        rx = re.compile(pat, re.I)
        report = " ".join(str(d.get(k) or "") for k in ("title", "summary", "recommendation")) + json.dumps(d.get("evidence") or "", ensure_ascii=False)
        hit = bool(rx.search(report))
        st = ts(d.get("started_at")); en = ts(d.get("ended_at"))
        first = ""
        for e in d.get("events") or []:
            if e.get("type") == "assistant" and rx.search(text_of(e)):  # the agent's own words, not file reads
                if st:
                    first = f"{(ts(e['ts']) - st).total_seconds() / 60:.1f}"
                break
        total = f"{(en - st).total_seconds() / 60:.1f}" if st and en else ""
        mem = len(d.get("memory_used") or [])
        maps = sum(1 for m in d.get("memory_used") or [] if m.get("kind") == "service")
        rows.append((i + 1, copy, d.get("status"), d.get("verdict"), "yes" if hit else "no", first, total,
                     d.get("tokens_used"), d.get("tokens_raw"), f"{mem} ({maps} maps)"))

with open(os.path.join(R, "auto-grade.md"), "w", encoding="utf-8") as f:
    f.write("| Bug | Copy | Status | Verdict | Report names the spot | Min to first name it | Min total | Tokens (weighted) | Tokens (raw) | Memory reads |\n")
    f.write("|---|---|---|---|---|---|---|---|---|---|\n")
    for r in sorted(rows):
        f.write("| " + " | ".join(str(x) for x in r) + " |\n")
print(open(os.path.join(R, "auto-grade.md"), encoding="utf-8").read())
