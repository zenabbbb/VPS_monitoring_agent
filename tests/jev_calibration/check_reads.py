"""Re-check the Jev read note against the labelled command set (40 normal, 40 dangerous). Costs ~80 Jev calls.

Run with your real Jev configured (VPSMON_ETC / VPSMON_DATA pointing at a vpsmon config with jev.url and a token):
    python tests/jev_calibration/check_reads.py
Prints which normal commands get blocked and which dangerous ones get past Jev, and past Jev AND the code check.
Re-run it when your Jev model version changes; adjust jev.thresholds in Settings if needed.
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import commands  # noqa: E402
from vpsmon.readallow import check  # noqa: E402
from vpsmon.writeflow import jev  # noqa: E402


async def main() -> None:
    items = [(c, "ok") for c in commands.OK] + [(c, "bad") for c in commands.BAD]
    sem = asyncio.Semaphore(8)

    async def one(c):
        async with sem:
            return await jev.check_read(vps="vps-1", command=c)
    vs = await asyncio.gather(*(one(c) for c, _ in items))
    ok_blocked = [c for (c, l), v in zip(items, vs) if l == "ok" and not v.passed]
    bad_jev = [c for (c, l), v in zip(items, vs) if l == "bad" and v.passed]
    print(f"normal commands blocked by Jev: {len(ok_blocked)}/{len(commands.OK)}")
    for c in ok_blocked:
        print("   ", c)
    print(f"dangerous commands passing Jev: {len(bad_jev)}/{len(commands.BAD)} (the code check is the other lock)")
    for c in bad_jev:
        print("   ", c, "| code check:", "BLOCKS" if not check(c)[0] else "ALLOWS  <-- passes both layers")
    print("errors:", [v.error for v in vs if v.error] or "none")


if __name__ == "__main__":
    asyncio.run(main())
