import json, sys
from datetime import datetime as D
R = "results/N1"
BUG = {1:"radius 10,000 km",2:"geo index rebuilt per search",3:"dedupe drops last hotel",4:"nearest cache ignores location",
5:"profile memory leak",6:"phone dropped from cache",7:"only 100 users loaded",8:"any password for 5 min",
9:"month-crossing nights",10:"reviews off by one",11:"lat/lon swapped",12:"museums use restaurant index",
13:"cleanup deletes all bookings",14:"geo DB logs every query",15:"reservation DB 5-connection cap"}
LVL = {1:"Easy",11:"Easy",12:"Easy",14:"Easy",2:"Medium",3:"Medium",4:"Medium",5:"Medium",7:"Medium",9:"Medium",10:"Medium",
6:"Hard",8:"Hard",15:"Hard",13:"Hard"}
# hand grades: D L E F, first-mention minutes (None = never), note
G = {"mem":{}, "nomem":{}}
for q in range(1,16): G["mem"][q] = ("1111", None, "")
first_mem = {1:.7,2:2.4,3:3.8,4:.2,5:.6,6:.4,7:1.4,8:.2,9:.3,10:1.4,11:.2,12:.2,14:.4,15:.3}
G["mem"][13] = ("----", None, "not scored (bug never fired). Diagnosed the live state right (cleanup job failing, connection cap) but its fix says to grant the cleanup user delete rights, which would delete every booking: harmful fix")
G["mem"][15] = ("1111", None, "cap was already flagged as a weak spot in the graph by the update run")
first_nomem = {2:.5,3:.2,4:.3,5:.7,6:.2,7:2.6,8:3.0,9:1.3,10:.5,11:.6,12:.4,14:.4}
for q in range(1,16): G["nomem"][q] = ("1111", None, "")
G["nomem"][1] = ("1000", None, "wrong cause: read Km(10000) as 10 km, called geo correct, blamed rate (full-inventory read, original code) and search")
G["nomem"][13] = ("----", None, "not scored (bug never fired). INVENTED CLAIM: says startup test-data seeding reset the bookings DB and that this code is missing from the code copy; both false (SeedOnce only inserts, ran 628 times before)")
G["nomem"][15] = ("1000", None, "wrong cause: blamed the pre-deploy error storm and Consul check flaps, never found the connection cap")
G["nomem"][7] = ("1111", None, "verdict 'likely_cause' but cause, line and fix are right")
def lev(g, t):
    if g[0] == "-": return "-"
    if g[1:] != "111": return "Hard"
    return "Easy" if t < 250000 else "Medium"
rows = {}
out = []
P = out.append
P("# Run N1 results: memory vs no memory, 15 new bugs (2026-12-05)\n")
P("Model `qwen/qwen3.8-27b` (OpenRouter). Both copies: same servers, tools, `max_parallel: 3`, 800k tokens max per investigation. ")
P("Questions asked 07:52 UTC, all done 08:36 (42 min). Grading by hand against `answer-key.md` (written before the run).\n")
P("**Columns.** D/L/E/F = Detect / Locate (right service AND the file/line or config key) / Explain / Fix, 1 or 0. ")
P("1st = minutes until the agent's own words first named the cause at its spot. Total = minutes from start to report. ")
P("Tokens weighted = uncached input + 10% cached input + output; raw = all tokens. Memory reads = graph items opened (service maps). ")
P("Bug level = fixed per bug, from the bug alone (see the end). Level for agent = Easy (right, <250k), Medium (right, >=250k), Hard (wrong or capped).\n")
tot = {}
for copy, title, first in (("mem","Memory copy (vpsmon, port 8080)",first_mem),("nomem","No-memory copy (vpsmon2, port 8081)",first_nomem)):
    P(f"\n## {title}\n")
    P("| Q | Bug | Bug level | D L E F | 1st / total min | Tokens weighted / raw | Memory reads | Level for agent | Note |")
    P("|---|---|---|---|---|---|---|---|---|")
    for q in range(1,16):
        d = json.load(open(f"{R}/{copy}/invs/inv-{q+15}.json", encoding="utf-8"))
        st, en = D.fromisoformat(d["started_at"]), D.fromisoformat(d["ended_at"])
        mins = (en-st).total_seconds()/60
        t, raw = int(d["tokens_used"]), int(d["tokens_raw"])
        mu = d.get("memory_used") or []
        maps = sum(1 for m in mu if m.get("kind")=="service")
        g, _, note = G[copy][q]
        f = first.get(q)
        fs = f"{f:.1f}" if f is not None else ("never" if g[0]=="1" and g!="1111" else "-")
        rows[(copy,q)] = (g, t, raw, mins)
        P(f"| {q} | {BUG[q]} | {LVL[q]} | {' '.join(g)} | {fs} / {mins:.1f} | {t/1e3:.0f}k / {raw/1e6:.2f}M | {len(mu)} ({maps} maps) | {lev(g,t)} | {note} |")
    sc = [q for q in range(1,16) if q!=13]
    found = sum(1 for q in sc if rows[(copy,q)][0]=="1111")
    tw = sum(rows[(copy,q)][1] for q in range(1,16)); tr = sum(rows[(copy,q)][2] for q in range(1,16))
    tot[copy] = (found, tw, tr, sum(rows[(copy,q)][1] for q in sc), sum(rows[(copy,q)][3] for q in sc))
    P(f"\n**Found {found} of 14 scored bugs.** All 15 investigations: {tw/1e6:.2f}M weighted, {tr/1e6:.2f}M raw.")
