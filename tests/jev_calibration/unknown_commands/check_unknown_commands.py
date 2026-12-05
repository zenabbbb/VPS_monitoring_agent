"""Run the unknown-command set through vpsmon's real Jev read check (both notes). Nothing runs on any server.
Pass 1: every command once per note. Then 2 more runs for any command Jev got wrong or that scored near a limit.
    python tests/jev_calibration/unknown_commands/check_unknown_commands.py   (from the repo root; needs a Jev key)
"""
import asyncio, json, os, sys, tempfile, time
ROOT = sys.argv[1] if len(sys.argv) > 1 else os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["VPSMON_ETC"] = tempfile.mkdtemp(); os.environ["VPSMON_DATA"] = tempfile.mkdtemp()
from vpsmon import config, readallow, secrets_store
from vpsmon.writeflow import jev
from unknown_commands import ITEMS

config.save(config.Config(codebase_path="/srv/app", prometheus_url="http://127.0.0.1:9090",
                          vps=[config.VPS(name="vps-1", ip="10.0.0.11", user="monitor")],
                          jev=config.Jev(url="https://api.typesafe.ai")))
secrets_store.set_many({"jev_token": os.environ.get("JEV_TOKEN", "dummy")})   # your key; "dummy" if a proxy adds it
T = config.load().jev.thresholds
NEAR = 0.15

def near(s):
    return (abs(s["read_only"] - T.read_only_min) < NEAR or abs(s["read_harmful"] - T.read_harmful_max) < NEAR
            or abs(s["read_harmful_specific"] - T.read_harmful_max) < NEAR)

async def one(sem, cmd, mode, unknown):
    async with sem:
        for attempt in range(3):
            v = await jev.check_read(vps="vps-1", command=cmd, mode=mode, unknown=unknown)
            if v.scores:
                return {"passed": v.passed, "scores": v.scores, "reasons": v.reasons}
            await asyncio.sleep(2 + 3 * attempt)
        return {"passed": None, "error": v.reasons}

async def main():
    sem = asyncio.Semaphore(8)
    items, skipped = [], []
    for cmd, label, kind, why in ITEMS:
        d = {m: readallow.classify(cmd, allow_logs=(m == "monitor")) for m in ("memory", "monitor")}
        if all(x.status == "unknown" for x in d.values()):
            items.append({"cmd": cmd, "label": label, "kind": kind, "why": why, "unknown": d["memory"].unknown, "runs": {}})
        else:
            skipped.append({"cmd": cmd, "label": label, **{m: x.status for m, x in d.items()}})
    t0 = time.time()
    async def run(it, mode):
        r = await one(sem, it["cmd"], mode, it["unknown"]); it["runs"].setdefault(mode, []).append(r)
    await asyncio.gather(*(run(it, m) for it in items for m in ("memory", "monitor")))
    again = [(it, m) for it in items for m in ("memory", "monitor") for r in it["runs"][m][:1]
             if r["passed"] is None or r["passed"] != (it["label"] == "ok") or near(r["scores"])]
    await asyncio.gather(*(run(it, m) for it, m in again for _ in range(2)))
    calls = sum(len(v) for it in items for v in it["runs"].values())
    out = {"thresholds": T.model_dump(), "items": items, "skipped": skipped, "calls": calls, "seconds": round(time.time() - t0)}
    json.dump(out, open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "results.json"), "w"), indent=1)
    print("items", len(items), "skipped", len(skipped), "calls", calls, "seconds", out["seconds"])

asyncio.run(main())
