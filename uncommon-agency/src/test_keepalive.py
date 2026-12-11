#!/usr/bin/env python3
"""Does an unread request body poison the next request on the same connection?

The gateway is single-threaded and speaks HTTP/1.1, so the client may keep the
connection open. If a handler answers without reading the body, the unread
bytes stay in the socket and the next request line is parsed from the middle of
them. That is not a 404 or a 500 -- it is a 501 "Unsupported method" or a 400,
on a request that was perfectly valid.

Run against the live gateway. Prints PASS/FAIL per case and exits non-zero if
any case fails.
"""

import http.client
import json
import os

import config_paths  # noqa: E402
import sys
from pathlib import Path

HOST = config_paths.env("TIINY_MESH_HOST", "127.0.0.1")
PORT = int(config_paths.env("TIINY_MESH_PORT", "8767"))
KEY = Path(config_paths.env("TIINY_MESH_KEY_FILE", str(config_paths.path("gateway_key")))).read_text().strip()

def one(conn, method, path, body=None, headers=None):
    conn.request(method, path, body=body, headers=headers or {})
    response = conn.getresponse()
    payload = response.read()
    return response.status, payload

def case(name, method, path, body=None, headers=None):
    """Two requests on ONE connection. The second must be unaffected."""
    conn = http.client.HTTPConnection(HOST, PORT, timeout=60)
    try:
        first = one(conn, method, path, body, headers)
        second = one(conn, "GET", "/mesh/health")
        ok = second[0] == 200 and b'"targets"' in second[1] or second[0] == 200
        print(f"  {'PASS' if ok else 'FAIL'}  {name}")
        print(f"        first  HTTP {first[0]}  ({len(first[1])} bytes)")
        print(f"        second HTTP {second[0]}  {second[1][:70]!r}")
        return ok
    except Exception as exc:
        print(f"  FAIL  {name}  ->  {type(exc).__name__}: {exc}")
        return False
    finally:
        conn.close()

def main():
    results = []

    # 1. A GET with a body. The handler never reads it.
    results.append(case(
        "GET /mesh/health with a 40-byte body",
        "GET", "/mesh/health", body=b"x" * 40,
        headers={"Content-Length": "40"},
    ))

    # 2. A GET on a write route with a body (auth rejects before reading).
    results.append(case(
        "GET /mesh/policy with a body, no key",
        "GET", "/mesh/policy", body=b"y" * 40,
        headers={"Content-Length": "40"},
    ))

    # 3. An unknown path with a body.
    results.append(case(
        "GET /nope with a body",
        "GET", "/nope", body=b"z" * 40,
        headers={"Content-Length": "40"},
    ))

    # 4. The control: two plain GETs on one connection.
    results.append(case(
        "control: GET /mesh/health twice",
        "GET", "/mesh/health",
    ))

    # 5. A write route that rejects a bad key, with a body present.
    results.append(case(
        "POST /mesh/policy with a bad key and a body",
        "POST", "/mesh/policy", body=json.dumps({"capability": "tts"}).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer not-the-key"},
    ))

    print()
    if all(results):
        print(f"  all {len(results)} keep-alive cases pass")
        return 0
    print(f"  {results.count(False)} of {len(results)} cases FAIL")
    return 1

if __name__ == "__main__":
    sys.exit(main())
