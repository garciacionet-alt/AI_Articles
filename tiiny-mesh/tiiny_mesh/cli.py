"""The ``tiiny-mesh`` command: check the config, or start the gateway.

The gateway's own ``main()`` starts the server, so a console script that
pointed straight at it would answer ``--help`` by trying to bind a port.
This module is the command line: it parses first, and only starts the
server when that is what was asked for.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path


def _config_path() -> Path:
    """Where the config lives, in the order the gateway itself uses."""
    value = os.environ.get("TIINY_MESH_CONFIG", "").strip()
    if value:
        return Path(value).expanduser()
    home = Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser()
    return home / "mesh" / "config.json"


def _example_path() -> Path:
    return Path(__file__).resolve().parent / "config.example.json"


def _check(config: str | None) -> int:
    """Validate the config and print what it resolves to."""
    path = Path(config).expanduser() if config else _config_path()
    if not path.exists():
        print(f"tiiny-mesh: no config at {path}")
        print(f"copy {_example_path()} to {path} and edit it")
        return 1
    try:
        with open(path) as fh:
            cfg = json.load(fh)
    except json.JSONDecodeError as exc:
        print(f"tiiny-mesh: {path} is not valid JSON: {exc}")
        return 1

    raw = cfg.get("targets") or {}
    if isinstance(raw, dict):
        targets = [(name, spec if isinstance(spec, dict) else {})
                   for name, spec in raw.items()]
    else:
        targets = [(t.get("name") or "?", t) for t in raw if isinstance(t, dict)]

    enabled = [n for n, s in targets if s.get("enabled", True)]
    off = [n for n, s in targets if not s.get("enabled", True)]
    print(f"config: {path}")
    print(f"targets: {len(enabled)} enabled, {len(off)} switched off")
    for name, spec in targets:
        mark = " " if spec.get("enabled", True) else "off"
        url = spec.get("base_url") or spec.get("admin_url") or ""
        print(f"  [{mark:3s}] {name:14s} {url}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="tiiny-mesh",
        description="OpenAI-compatible gateway across a local Tiiny appliance fleet.",
    )
    parser.add_argument("--config", default=None, help="path to the mesh config JSON")
    parser.add_argument("--check", action="store_true",
                        help="validate the config and print the resolved targets, then exit")
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8767, help="bind port (default: 8767)")
    args = parser.parse_args(argv)

    if args.check:
        return _check(args.config)

    # Start the server. The gateway reads its own port and config from the
    # environment, so set them and hand over.
    os.environ["TIINY_MESH_PORT"] = str(args.port)
    if args.config:
        os.environ["TIINY_MESH_CONFIG"] = args.config
    else:
        os.environ.setdefault("TIINY_MESH_CONFIG", str(_config_path()))

    from . import gateway

    gateway.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
