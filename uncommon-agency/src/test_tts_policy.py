#!/usr/bin/env python3
"""Speak through the mesh, with the TTS primary on one box and the
secondary on the other.

This is the two-box choice, exercised: the policy names a primary and a
secondary for TTS, and the mesh must serve from the primary - loading it
if it is not resident, and putting the box back afterwards.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, "/Users/you/Library/Documents/clouddocs/<vault>/projects/UncommonAgency")
import mesh as M  # noqa: E402
import meshclient as C  # noqa: E402


def resident(target_id):
    m = M.Mesh.load()
    t = m.by_id[target_id]
    st = M.catalogue(t)
    return [r["model_id"] for r in st["models"] if r.get("status") == "running"]


def speak(label, model_hint=""):
    body = {"model": model_hint, "input": "The mesh speaks from a Tiiny.",
            "voice": "default"}
    status, raw, ct = C.call("POST", "/v1/audio/speech", body, timeout=300)
    if status == 200 and raw[:4] == b"RIFF":
        print(f"  {label:34s} HTTP {status}  audio/wav  {len(raw):>7} bytes")
        return True, len(raw)
    print(f"  {label:34s} HTTP {status}  {raw[:180].decode('utf-8','replace')}")
    return False, 0


m = M.Mesh.load()
print("=== the declared policy ===")
for cap in ("tts", "asr"):
    pf = m.policy_for(cap)
    for slot in ("primary", "secondary"):
        e = pf.get(slot)
        if e:
            print(f"  {cap:5s} {slot:9s} {e['entry']}")

print()
print("=== speaking through the policy's PRIMARY ===")
print(f"  tiiny-a resident before : {resident('tiiny-a')}")
ok, n = speak("policy primary (no model named)")
print(f"  tiiny-a resident after  : {resident('tiiny-a')}")

print()
print("=== naming the SECONDARY explicitly ===")
sec = m.policy_for("tts").get("secondary")
if sec:
    ok2, n2 = speak("policy secondary, named", sec["entry"])
    print(f"  tiiny-b resident after : {resident('tiiny-b')}")

print()
print("=== the ant's own state ===")
st = M.catalogue(m.by_id["tiiny-a"])
for r in st["models"]:
    if "Kokoro" in r["model_id"]:
        print(f"  {r['model_id']:28s} status={r.get('status')} npu={r.get('npu_usage')}%")
