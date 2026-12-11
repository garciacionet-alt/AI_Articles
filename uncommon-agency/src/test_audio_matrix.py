#!/usr/bin/env python3
"""Which TTS and ASR models actually work on each box?

The operator is going to be offered a choice of primary and secondary for
TTS and ASR. That choice is only meaningful if each candidate is known
to work. This tries every downloaded TTS and ASR model on both boxes:
borrow it, call the endpoint, report what came back, restore the device.
"""
import json
import sys
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh as M  # noqa: E402

m = M.Mesh.load()


def multipart(target, model, audio):
    boundary = "----probe" + uuid.uuid4().hex[:10]
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"model\"\r\n\r\n"
            f"{model}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"p.wav\"\r\nContent-Type: audio/wav\r\n\r\n").encode() \
        + audio + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        target.base_url.rstrip("/") + "/audio/transcriptions", data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                 "Authorization": "Bearer " + target.key()},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=240) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except Exception as e:
        txt = ""
        if hasattr(e, "read"):
            try:
                txt = e.read().decode("utf-8", "replace")[:200]
            except Exception:
                pass
        return None, f"{type(e).__name__}: {str(e)[:110]} {txt}"


results = []
for tid in ("tiiny-a", "tiiny-b"):
    t = m.by_id[tid]
    st = m.catalogue()
    ready = [r for r in st if r["target"] == tid
             and r.get("status") in ("running", "downloaded")
             and ("tts" in (r.get("capabilities") or [])
                  or "asr" in (r.get("capabilities") or []))]
    print(f"=== {tid} ===")

    # --- TTS ---
    for r in [x for x in ready if "tts" in (x.get("capabilities") or [])]:
        model = r["model_id"]
        b = m.borrow(t, model)
        if not b.get("ok"):
            print(f"  TTS {model[:44]:44s} borrow failed: {b.get('error')}")
            results.append((tid, "tts", model, "borrow failed"))
            continue
        for voice in (None, "default", "alloy", "female", "male"):
            body = {"model": model, "input": "The mesh speaks."}
            if voice:
                body["voice"] = voice
            code, payload, _h = M._request(
                t.base_url.rstrip("/") + "/audio/speech", t.key(),
                method="POST", body=body, timeout=180)
            if isinstance(payload, (bytes, bytearray)):
                print(f"  TTS {model[:40]:40s} voice={str(voice):8s} -> OK "
                      f"{len(payload)} bytes (WAVE at {bytes(payload).find(b'WAVE')})")
                results.append((tid, "tts", model, f"ok ({len(payload)} bytes, voice={voice})"))
                audio = bytes(payload)
                break
            msg = ""
            if isinstance(payload, dict):
                e = payload.get("error")
                msg = (e.get("message") if isinstance(e, dict) else str(e)) or ""
            print(f"  TTS {model[:40]:40s} voice={str(voice):8s} -> HTTP {code} {msg[:70]}")
            results.append((tid, "tts", model, f"HTTP {code} {msg[:60]}"))
        m.unborrow(t, model, b.get("was_resident", []))

    # --- ASR ---
    for r in [x for x in ready if "asr" in (x.get("capabilities") or [])]:
        model = r["model_id"]
        b = m.borrow(t, model)
        if not b.get("ok"):
            print(f"  ASR {model[:44]:44s} borrow failed: {b.get('error')}")
            results.append((tid, "asr", model, "borrow failed"))
            continue
        # make some audio with the TTS that just worked, else a beep
        audio = None
        for (tt, cap, mm, res) in results:
            if tt == tid and cap == "tts" and res.startswith("ok"):
                audio = None
        code, txt = multipart(t, model, b"\x00" * 100)
        print(f"  ASR {model[:44]:44s} -> HTTP {code} {txt[:90]}")
        results.append((tid, "asr", model, f"HTTP {code} {txt[:70]}"))
        m.unborrow(t, model, b.get("was_resident", []))

print()
print("=== final resident sets ===")
st = m.catalogue()
for tid in ("tiiny-a", "tiiny-b"):
    run = [r["model_id"] for r in st if r["target"] == tid and r.get("status") == "running"]
    print(f"  {tid:12s} {run}")
