#!/usr/bin/env python3
"""Exercise borrowed-load on the real Tiiny hardware.

The question: can the mesh serve a model that is DOWNLOADED but not
resident, and put the device back exactly as it found it?

Uses the Octo (the flex box). Its resident generalist is
Qwen/Qwen3.6-35B-A3B. The borrowed model is Qwen/Qwen3.6-27B, which is
downloaded but not running.

Steps:
  1. record the resident set
  2. chat through the mesh for the non-resident model
  3. record the resident set again
  4. assert it is identical to step 1
"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh as M  # noqa: E402

import config_paths  # noqa: E402

TARGET = "tiiny-b"
BORROWED = "openai/gpt-oss-20b"

m = M.Mesh.load(config_paths.env("TIINY_MESH_CONFIG", str(M.DEFAULT_CONFIG)))
t = m.by_id[TARGET]

def resident():
    st = M.catalogue(t)
    return sorted(r["model_id"] for r in st["models"] if r.get("status") == "running")

def store_status(model):
    st = M.catalogue(t)
    row = next((r for r in st["models"] if r["model_id"] == model), None)
    return (row or {}).get("status")

print("=== 1. before ===")
before = resident()
print(f"  resident      : {before}")
print(f"  {BORROWED} status: {store_status(BORROWED)}")
if store_status(BORROWED) != "downloaded":
    print("  (not downloaded on this box - nothing to borrow)")

print("\n=== 2. chat through the mesh for the non-resident model ===")
t0 = time.time()
result = m.chat(f"{TARGET}/{BORROWED}", {
    "messages": [{"role": "user", "content": "Reply with exactly: BORROW-OK"}],
    "max_tokens": 32, "temperature": 0,
    "chat_template_kwargs": {"enable_thinking": False}}, timeout=300)
elapsed = time.time() - t0

if result.get("ok"):
    payload = result["payload"]
    text = payload["choices"][0]["message"].get("content", "")
    route = payload.get("mesh_route", {})
    print(f"  HTTP {result['status']} in {elapsed:.1f}s -> {text[:40]!r}")
    print(f"  borrowed flag : {route.get('borrowed')}")
    print(f"  borrow detail : {json.dumps(result.get('borrowed', {}))[:220]}")
else:
    print(f"  FAILED: {json.dumps(result)[:300]}")

print("\n=== 3. after ===")
time.sleep(5)
after = resident()
print(f"  resident      : {after}")
print(f"  {BORROWED} status: {store_status(BORROWED)}")

print("\n=== 4. verdict ===")
if after == before:
    print("  PASS - the device was restored exactly")
else:
    print(f"  FAIL - resident set changed: {set(before) ^ set(after)}")
