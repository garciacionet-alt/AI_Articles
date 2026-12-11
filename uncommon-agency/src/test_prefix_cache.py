#!/usr/bin/env python3
"""Does the parked Coder actually keep its prefix cache between requests?

A 435-char prefix is too small to see: prefill on it is negligible next to
request scheduling, so the timings are pure noise. This measures with a
prefix the size of a real work order — a file plus the order and its
acceptance command — where a cache hit is worth something measurable.

Four identical requests. If the runtime persists the prefix cache, sizes
2-4 will be markedly faster than size 1.
"""
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import meshclient as C  # noqa: E402

TARGET = "tiiny-b"
MODEL = "Qwen/Qwen3-Coder-30B-A3B-Instruct-Turbo"

# a real file to put in the prefix, so the token count is realistic
src = Path("/Users/you/Library/Documents/clouddocs/"
           "<vault>/projects/UncommonAgency/capabilities.py")
code = src.read_text()[:14000] if src.exists() else "x = 1\n" * 400

SYSTEM = f"""You are a coding worker on a local appliance.

CONSTRAINTS
- You receive one work order at a time. You edit one file and nothing else.
- You run the acceptance command before you report.
- You never invent a path, and you never refactor what the order did not ask for.

THE FILE YOU MAY WORK ON
{code}
"""

N = 4
times = []
print(f"=== {MODEL} on {TARGET} ===")
print(f"  prefix: {len(SYSTEM):,} chars (~{len(SYSTEM)//4:,} tokens)")
print()

for i in range(N):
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
        pt = (d.get("usage") or {}).get("prompt_tokens")
        reply = (d["choices"][0]["message"]["content"] or "").strip()[:12]
        print(f"  #{i + 1}  {dt:6.2f}s  prompt_tokens={pt}  reply={reply!r}")
    except Exception:
        print(f"  #{i + 1}  {dt:6.2f}s  HTTP {st}  {raw[:90]}")

print()
if len(times) == N:
    cold, warm = times[0], times[1:]
    med = statistics.median(warm)
    print(f"  cold: {cold:.2f}s   warm median: {med:.2f}s   ({len(warm)} samples)")
    if med < cold * 0.85:
        saved = cold - med
        print(f"  the prefix cache is real: {saved:.2f}s saved ({saved / cold * 100:.0f}%)")
    else:
        print("  no measurable cache benefit at this prefix size — either the "
              "runtime drops the prefix between requests, or scheduling "
              "variance swamps it. Do not count on a warm cache.")
    print(f"  spread: {min(times):.2f}s .. {max(times):.2f}s")
