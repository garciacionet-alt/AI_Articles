#!/usr/bin/env python3
"""Park the Coder on a box and leave it there.

The auto-loader is off for this project, so whatever is resident when
this finishes stays resident. That is the point: the manager decides what
the appliances are holding, and the router's residency probe then finds a
specialist that is actually loaded.

  python3 park_coder.py tiiny-b          load the Coder, leave it
  python3 park_coder.py tiiny-b --status  just report what is resident
  python3 park_coder.py tiiny-b --restore put the generalist back
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import meshclient as C  # noqa: E402

CODER = "Qwen/Qwen3-Coder-30B-A3B-Instruct-Turbo"
GENERAL = "Qwen/Qwen3.6-35B-A3B"

BOX = sys.argv[1] if len(sys.argv) > 1 else "tiiny-b"
MODE = sys.argv[2] if len(sys.argv) > 2 else "park"


def resident(target):
    st, raw, ct = C.call("GET", f"/mesh/running/{target}", timeout=60)
    try:
        return json.loads(raw).get("running") or []
    except Exception:
        return []


def lifecycle(action, model, target):
    st, raw, ct = C.call("POST", "/mesh/lifecycle",
                         {"action": action, "model": model, "target": target},
                         timeout=300)
    try:
        return st, json.loads(raw)
    except Exception:
        return st, {"raw": raw[:200].decode("utf-8", "replace")}


def wait_for(model, target, tries=36):
    for _ in range(tries):
        if model in resident(target):
            return True
        time.sleep(5)
    return model in resident(target)


print(f"=== {BOX} ===")
print(f"  resident now: {resident(BOX)}")

if MODE == "--status":
    raise SystemExit(0)

if MODE == "--restore":
    if CODER in resident(BOX):
        st, res = lifecycle("stop", CODER, BOX)
        print(f"  stop coder  -> HTTP {st} {json.dumps(res)[:90]}")
    if GENERAL not in resident(BOX):
        st, res = lifecycle("start", GENERAL, BOX)
        print(f"  start gen   -> HTTP {st} {json.dumps(res)[:90]}")
        wait_for(GENERAL, BOX)
    print(f"  resident now: {resident(BOX)}")
    raise SystemExit(0)

# park: the Coder stays
if CODER not in resident(BOX):
    st, res = lifecycle("start", CODER, BOX)
    print(f"  start coder -> HTTP {st} {json.dumps(res)[:90]}")
else:
    print("  the coder was already resident")
print(f"  waiting for it to land... ", end="", flush=True)
ok = wait_for(CODER, BOX)
print("yes" if ok else "NO")
print(f"  resident now: {resident(BOX)}")

if ok:
    st, raw, ct = C.call("POST", "/v1/chat/completions",
                         {"model": f"{BOX}/{CODER}",
                          "messages": [{"role": "user",
                                        "content": "Reply with exactly: PARKED-OK"}],
                          "max_tokens": 64,
                          "chat_template_kwargs": {"enable_thinking": False}},
                         timeout=300)
    try:
        d = json.loads(raw)
        print(f"  serving    -> {d['choices'][0]['message']['content'].strip()[:30]!r} "
              f"via {d.get('mesh_route', {}).get('target')}")
    except Exception:
        print(f"  serving    -> {raw[:120]}")
