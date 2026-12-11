#!/usr/bin/env python3
"""Can the Octo serve TTS and ASR?

The request is to let the operator choose the second Tiiny as the primary
or secondary for TTS and ASR. Before offering that choice, check that
the Octo can actually do it: its TTS and ASR models must be downloaded,
and borrowing one must make the endpoint work.

Checks, per box:
  1. which TTS / ASR models are downloaded
  2. borrow one, call the endpoint, see whether it answers
  3. restore the device exactly
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh as M  # noqa: E402


def models_for(tid, cap):
    t = M.by_id[tid] if hasattr(M, "by_id") else None
    return t


m = M.Mesh.load()

for tid in ("tiiny-a", "tiiny-b"):
    t = m.by_id[tid]
    st = m.catalogue()
    print(f"=== {tid} ({t.base_url}) ===")
    for cap in ("tts", "asr", "audio_understand"):
        rows = [r for r in st
                if r["target"] == tid
                and cap in (r.get("capabilities") or [])
                and r.get("status") in ("running", "downloaded")]
        print(f"  {cap:16s} ready: {[r['model_id'] for r in rows]}")
    print()

# now try the actual endpoints on the Octo
print("=== Octo: borrow a TTS model and call /v1/audio/speech ===")
octo = m.by_id["tiiny-b"]
st = m.catalogue()
tts = [r for r in st
       if r["target"] == "tiiny-b"
       if "tts" in (r.get("capabilities") or [])
       and r.get("status") == "downloaded"]
if not tts:
    print("  no downloaded TTS model on the Octo")
else:
    model = tts[0]["model_id"]
    print(f"  borrowing {model} (npu {tts[0].get('npu_usage')}%)")
    b = m.borrow(octo, model)
    print(f"    borrow ok={b.get('ok')} was_resident={b.get('was_resident')}")
    if b.get("ok"):
        body = {"model": model, "input": "The Octo speaks.",
                "voice": "default"}
        code, payload, _ = M._request(
            octo.base_url.rstrip("/") + "/audio/speech",
            octo.key(), method="POST", body=body, timeout=180)
        if isinstance(payload, (bytes, bytearray)):
            print(f"    HTTP {code} -> audio, {len(payload)} bytes, "
                  f"WAVE magic at {bytes(payload).find(b'WAVE')}")
            audio = bytes(payload)
        else:
            print(f"    HTTP {code} -> {str(payload)[:220]}")
            audio = None
        m.unborrow(octo, model, b.get("was_resident", []))
        print("    restored")

        # now the ASR half, on a model that is downloaded
        st2 = m.catalogue()
        asr = [r for r in st2
               if r["target"] == "tiiny-b"
               if "asr" in (r.get("capabilities") or [])
               and r.get("status") == "downloaded"]
        if asr and audio:
            am = asr[0]["model_id"]
            print(f"  borrowing {am} and transcribing the audio")
            b2 = m.borrow(octo, am)
            print(f"    borrow ok={b2.get('ok')}")
            if b2.get("ok"):
                import urllib.request
                import uuid
                boundary = "----probe" + uuid.uuid4().hex[:10]
                body2 = (f"--{boundary}\r\nContent-Disposition: form-data; "
                         f"name=\"model\"\r\n\r\n{am}\r\n"
                         f"--{boundary}\r\nContent-Disposition: form-data; "
                         f"name=\"file\"; filename=\"p.wav\"\r\n"
                         f"Content-Type: audio/wav\r\n\r\n").encode() + audio \
                    + f"\r\n--{boundary}--\r\n".encode()
                req = urllib.request.Request(
                    octo.base_url.rstrip("/") + "/audio/transcriptions",
                    data=body2,
                    headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                             "Authorization": "Bearer " + octo.key()},
                    method="POST")
                try:
                    with urllib.request.urlopen(req, timeout=240) as r:
                        out = r.read().decode("utf-8", "replace")
                        print(f"    HTTP {r.status} -> {out[:240]}")
                except Exception as e:
                    body_txt = ""
                    if hasattr(e, "read"):
                        body_txt = e.read().decode("utf-8", "replace")[:240]
                    print(f"    {type(e).__name__}: {str(e)[:120]} {body_txt}")
                m.unborrow(octo, am, b2.get("was_resident", []))
                print("    restored")

print()
print("=== final resident sets ===")
for tid in ("tiiny-a", "tiiny-b"):
    st = m.catalogue()
    run = [r["model_id"] for r in st
           if r["target"] == tid and r.get("status") == "running"]
    print(f"  {tid:12s} {run}")
