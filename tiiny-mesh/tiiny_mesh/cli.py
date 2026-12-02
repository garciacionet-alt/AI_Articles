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



def _setup_wizard(config_arg: str | None) -> int:
    """Interactive setup wizard for new installations.

    Guides the operator through:
      1. Hardware appliance addresses (TiinyAnt, TiinyOcto)
      2. Cloud fallback provider (OpenRouter, MiniMax, OpenAI, Anthropic, or Custom)
      3. Cloud model selection (including custom router model selection)
    """
    path = Path(config_arg).expanduser() if config_arg else _config_path()
    example = _example_path()
    cfg = {}
    if example.exists():
        try:
            with open(example) as fh:
                cfg = json.load(fh)
        except Exception:
            cfg = {}

    print("============================================================")
    print(" TiinyMesh Configuration Setup")
    print("============================================================")
    print(f"Target config file: {path}")

    # 1. Local appliances
    ant_ip = input("TiinyAnt IP or URL [http://192.0.2.10]: ").strip() or "http://192.0.2.10"
    if not ant_ip.startswith("http"):
        ant_ip = f"http://{ant_ip}"

    octo_ip = input("TiinyOcto IP or URL [http://192.0.2.11]: ").strip() or "http://192.0.2.11"
    if not octo_ip.startswith("http"):
        octo_ip = f"http://{octo_ip}"

    # 2. Cloud Fallback Provider Selection
    print("\nSelect Cloud Fallback Provider:")
    print("  1) OpenRouter (Recommended - multi-model aggregator)")
    print("  2) MiniMax (Direct MiniMax API)")
    print("  3) OpenAI (Direct api.openai.com)")
    print("  4) Anthropic (Direct api.anthropic.com)")
    print("  5) Custom / Self-hosted Router")
    choice = input("Enter choice [1-5, default: 1]: ").strip() or "1"

    prov_map = {
        "1": "openrouter",
        "2": "minimax",
        "3": "openai",
        "4": "anthropic",
        "5": "custom",
    }
    prov = prov_map.get(choice, "openrouter")

    # 3. Model selection
    default_models = {
        "openrouter": "google/gemini-2.0-flash",
        "minimax": "MiniMax-M3.1-Flash",
        "openai": "gpt-4o-mini",
        "anthropic": "claude-3-5-haiku-latest",
        "custom": "default-model",
    }
    def_model = default_models.get(prov, "google/gemini-2.0-flash")

    print(f"\nEnter Cloud Fallback Model for {prov}:")
    if prov == "openrouter":
        print("  Popular examples:")
        print("    - google/gemini-2.0-flash")
        print("    - meta-llama/llama-3.3-70b-instruct")
        print("    - anthropic/claude-3.5-haiku")
    model_choice = input(f"Model [{def_model}]: ").strip() or def_model

    # Construct secondary identifier
    secondary_slug = f"{prov}/{model_choice}"

    # Update config structure
    if "targets" not in cfg:
        cfg["targets"] = {}
    if "tiiny-ant" in cfg["targets"]:
        cfg["targets"]["tiiny-ant"]["base_url"] = ant_ip
    if "tiiny-octo" in cfg["targets"]:
        cfg["targets"]["tiiny-octo"]["base_url"] = octo_ip

    if "policy" not in cfg:
        cfg["policy"] = {}
    if "chat" not in cfg["policy"]:
        cfg["policy"]["chat"] = {}
    cfg["policy"]["chat"]["secondary"] = secondary_slug

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)

    print(f"\nConfiguration saved to {path}")
    print(f"  Primary: tiiny-octo / tiiny-ant")
    print(f"  Cloud Secondary: {secondary_slug}")
    print("Run `tiiny-mesh --check` to verify.")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="tiiny-mesh",
        description="OpenAI-compatible gateway across a local Tiiny appliance fleet.",
    )
    parser.add_argument("--config", default=None, help="path to the mesh config JSON")
    parser.add_argument("--check", action="store_true",
                        help="validate the config and print the resolved targets, then exit")
    parser.add_argument("--setup", action="store_true",
                        help="interactive configuration wizard to choose appliances, cloud provider & model")
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8767, help="bind port (default: 8767)")
    args = parser.parse_args(argv)

    if args.check:
        return _check(args.config)
    if args.setup:
        return _setup_wizard(args.config)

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
