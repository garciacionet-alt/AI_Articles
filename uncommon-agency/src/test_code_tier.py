#!/usr/bin/env python3
"""Can the mesh put the CODE model on a box and serve it?

This is the load-bearing fact for the whole delegation plan: if the mesh
can load a coding specialist onto an appliance and serve it, then coding
work can run on the Tiiny for free, and the manager agent never has to
pay a token bill for it.

It loads the Coder on the Octo, serves a real completion through the
mesh, then puts the Octo's generalist back exactly as it found it.
"""
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import meshclient as C  # noqa: E402

CODER = "Qwen/Qwen3-Coder-30B-A3B-Instruct-Turbo"
GENERAL = "Qwen/Qwen3.6-35B-A3B"
BOX = "tiiny-b"


def lifecycle(action, model, target):
    st, raw, ct = C.call("POST", "/mesh/lifecycle",
                         {"action": action, "model": model, "target": target},
                         timeout=180)
    try:
        return st, json.loads(raw)
    except Exception:
        return st, {"raw": raw[:200].decode("utf-8", "replace")}


def resident(target):
    st, raw, ct = C.call("GET", f"/mesh/running/{target}", timeout=60)
    try:
        d = json.loads(raw)
        return d.get("running") or []
    except Exception:
        return []


def chat(model, prompt="Reply with exactly: CODER-OK"):
    st, raw, ct = C.call("POST", "/v1/chat/completions",
                         {"model": model,
                          "messages": [{"role": "user", "content": prompt}],
                          "max_tokens": 64,
                          "chat_template_kwargs": {"enable_thinking": False}},
                         timeout=300)
    try:
        d = json.loads(raw)
        return st, (d["choices"][0]["message"]["content"] or "").strip()[:40], \
            d.get("mesh_route", {})
    except Exception:
        return st, raw[:120].decode("utf-8", "replace"), {}


print(f"=== 0. the box before ===")
before = resident(BOX)
print(f"  {BOX} resident: {before}")

print()
print(f"=== 1. load the coder on {BOX} (it will evict the generalist) ===")
st, res = lifecycle("start", CODER, BOX)
print(f"  HTTP {st}  {json.dumps(res)[:150]}")
for _ in range(24):
    time.sleep(5)
    now = resident(BOX)
    if CODER in now:
        break
print(f"  resident now: {resident(BOX)}")

print()
print("=== 2. serve a real completion through the mesh ===")
st, text, route = chat(f"{BOX}/{CODER}")
print(f"  HTTP {st}  reply={text!r}")
print(f"  route -> {json.dumps(route)}")

print()
print("=== 3. put the box back exactly as it was ===")
st, res = lifecycle("stop", CODER, BOX)
print(f"  stop coder -> HTTP {st} {json.dumps(res)[:110]}")
if GENERAL not in resident(BOX):
    st, res = lifecycle("start", GENERAL, BOX)
    print(f"  start generalist -> HTTP {st} {json.dumps(res)[:110]}")
    for _ in range(24):
        time.sleep(5)
        if GENERAL in resident(BOX):
            break
print(f"  resident now: {resident(BOX)}")
print(f"  matches the original set: {set(resident(BOX)) == set(before)}")
