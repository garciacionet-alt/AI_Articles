#!/usr/bin/env python3
"""Does the static policy actually route TTS and ASR to the chosen box?

This is the user's third request: with two Tiiny appliances, the operator
chooses whether the SECOND one is the primary or the secondary for TTS
and ASR. This proves the choice is honoured, by changing it and watching
the request land on the box it was told to.

It changes the live config, so it puts it back.
"""
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

import config_paths  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import meshclient as C  # noqa: E402

CFG = config_paths.config_file()
ORIGINAL = CFG.read_text()

def restore():
    CFG.write_text(ORIGINAL)

def policy():
    st, payload = C.js("/mesh/policy", timeout=60)
    return payload

def set_policy(capability, primary="", secondary=""):
    st, raw, _ = C.call("POST", "/mesh/policy",
                         {"capability": capability, "primary": primary,
                          "secondary": secondary}, timeout=60)
    try:
        return st, json.loads(raw)
    except Exception:
        return st, {"raw": raw[:200].decode("utf-8", "replace")}

def tts():
    st, raw, ct = C.call("POST", "/v1/audio/speech",
                         {"model": "", "input": "Mesh speaks.", "voice": "default"},
                         timeout=240)
    if st == 200 and isinstance(raw, bytes) and raw[:4] == b"RIFF":
        return st, f"audio/wav {len(raw)} bytes"
    try:
        d = json.loads(raw)
        e = d.get("error")
        return st, (e.get("message") if isinstance(e, dict) else str(d))[:70]
    except Exception:
        return st, raw[:80].decode("utf-8", "replace")

def asr():
    """Get a WAV from the mesh, then transcribe it."""
    st, raw, ct = C.call("POST", "/v1/audio/speech",
                         {"model": "", "input": "The mesh transcribes what it speaks.",
                          "voice": "default"}, timeout=240)
    if st != 200 or raw[:4] != b"RIFF":
        return st, "no audio to transcribe", None
    import uuid
    boundary = "----probe" + uuid.uuid4().hex[:10]
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"p.wav\"\r\nContent-Type: audio/wav\r\n\r\n").encode() + raw \
        + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        C.GW + "/v1/audio/transcriptions", data=body,
        headers={"Authorization": f"Bearer {C.key()}",
                 "Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            out = r.read().decode("utf-8", "replace")
            d = json.loads(out)
            return r.status, (d.get("text") or "")[:60], d.get("mesh_route", {})
    except Exception as e:
        return None, f"{type(e).__name__}: {str(e)[:60]}", {}

print("=== 1. the policy as it stands ===")
p = policy()
for cap in sorted(p.get("policy", {})):
    slots = p["policy"][cap]
    print(f"  {cap:12s} primary={slots.get('primary'):48s} secondary={slots.get('secondary')}")

print()
print("=== 2. TTS with the policy as it stands ===")
st, note = tts()
print(f"  HTTP {st}  {note}")

print()
print("=== 3. swap TTS to the Octo as PRIMARY ===")
st, res = set_policy("tts", primary="tiiny-b/hexgrad/Kokoro-82M")
print(f"  POST /mesh/policy -> HTTP {st} ok={res.get('ok')}")
st, note = tts()
print(f"  TTS -> HTTP {st}  {note}")
p = policy()
print(f"  policy now: {json.dumps(p['policy'].get('tts'))}")

print()
print("=== 4. ASR with the Octo as primary ===")
st, res = set_policy("asr", primary="tiiny-b/openai/Whisper-large-v3-turbo")
print(f"  POST /mesh/policy -> HTTP {st} ok={res.get('ok')}")
st, text, route = asr()
print(f"  ASR -> HTTP {st}  transcript={text!r}")
print(f"  route -> {json.dumps(route)}")

print()
print("=== 5. put the policy back ===")
restore()
print("  restored")
p = policy()
print(f"  policy now: {json.dumps(p['policy'].get('tts'))}")
print(f"  policy now: {json.dumps(p['policy'].get('asr'))}")