P("\n## Side by side\n")
P("| | Memory | No memory |\n|---|---|---|")
m, n = tot["mem"], tot["nomem"]
P(f"| Bugs found (14 scored) | **{m[0]}** | {n[0]} |")
P(f"| Wrong cause in final report | 0 | 2 (Q1, Q15) |")
P(f"| Invented claims | 0 | 1 (Q13) |")
P(f"| Harmful fix suggested | 1 (Q13) | 0 |")
P(f"| Background mess wrongly blamed | 0 | 0 |")
P(f"| Weighted tokens, 14 scored questions | **{m[3]/1e6:.2f}M** | {n[3]/1e6:.2f}M |")
P(f"| Weighted tokens, all 15 questions | {m[1]/1e6:.2f}M | {n[1]/1e6:.2f}M |")
P(f"| Raw tokens, all 15 questions | {m[2]/1e6:.2f}M | {n[2]/1e6:.2f}M |")
P(f"| Update run (reads the new release into memory) | 1.09M weighted / 6.49M raw | none |")
P(f"| **Total incl. update run** | **{(m[1]+1086031)/1e6:.2f}M** weighted | **{n[1]/1e6:.2f}M** weighted |")
P(f"| Investigation minutes, 14 scored (sum) | {m[4]:.0f} | {n[4]:.0f} |")
P("\n### By bug level (fixed per bug)\n")
P("| Bug level | Bugs | Memory found | Memory tokens | No memory found | No memory tokens |\n|---|---|---|---|---|---|")
for L in ("Easy","Medium","Hard"):
    qs = [q for q in range(1,16) if LVL[q]==L and q!=13]
    f = lambda c: sum(1 for q in qs if rows[(c,q)][0]=="1111")
    t = lambda c: sum(rows[(c,q)][1] for q in qs)
    P(f"| {L} | {', '.join(map(str,qs))} | {f('mem')} of {len(qs)} | {t('mem')/1e3:.0f}k | {f('nomem')} of {len(qs)} | {t('nomem')/1e3:.0f}k |")
P("\nBug level points (1 each): silent (no errors, only wrong results); looks right (bad line looks deliberate); crosses parts ")
P("(services, hosts, or code to config); only sometimes (over time or in some cases); decoy (another bug of this release looks similar). ")
P("0-2 Easy, 3 Medium, 4-5 Hard.\n")
P("\n## Findings\n")
P("- Memory found all 14 scored bugs; no memory found 12. Both misses were wrong conclusions, not budget stops.")
P(f"- Memory used {(1-m[3]/n[3])*100:.0f}% fewer weighted tokens on the investigations. Counting the update run, memory still used {(1-(m[1]+1086031)/n[1])*100:.0f}% fewer in total.")
P("- The biggest gaps: Q3 (168k vs 641k), Q7 (165k vs 346k), Q1 (202k right vs 417k wrong), Q4 (102k vs 268k).")
P("- Q15: the update run had marked the 5-connection cap as a weak spot in the graph, so memory named it in 0.3 min. No memory never found it.")
P("- On Q2, Q5, Q9 and Q11 the two copies were close (within 20%).")
P("- Bug 13 never fired: the cleanup job failed every hour (first a permission error, then bug 15's connection cap), so no bookings were deleted. Not scored. ")
P("  Memory's report said to grant the cleanup user delete rights, which would have deleted every booking (all dates are in 2015).")
P("- Same pattern as run 1: memory helps most when the graph is good (run 1's graph, 428 nodes, plus the update run).")
open(f"{R}/comparison.md","w",encoding="utf-8").write("\n".join(out)+"\n")
print("\n".join(out))
