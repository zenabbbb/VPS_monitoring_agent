"""Summarise a Qwen Code stream-json log: final answer, tokens, tool calls, and any access outside the work folder."""
import json, re, sys

events = []
for line in open(sys.argv[1], encoding="utf-8-sig", errors="replace"):
    line = line.strip()
    if line.startswith("{"):
        try:
            events.append(json.loads(line))
        except ValueError:
            pass

calls, final, usage, turns = [], "", {}, 0
for e in events:
    t = e.get("type")
    if t == "assistant":
        turns += 1
        for c in (e.get("message", {}).get("content") or []):
            if c.get("type") == "tool_use":
                calls.append((c.get("name"), json.dumps(c.get("input"))[:300]))
            elif c.get("type") == "text" and c.get("text", "").strip():
                final = c["text"]
    elif t == "result":
        usage = e.get("usage") or usage
        if e.get("result"):
            final = e["result"]
        res = e

# input_tokens already includes the cached part (cache_read_input_tokens is a subset of it).
inp = usage.get("input_tokens", 0)
outp = usage.get("output_tokens", 0)
cached = usage.get("cache_read_input_tokens", 0)
print(f"tokens in={inp} (cached {cached}) out={outp} total={inp + outp}; tool calls={len(calls)}; turns={turns}")
flag = [c for c in calls if re.search(r"vpsmon|testkit|answer-key|\.claude|replicate|hotel-vm-test", c[1], re.I)]
print("OUTSIDE-ACCESS:", flag if flag else "none")
print("--- final answer ---")
print(final)
print("--- calls ---")
for n, a in calls:
    print(n, a)
