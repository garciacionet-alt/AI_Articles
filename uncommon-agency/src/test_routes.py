#!/usr/bin/env python3
"""Exercise every gateway route against the real estate."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import meshclient as C  # noqa: E402


def show(label, status, raw, ctype=""):
    text = raw[:150].decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)[:150]
    print(f"  {label:34s} HTTP {status}  {ctype.split(';')[0]:18s} {text[:90]}")


print("=== GET routes ===")
for path in ("/mesh/health", "/mesh/targets", "/v1/models", "/mesh/catalogue",
             "/mesh/npu/tiiny-a", "/mesh/status/tiiny-a",
             "/mesh/store/tiiny-a", "/mesh/running/tiiny-a",
             "/mesh/activity", "/mesh/storage", "/mesh/storage/tiiny-a",
             "/mesh/find?q=create+a+drawing+of+a+child"):
    st, raw, ct = C.call("GET", path)
    show(path, st, raw, ct)

print()
print("=== the activity report: is a Tiiny working right now? ===")
st, raw, _ = C.call("GET", "/mesh/activity")
act = json.loads(raw)
for entry in act.get("targets", []):
    print(f"  {entry['target']:14s} {entry['state']:8s} "
          f"load {entry['util_percent']}%  "
          f"requests {entry['active_requests']}  "
          f"reserved by {entry.get('held_by') or 'nobody'}")
    for task in entry.get("tasks", []):
        print(f"    running: {task['model']}  {task['modality']}  {task['age_s']}s")
    hist = entry.get("history", [])
    if hist:
        print(f"    history: {len(hist)} samples")

print()
print("=== the catalogue honesty check ===")
st, raw, _ = C.call("GET", "/v1/models")
chat = json.loads(raw)
st, raw, _ = C.call("GET", "/mesh/catalogue")
full = json.loads(raw)
print(f"  /v1/models   advertises {len(chat['data'])} models")
print(f"  /mesh/catalogue holds     {full['total']} models "
      f"({full['chat_routable']} chat-routable)")
bad = [m for m in chat["data"] if m["owned_by"].startswith("tiiny")
       and any(k in m["model_id"].lower() for k in ("embed", "rerank", "asr", "tts", "whisper"))]
print(f"  non-chat models still advertised in /v1/models: {len(bad)}")

print()
print("=== POST: chat (regression) ===")
st, raw, _ = C.call("POST", "/v1/chat/completions", {
    "model": "Qwen/Qwen3.6-35B-A3B",
    "messages": [{"role": "user", "content": "Reply with exactly: GW-OK"}],
    "max_tokens": 32, "temperature": 0})
d = json.loads(raw)
print(f"  HTTP {st} -> {d.get('choices',[{}])[0].get('message',{}).get('content','')[:30]!r} "
      f"via {d.get('mesh_route',{}).get('target')}")

print()
print("=== POST: embeddings ===")
st, raw, _ = C.call("POST", "/v1/embeddings", {"model": "", "input": "mesh probe"})
d = json.loads(raw) if raw[:1] in (b"{", b"[") else {"raw": raw[:120].decode("utf-8", "replace")}
if "data" in d:
    dim = len(d["data"][0]["embedding"])
    print(f"  HTTP {st} -> dimension {dim}, via {d.get('mesh_route',{}).get('target')}, "
          f"served {d.get('mesh_route',{}).get('served')}")
else:
    show("/v1/embeddings", st, raw)

print()
print("=== POST: audio/speech (OGAD is the estate's only TTS) ===")
st, raw, ct = C.call("POST", "/v1/audio/speech", {
    "model": "", "input": "Mesh speaks.", "voice": "default"}, timeout=180)
if st == 200 and isinstance(raw, bytes) and raw[:4] == b"RIFF":
    print(f"  HTTP {st} -> audio/wav, {len(raw)} bytes")
else:
    show("/v1/audio/speech", st, raw, ct)

print()
print("=== POST: images/generations ===")
st, raw, _ = C.call("POST", "/v1/images/generations",
                  {"model": "", "prompt": "a small blue circle", "size": "256x256"},
                  timeout=300)
d = json.loads(raw) if raw[:1] in (b"{", b"[") else {"raw": raw[:160].decode("utf-8", "replace")}
if "data" in d:
    print(f"  HTTP {st} -> {len(d['data'])} image(s), via {d.get('mesh_route',{}).get('target')}")
else:
    show("/v1/images/generations", st, raw)
