#!/usr/bin/env python3
"""What speakers does a Tiiny TTS model accept, and why did Kokoro fail?"""
import json
import sys
from pathlib import Path

sys.path.insert(0, "/Users/you/Library/Documents/clouddocs/<vault>/projects/UncommonAgency")
import mesh as M  # noqa: E402

m = M.Mesh.load()
ant = m.by_id["tiiny-a"]
octo = m.by_id["tiiny-b"]

SPK_NAMES = [
    "spk_Aria", "spk_Nicole", "spk_Russell", "spk_James", "spk_Michael",
    "spk_Olivia", "spk_Chelsie", "spk_Serena", "spk_Sunny", "spk_Shimmer",
    "spk_Emily", "spk_Ethan", "spk_Brian", "spk_Liam", "spk_Charlotte",
    "spk_Evelyn", "spk_Adam", "spk_Samuel",
    "Cherry", "Ethan", "Noah", "Jennifer", "Evan", "Aria", "Dylan", "Roy",
    "Kokoro", "af_heart", "af_bella", "af_nicole", "am_adam", "am_michael",
    "bf_emma", "bf_isabella", "bm_george", "bm_lewis",
]

m = M.Mesh.load()


def try_voices(target_id, model, voices):
    t = m.by_id[target_id]
    b = m.borrow(t, model)
    if not b.get("ok"):
        print(f"  could not borrow {model}: {b.get('error')}")
        return []
    good = []
    try:
        for voice in voices:
            body = {"model": model, "input": "Testing.", "voice": voice}
            st, payload, _ = M._request(t.base_url.rstrip("/") + "/audio/speech",
                                         t.key(), method="POST", body=body, timeout=150)
            if st == 200:
                size = len(payload) if isinstance(payload, (bytes, bytearray)) else "?"
                print(f"    {voice!r:16s} HTTP 200  {size}")
                good.append(voice)
            else:
                msg = ""
                if isinstance(payload, dict):
                    e = payload.get("error")
                    msg = (e.get("message") if isinstance(e, dict) else str(e))[:64]
                print(f"    {voice!r:16s} HTTP {st}  {msg}")
    finally:
        m.unborrow(t, model, b.get("was_resident", []))
    after = [r["model_id"] for r in M.catalogue(t)["models"] if r.get("status") == "running"]
    print(f"    resident restored: {after}")
    return good


print("=== Qwen3-TTS-12Hz-Base on the Octo ===")
g1 = try_voices("tiiny-b", "Qwen/Qwen3-TTS-12Hz-1.7B-Base", SPK_NAMES)

print()
print("=== Kokoro-82M on the Ant ===")
g2 = try_voices("tiiny-a", "hexgrad/Kokoro-82M", SPK_NAMES)

print()
print("=== WORKING VOICES ===")
print("  qwen3-tts-base :", g1[:6])
print("  kokoro-82m     :", g2[:6])
