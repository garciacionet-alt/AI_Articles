#!/usr/bin/env python3
"""Warm the parked Coder's KV cache before delegating to it.

The first request to a freshly-loaded model pays two extra costs: the
runtime's own warm-up, and the prefill of the system prompt. Repeating a
short, realistic prefix primes both, so the first real work order does not
pay for them.

Three identical requests. The first is the cold one; the second and third
show what the cache bought. Latency is measured end to end, because that
is what the delegation loop actually feels.

  python3 warm_cache.py [target] [model]
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import meshclient as C  # noqa: E402

TARGET = sys.argv[1] if len(sys.argv) > 1 else "tiiny-b"
MODEL = sys.argv[2] if len(sys.argv) > 2 else "Qwen/Qwen3-Coder-30B-A3B-Instruct-Turbo"

# A prefix shaped like the work orders we will actually send: the role, the
# constraints, the order format. Priming on this is priming on the real shape.
SYSTEM = (
    "You are a coding worker on a local appliance. You receive one work "
    "order at a time. A work order names one file, the exact anchors to "
    "change, and a runnable acceptance command. You edit only the named "
    "file. You run the acceptance command before reporting. You do not "
    "invent paths, and you do not refactor anything the order did not ask "
    "for. When you finish, you state the file you changed and the exit "
    "status of the acceptance command."
)

print(f"=== warming {MODEL} on {TARGET} ===")
print(f"  prefix: {len(SYSTEM)} chars of system text + a short turn")
print()

times = []
for i in range(3):
    t0 = time.time()
    st, raw, ct = C.call("POST", "/v1/chat/completions", {
        "model": f"{TARGET}/{MODEL}",
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": "Reply with exactly one word: WARM"},
        ],
        "max_tokens": 32,
        "temperature": 0,
        "chat_template_kwargs": {"enable_thinking": False},
    }, timeout=300)
    dt = time.time() - t0
    times.append(dt)
    try:
        d = json.loads(raw)
        reply = (d["choices"][0]["message"]["content"] or "").strip()[:20]
        usage = d.get("usage") or {}
        tok = usage.get("completion_tokens")
        print(f"  #{i + 1}  {dt:6.2f}s  reply={reply!r}  out_tokens={tok}")
    except Exception:
        print(f"  #{i + 1}  {dt:6.2f}s  HTTP {st}  {raw[:100]}")

print()
if len(times) == 3 and times[0] > 0:
    print(f"  cold: {times[0]:.2f}s   warm(2): {times[1]:.2f}s   warm(3): {times[2]:.2f}s")
    saved = times[0] - min(times[1:])
    pct = (saved / times[0]) * 100 if times[0] else 0
    print(f"  the cache is worth {saved:.2f}s on the first real order  ({pct:.0f}%)")
    if saved < 0.15:
        print("  NOTE: little to no speedup — the runtime may not persist the "
              "prefix cache between requests, or the model was already warm.")
else:
    print("  could not measure three requests")
