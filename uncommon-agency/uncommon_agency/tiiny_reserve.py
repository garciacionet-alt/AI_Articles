#!/usr/bin/env python3
"""uncommon-agency-reserve — reserve a Tiiny box, or ask what is free.

The mesh is the authority on reservations. This talks to it over HTTP, so
the answer is the same answer every agent gets.

    uncommon-agency-reserve --list                    what is free, and who has what
    uncommon-agency-reserve --any --for 20m           take a free box for 20 minutes
    uncommon-agency-reserve --device tiiny-a ...    take a named box
    uncommon-agency-reserve --release <id>            give a box back early
    uncommon-agency-reserve --release <id> --force    take it back from whoever holds it

The agent name comes from --agent, or the TIINY_AGENT environment variable,
or the hostname. It identifies who is asking; it is not a credential. The
mesh key is the credential, and it comes from TIINY_MESH_KEY.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import urllib.error
import urllib.request
from urllib.parse import urlencode

from . import config_paths  # noqa: E402

MESH_URL_DEFAULT = "http://127.0.0.1:8767"

def mesh_url() -> str:
    """The mesh's root, without the OpenAI ``/v1`` suffix.

    TIINY_MESH_URL is documented as the OpenAI-compatible base, and that
    ends in ``/v1``. The mesh's own routes live at the root
    (``/mesh/availability``), so the suffix is stripped here rather than
    making every caller remember which of the two it has.
    """
    value = config_paths.env("TIINY_MESH_URL")
    root = (value or MESH_URL_DEFAULT).rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3]
    return root

def mesh_key() -> str:
    return config_paths.env("TIINY_MESH_KEY")

def agent_name(explicit: str = "") -> str:
    """Who is asking. Falls back to the hostname."""
    for candidate in (explicit, os.environ.get("TIINY_AGENT", "")):
        if candidate and candidate.strip():
            return candidate.strip()
    return socket.gethostname()

def call(path: str, method: str = "GET", body: dict | None = None,
         agent: str = "") -> tuple[int, dict | str]:
    headers = {"Accept": "application/json"}
    key = mesh_key()
    if key:
        headers["Authorization"] = "Bearer " + key
    if agent:
        headers["X-Tiiny-Agent"] = agent
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(mesh_url() + path, data=data,
                                     headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.loads(response.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, raw
    except Exception as exc:
        return 0, f"could not reach the mesh at {mesh_url()}: {exc}"

def fmt_seconds(seconds: int) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m"
    return f"{minutes // 60}h{minutes % 60:02d}m"

def show_list(agent: str) -> int:
    status, payload = call("/mesh/availability", agent=agent)
    if status != 200:
        print(payload, file=sys.stderr)
        return 1
    targets = (payload or {}).get("targets") or []
    if not targets:
        print("no Tiiny boxes are configured in the mesh")
        return 0
    print(f"{'DEVICE':14s} {'STATE':10s} {'HELD BY':14s} {'FOR':7s}  PURPOSE")
    print("-" * 78)
    for row in targets:
        who = row.get("reserved_by") or "-"
        left = fmt_seconds(row.get("reserved_for") or 0) if row.get("reserved_by") else "-"
        purpose = (row.get("purpose") or "")[:34]
        state = row.get("state") or "free"
        if state == "reserved" and row.get("busy"):
            state = "res+busy"
        print(f"{row.get('device',''):14s} {state:10s} {who:14s} {left:7s}  {purpose}")
    reservations = (payload or {}).get("reservations") or []
    if reservations:
        print()
        for entry in reservations:
            print(f"  id {entry.get('id')}  {entry.get('device')}  "
                  f"owner {entry.get('owner')}  expires in {fmt_seconds(entry.get('expires_in') or 0)}")
    return 0

def do_reserve(args, agent: str) -> int:
    devices: list[str] = []
    if args.device:
        devices = [d.strip() for d in args.device.split(",") if d.strip()]
    if args.any:
        status, payload = call("/mesh/availability", agent=agent)
        if status != 200:
            print(payload, file=sys.stderr)
            return 1
        free = [r.get("device") for r in (payload or {}).get("targets") or []
                if r.get("state") == "free"]
        if not free:
            print("no Tiiny box is free right now:")
            for r in (payload or {}).get("targets") or []:
                who = r.get("reserved_by") or ("busy" if r.get("busy") else "free")
                print(f"  {r.get('device')}: {r.get('state')} ({who})")
            return 2
        devices = [free[0]]
        print(f"taking {devices[0]}")

    if not devices:
        print("give a box: --device tiiny-a, or --any to take any free one", file=sys.stderr)
        return 2

    body = {
        "devices": devices,
        "agent": agent,
        "ttl": int(args.minutes * 60) if args.minutes else int(args.for_seconds),
        "purpose": args.task or "",
    }
    status, payload = call("/mesh/reservations", method="POST", body=body, agent=agent)
    if status not in (200, 201):
        if isinstance(payload, dict):
            print(payload.get("error") or payload, file=sys.stderr)
            if payload.get("reservable"):
                print("reservable: " + ", ".join(payload["reservable"]), file=sys.stderr)
        else:
            print(payload, file=sys.stderr)
        return 1
    reservation = (payload or {}).get("reservation") or {}
    print(f"reserved {reservation.get('device')} for {fmt_seconds(reservation.get('expires_in') or 0)}")
    print(f"  id: {reservation.get('id')}")
    if reservation.get("purpose"):
        print(f"  for: {reservation.get('purpose')}")
    print(f"  release: uncommon-agency-reserve --release {reservation.get('id')}")
    return 0

def do_release(args, agent: str) -> int:
    path = f"/mesh/reservations/{args.release}"
    if args.force:
        path += "?force=1"
    status, payload = call(path, method="DELETE", agent=agent)
    if status != 200:
        if isinstance(payload, dict):
            print(payload.get("message") or payload, file=sys.stderr)
        else:
            print(payload, file=sys.stderr)
        return 1
    print((payload or {}).get("message") or "released")
    return 0

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="uncommon-agency-reserve")
    parser.add_argument("--list", action="store_true",
                        help="show what is free and who holds what")
    parser.add_argument("--any", action="store_true",
                        help="reserve any free box")
    parser.add_argument("--device", default="",
                        help="the box to reserve (comma-separated for several)")
    parser.add_argument("--for", dest="for_seconds", type=int, default=900,
                        help="how long, in seconds (default: 900)")
    parser.add_argument("--minutes", type=int, default=0,
                        help="how long, in minutes (overrides --for)")
    parser.add_argument("--task", default="",
                        help="what the reservation is for")
    parser.add_argument("--agent", default="",
                        help="who is asking (default: $TIINY_AGENT or the hostname)")
    parser.add_argument("--release", default="",
                        help="release a reservation by id")
    parser.add_argument("--force", action="store_true",
                        help="release somebody else's reservation")
    args = parser.parse_args(argv)

    agent = agent_name(args.agent)
    if args.list:
        return show_list(agent)
    if args.release:
        return do_release(args, agent)
    return do_reserve(args, agent)

if __name__ == "__main__":
    raise SystemExit(main())
