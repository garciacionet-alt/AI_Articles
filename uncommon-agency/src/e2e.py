#!/usr/bin/env python3
"""End-to-end proof: one completion on every target, through the gateway.

This is the test that matters. Health checks only prove a socket answers.
This proves each target can actually generate, and that the mesh routed
each request to the right place.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh as M  # noqa: E402
import meshclient as C  # noqa: E402

# one model per target, chosen from that target's own catalogue
PICKS = {
    "tiiny-a": "Qwen/Qwen3.6-35B-A3B",
    "tiiny-b": "Qwen/Qwen3.6-35B-A3B",
    "ogad": "unsloth/Qwen3.5-4B-GGUF",
    "lmstudio": "gemma-4-e4b-it",
    "ollama": "gemma3:4b",
    "minimax": "MiniMax-M3.1-Flash",
}

m = M.Mesh.load()
print(f"  gateway: {C.GW}")
print(f"{'target':13s} {'model':34s} {'HTTP':>5s}  reply")
print("-" * 78)

ok = 0
for target_id, model in PICKS.items():
    mesh_id = f"{target_id}/{model}"
    body = {
        "model": mesh_id,
        "messages": [{"role": "user", "content": "Reply with exactly: MESH-OK"}],
        "max_tokens": 48,
        "temperature": 0,
    }
    # the Tiiny boxes need thinking off or they spend the budget on it
    if target_id.startswith("tiiny"):
        body["chat_template_kwargs"] = {"enable_thinking": False}

    status, raw, _ = C.call("POST", "/v1/chat/completions", body, timeout=180)
    try:
        payload = json.loads(raw)
    except Exception:
        payload = {}
    route = payload.get("mesh_route", {})
    landed = route.get("target", "?")
    if payload.get("choices"):
        text = (payload["choices"][0]["message"].get("content") or "").strip().replace("\n", " ")
        mark = "ok" if "MESH-OK" in text else "~"
        ok += 1 if mark == "ok" else 0
    else:
        text = json.dumps(payload)[:44]
        mark = "X"
    print(f"{target_id:13s} {model[:33]:34s} {status:>5}  {mark} {text[:36]}")
    if landed != target_id:
        print(f"{'':13s} {'':34s} {'':>5s}  !! landed on {landed}")

print("-" * 78)
print(f"  {ok}/{len(PICKS)} targets returned the exact marker")
print()
print("  catalogue as the gateway serves it:")
_status, _payload = C.js("/v1/models", timeout=180)
data = _payload.get("data", [])
import collections
for owner, count in collections.Counter(d["owned_by"] for d in data).most_common():
    print(f"    {owner:13s} {count:>3} models")
print(f"    {'TOTAL':13s} {len(data):>3} models")
