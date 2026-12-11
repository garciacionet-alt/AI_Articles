#!/usr/bin/env python3
"""Download the Coder onto Tiiny A, in the background.

The router probes Tiiny A (TIINY_BASE_URL=http://198.51.100.198/v1) and
routes to it, so for code-tier work to land on a Tiiny for free, the
specialist has to be RESIDENT there - not merely downloaded on the other
box. The download costs no NPU; it is disk and LAN time.

This script only downloads. A separate step loads it once the bytes are
on the box.
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import meshclient as C  # noqa: E402

CODER = "Qwen/Qwen3-Coder-30B-A3B-Instruct-Turbo"
ANT = "tiiny-a"

print(f"=== downloading {CODER} onto {ANT} ===", flush=True)
st, raw, ct = C.call("POST", "/mesh/lifecycle",
                     {"action": "download", "model": CODER, "target": ANT},
                     timeout=3600)
try:
    body = json.loads(raw)
except Exception:
    body = {"raw": raw[:300].decode("utf-8", "replace")}
print(f"  HTTP {st}  {json.dumps(body)[:300]}", flush=True)

print("=== watching the store entry ===", flush=True)
for i in range(180):
    time.sleep(20)
    st, raw, ct = C.call("GET", f"/mesh/store/{ANT}", timeout=120)
    try:
        d = json.loads(raw)
        # the store route returns a bare list, not {"data": [...]}
        rows = d if isinstance(d, list) else (d.get("data") or d.get("models") or [])
        for m in rows:
            mid = m.get("model_id") or m.get("id")
            if mid == CODER:
                print(f"  t+{(i+1)*20:>4}s  status={m.get('status'):16s} "
                      f"progress={m.get('progress')}", flush=True)
                if m.get("status") in ("downloaded", "running"):
                    print("  DONE", flush=True)
                    raise SystemExit(0)
                break
        else:
            print(f"  t+{(i+1)*20:>4}s  not in the store list yet", flush=True)
    except SystemExit:
        raise
    except Exception as e:
        print(f"  t+{(i+1)*20:>4}s  {type(e).__name__}: {e}", flush=True)

print("  gave up waiting", flush=True)
raise SystemExit(1)
