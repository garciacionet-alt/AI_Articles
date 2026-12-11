#!/usr/bin/env python3
"""Exercise the multipart transcription path.

Loops the gateway on itself: ask OGAD for speech, then transcribe the WAV
it produced. If the round trip works, both the multipart parser and the
ASR route are proven.
"""
import json
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import meshclient as C  # noqa: E402


def post_multipart(path, fields, files, timeout=240):
    boundary = "----meshtest" + uuid.uuid4().hex[:12]
    body = b""
    for k, v in fields.items():
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n"
                 f"{v}\r\n").encode()
    for k, (fname, ctype, data) in files.items():
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"; "
                 f"filename=\"{fname}\"\r\nContent-Type: {ctype}\r\n\r\n").encode()
        body += data + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        C.GW + path, data=body,
        headers={"Authorization": f"Bearer {C.key()}",
                 "Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(), r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers.get("Content-Type", "")
    except Exception as e:
        return None, f"{type(e).__name__}: {e}".encode(), ""


print(f"  gateway: {C.GW}")
print("=== 1. ask OGAD for speech (through the gateway) ===")
st, raw, ct = C.call("POST", "/v1/audio/speech",
                     {"model": "", "input": "The mesh transcribes what it speaks.",
                      "voice": "default"}, timeout=180)
if st != 200 or raw[:4] != b"RIFF":
    print(f"  TTS failed: HTTP {st} {raw[:160].decode('utf-8','replace')}")
    raise SystemExit(1)
print(f"  HTTP {st} -> audio/wav, {len(raw)} bytes (WAVE magic at {raw.find(b'WAVE')})")

print()
print("=== 2. transcribe that WAV (multipart, through the gateway) ===")
st, raw, ct = post_multipart("/v1/audio/transcriptions",
                              {"model": "", "response_format": "json"},
                              {"file": ("probe.wav", "audio/wav", raw)}, timeout=240)
text = raw[:300].decode("utf-8", "replace")
print(f"  HTTP {st}  {ct.split(';')[0]}")
print(f"  body: {text}")
try:
    d = json.loads(raw)
    if "text" in d:
        print()
        print(f"  transcript: {d['text']!r}")
        print(f"  routed to  : {d.get('mesh_route',{}).get('target')} "
              f"({d.get('mesh_route',{}).get('served')})")
except Exception:
    pass
