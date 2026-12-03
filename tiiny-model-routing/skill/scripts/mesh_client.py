#!/usr/bin/env python3
"""mesh_client.py — the mesh gateway's client, without the Hermes host.

The routing plugin reads the mesh through the Hermes plugin API, and the
controller reads it through its own copy of the functions. A reader who
installed the wheel has neither: they get the command line tools, and with
them a router that cannot see who holds which appliance.

This module is the shared client. It is standard library only, it has no
import of the Hermes host at module level, and every function degrades to
"I do not know" rather than raising. That last rule is the important one:
a missing answer is not a reason to refuse work, it is a reason to work
without the extra information.

It ships beside the scripts that use it, and inside the installed package
as a sibling module, so the same file serves all three layouts:

    skills/tiiny-model-routing/scripts/     the skill
    tiiny-model-routing/scripts/            the published article
    tiiny_mesh_router/                      the installed package

Functions:

    mesh_url()          the gateway root, with /v1 and /chat/completions stripped
    mesh_key()          the bearer key, if one has been issued
    agent_identity()    who this caller is, for the mesh's reservation system
    mesh_availability() what the mesh says about the boxes
    mesh_request()      a JSON request to any mesh route
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path

#: Where the gateway listens when nothing says otherwise. Localhost, because
#: the mesh is a thing that runs on the machine that owns the appliances.
MESH_URL_DEFAULT = "http://127.0.0.1:8767"

#: How long a read of the fleet's state may take before we give up and
#: answer "unknown". The gateway is local, so this is generous.
DEFAULT_TIMEOUT = 10.0


def _env(name: str) -> str:
    """Read a setting the way Hermes reads it: the dotenv first, then the
    process environment.

    The dotenv comes first because that is where Hermes keeps it. The
    process environment usually does NOT have it, so reading only
    ``os.environ`` silently falls back to the default host and talks to
    the wrong mesh. The import is inside the try because this module has
    to work on a machine that has never heard of Hermes.
    """
    value = ""
    try:
        from hermes_cli.config import get_env_value_prefer_dotenv

        value = get_env_value_prefer_dotenv(name) or ""
    except Exception:
        value = ""
    return (value or os.environ.get(name) or "").strip()


def mesh_url() -> str:
    """The mesh gateway's root URL.

    ``TIINY_MESH_URL`` is the OpenAI-compatible base - it ends in ``/v1``
    because that is where a chat client posts. The mesh's own routes hang
    off the root, so the ``/v1`` is stripped here.
    """
    url = (_env("TIINY_MESH_URL") or MESH_URL_DEFAULT).strip()
    for suffix in ("/chat/completions", "/v1"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
            break
    return url.rstrip("/")


def mesh_key() -> str:
    """The mesh's bearer key, if one has been issued.

    Three places, in order: the dotenv, the process environment, and the
    key file the gateway writes. The key file is last because a reader on
    a machine that runs the gateway is the common case, and a reader on a
    machine that does not has no key to find.
    """
    key = _env("TIINY_MESH_KEY")
    if key:
        return key
    try:
        first = Path(os.path.expanduser("~/.hermes/mesh/gateway_key")).read_text().splitlines()[0].strip()
        return first
    except Exception:
        return ""


def agent_identity() -> str:
    """Who this caller is, for the mesh's reservation system.

    The mesh asks "is this box reserved, and by whom?" so that a box one
    agent has claimed is not handed to another. The answer has to name the
    agent, so this reads it from the environment.

    ``TIINY_AGENT`` is the explicit form. The Hermes profile name is the
    useful default, because a router running under one profile is a
    different agent from one running under another and the two must not
    collide on a box.
    """
    for var in ("TIINY_AGENT", "HERMES_PROFILE", "HERMES_AGENT"):
        value = (os.environ.get(var) or "").strip()
        if value:
            return value
    return "hermes"


def mesh_request(method, path, payload=None, timeout: float = DEFAULT_TIMEOUT,
                 agent: str = ""):
    """Send a JSON request to the mesh gateway and return ``(status, data)``.

    ``status`` is the HTTP status code, or ``None`` when the mesh could not
    be reached at all - connection refused, DNS failure, timeout, malformed
    JSON. ``data`` is the parsed JSON body, or ``None``.

    THIS FUNCTION MUST NEVER RAISE. A caller that is only trying to learn
    what the mesh knows must not be brought down by the mesh being down.

    ``agent`` names the caller for the mesh's reservation system. It has to
    be the same string the controller used to take the reservation, because
    the mesh only lets the holder release its own.
    """
    url = mesh_url() + path
    headers = {"Accept": "application/json"}
    key = mesh_key()
    if key:
        headers["X-Mesh-Key"] = key
    headers["X-Tiiny-Agent"] = agent or agent_identity()

    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
            try:
                return response.status, json.loads(body)
            except Exception:
                return response.status, None
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", "replace")
        except Exception:
            pass
        try:
            return exc.code, json.loads(body)
        except Exception:
            return exc.code, None
    except Exception:
        return None, None


def mesh_availability(timeout: float = DEFAULT_TIMEOUT) -> dict:
    """What the mesh says about the boxes, as ``{device: row}``.

    Empty on any failure. The mesh is the authority on reservations, but
    a mesh that cannot be reached is not a reason to refuse work - it is
    a reason to work without the extra information.
    """
    status, payload = mesh_request("GET", "/mesh/availability", timeout=timeout)
    if status is None or not isinstance(payload, dict):
        return {}
    rows = payload.get("targets")
    if not isinstance(rows, list):
        return {}
    return {str(row.get("device")): row for row in rows if isinstance(row, dict)}
