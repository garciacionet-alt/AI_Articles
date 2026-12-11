#!/usr/bin/env python3
"""Does the background upload work end to end?

Makes a real PNG, uploads it, checks it is served back, checks it is
removed again, and checks the config is updated. The image is a gradient,
so it is visibly a picture and not a placeholder.
"""
import json
import struct
import sys
import urllib.error
import urllib.request
import zlib
from pathlib import Path

import config_paths  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
import meshclient as C  # noqa: E402

def make_png(width=320, height=200):
    """A small PNG with a diagonal gradient, written by hand."""
    raw = b""
    for y in range(height):
        raw += b"\x00"  # filter type 0
        for x in range(width):
            raw += bytes((
                (x * 255) // width,
                (y * 255) // height,
                128,
            ))

    def chunk(tag, data):
        c = tag + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))

png = make_png()
print(f"=== 1. made a {len(png)}-byte PNG ===")

print()
print("=== 2. upload it ===")
st, raw, ct = C.call("POST", "/ui/background", raw=png, ctype="image/png", timeout=60)
try:
    body = json.loads(raw)
except Exception:
    body = {"raw": raw[:120].decode("utf-8", "replace")}
print(f"  HTTP {st}  {json.dumps(body)[:160]}")

print()
print("=== 3. is it served back, byte for byte? ===")
st, got, ct = C.call("GET", "/ui/background", timeout=60)
print(f"  HTTP {st}  {ct}  {len(got)} bytes")
print(f"  identical to what was uploaded: {got == png}")

print()
print("=== 4. does the dashboard now know about it? ===")
st, payload = C.js("/mesh/ui", timeout=90)
theme = payload.get("theme") or {}
print(f"  theme.background_url : {theme.get('background_url')}")
print(f"  theme.accent         : {theme.get('accent')}")

print()
print("=== 5. is the file on disk, and private? ===")
bg = config_paths.path("background.img")
if bg.exists():
    import os
    mode = oct(os.stat(bg).st_mode & 0o777)
    print(f"  {bg}  {bg.stat().st_size} bytes  mode {mode}")
else:
    print("  (not found at the expected path)")

print()
print("=== 6. a bad type is refused ===")
st, raw, ct = C.call("POST", "/ui/background", raw=b"not an image",
                      ctype="text/plain", timeout=60)
print(f"  HTTP {st}  {raw[:100].decode('utf-8','replace')}")

print()
print("=== 7. remove it ===")
st, raw, ct = C.call("DELETE", "/ui/background", timeout=60)
print(f"  HTTP {st}  {raw[:100].decode('utf-8','replace')}")
st, got, ct = C.call("GET", "/ui/background", timeout=60)
print(f"  GET after removal: HTTP {st}  {got[:80].decode('utf-8','replace')}")
