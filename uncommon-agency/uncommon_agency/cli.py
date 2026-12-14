"""The ``uncommon-agency`` command: check the config, or start the gateway.

The gateway's own ``main()`` starts the server, so a console script that
pointed straight at it would answer ``--help`` by trying to bind a port.
This module is the command line: it parses first, and only starts the
server when that is what was asked for.

**One consequence of the operator commands, stated so a reader can find it.**
``uninstall`` and ``agent`` are subcommands of THIS parser, so a stray
positional argument on the no-subcommand path is now reported by argparse as
``argument {uninstall,agent}: invalid choice: 'x' (choose from 'uninstall',
'agent')`` where it used to be reported as ``unrecognized arguments: x``. A
stray *flag* is unchanged and still says ``unrecognized arguments``. Every
flag behaves exactly as it did, and an argument that was already an error is
still an error; only the wording of that one message changed. A script that
passes a positional and matches on the old message needs the new one.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.request
from pathlib import Path

from . import config_paths  # noqa: E402

def _config_path() -> Path:
    """Where the config lives, in the order the gateway itself uses."""
    value = config_paths.env("TIINY_MESH_CONFIG")
    if value:
        return Path(value).expanduser()
    return config_paths.config_file()

def _example_path() -> Path:
    return Path(__file__).resolve().parent / "config.example.json"

def _is_zipapp() -> bool:
    """True when running from inside a standalone zipapp archive (with or without .pyz suffix)."""
    import zipfile

    for parent in Path(__file__).resolve().parents:
        if parent.is_file() and zipfile.is_zipfile(parent):
            return True
    return False


def _is_tiiny_host(timeout: float = 1.0) -> bool:
    """True when running directly on a TiinyOS appliance.

    TiinyOS exposes its governed API on loopback port 80 (answering HTTP 200,
    401, or 403 even before a bearer token is configured), whereas a desktop
    machine has no Tiiny admin endpoint on 127.0.0.1:80. ``UA_FORCE_TIINY_HOST``
    allows deterministic testing ("1" forces True, "0" forces False).
    """
    forced = os.environ.get("UA_FORCE_TIINY_HOST", "").strip().lower()
    if forced in ("1", "true", "yes"):
        return True
    if forced in ("0", "false", "no"):
        return False
    import urllib.error
    for path in ("/api/v1/sys/status", "/api/v1/npu/status"):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:80{path}", timeout=timeout) as resp:
                if resp.status in (200, 401, 403):
                    return True
        except urllib.error.HTTPError as err:
            if err.code in (401, 403):
                return True
        except Exception:
            pass
    return False


def _check(config: str | None) -> int:
    """Validate the config and print what it resolves to."""
    path = Path(config).expanduser() if config else _config_path()
    if not path.exists():
        print(f"uncommon-agency: no config at {path}")
        if _is_zipapp():
            print(f"run `uncommon-agency --setup --config {path}` to create one")
        else:
            print(f"copy {_example_path()} to {path} and edit it, or run `uncommon-agency --setup`")
        return 1
    try:
        with open(path) as fh:
            cfg = json.load(fh)
    except json.JSONDecodeError as exc:
        print(f"uncommon-agency: {path} is not valid JSON: {exc}")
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

#: The local inference servers a mesh can use, and where each one listens.
#: All three speak the OpenAI API on the loopback address, so each one is
#: just a base URL - and a machine with none of them is a normal machine.
LOCAL_SERVERS = (
    ("ollama", "Ollama", "http://127.0.0.1:11434/v1"),
    ("lmstudio", "LM Studio", "http://127.0.0.1:1234/v1"),
    ("ogad", "Off Grid AI Desktop", "http://127.0.0.1:7878/v1"),
)

#: The cloud providers, the env var each key is read from, and a model
#: id that is offered as the default. The cloud is the PAID tier: it is
#: the fallback when a local target cannot serve, and the only tier that
#: costs money per token.
CLOUD_PROVIDERS = (
    ("openrouter", "OpenRouter - many models behind one key",
     "https://openrouter.ai/api/v1", "OPENROUTER_API_KEY",
     "google/gemini-3.8-flash"),
    ("minimax", "MiniMax", "https://api.minimax.io/v1", "MINIMAX_API_KEY",
     "MiniMax-M3.1-Flash"),
    ("openai", "OpenAI", "https://api.openai.com/v1", "OPENAI_API_KEY",
     "gpt-4o-mini"),
    ("anthropic", "Anthropic", "https://api.anthropic.com",
     "ANTHROPIC_API_KEY", "claude-3-5-haiku-latest"),
)

#: What an appliance can do. Every Tiiny carries the same catalogue, so
#: the list is the same for every box a reader adds.
APPLIANCE_CAPABILITIES = [
    "chat", "vision", "embedding", "rerank", "asr", "tts", "image_gen",
    "ocr", "audio_understand", "music_gen", "classification", "video_gen",
    "three_d",
]

def _ask(prompt: str, default: str = "") -> str:
    """One question, and an answer that is never a traceback.

    A reader who pipes the wizard in, or presses Ctrl-D, gets the default
    rather than an EOFError in the middle of a setup.
    """
    try:
        answer = input(prompt).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return default
    return answer or default

def _probe_local(base_url: str, timeout: float = 1.5) -> int:
    """How many models a local server is offering, or 0 if it is not there.

    A local server speaks plain HTTP on the loopback address, so this
    needs no SSL context and no credential.
    """
    url = base_url.rstrip("/")
    if not url.endswith("/models"):
        url += "/models"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return 0
    data = payload.get("data")
    return len(data) if isinstance(data, list) else 0

def _provider_name(label: str) -> str:
    """The provider's short name, without the menu description.

    The menu line reads "OpenRouter - many models behind one key", but
    a prompt that says "Model for OpenRouter - many models behind one
    key" reads like a sentence that lost its subject.
    """
    return label.split(" - ", 1)[0].strip()

def _setup_wizard(config_arg: str | None) -> int:
    """Interactive setup wizard for new installations.

    It asks four things, and every one of them has a "none" answer,
    because the possible setups are:

      * appliances   - zero, one, or several Tiiny boxes
      * local servers - Ollama, LM Studio, Off Grid AI Desktop, or none
      * cloud        - one or more of OpenRouter, MiniMax, OpenAI,
                       Anthropic, a custom router, or none at all
      * credentials  - the NAME of the env var that holds each key

    A mesh with no appliance and no cloud target is still a valid mesh: a
    local server can serve every capability on its own. Nothing here
    assumes a particular number of boxes, and nothing here assumes the
    reader has a cloud account.

    The wizard writes a config that matches the answers and prints what
    it wrote, so the operator can see what they have and what they are
    missing rather than finding out from a failed request.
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
    targets = cfg.setdefault("targets", {})

    print("=" * 62)
    print(" Uncommon Agency setup")
    print("=" * 62)
    print(f"Config file: {path}")
    print()
    print("Before you begin — helpful details to have handy:")
    print("  • Tiiny appliance(s):  a short name, IP address (e.g. 192.168.x.x)")
    print("                         or .local hostname for any remote box, and your")
    print("                         TiinyOS API / bearer token (TiinyOS Settings ->")
    print("                         API key, or `tiiny auth key --device-address <ip>`).")
    print("  • Local servers (opt): Ollama, LM Studio, or Off Grid AI Desktop")
    print("                         (probed automatically on this machine).")
    print("  • Cloud APIs (opt):    provider name(s) and the env var name holding")
    print("                         each API key (you never paste secrets here).")
    print()
    print("You do not need everything right now — every question has a 'none'")
    print("answer, and you can add, edit, or change any target, fallback, or")
    print("preference later in the dashboard's Settings tab.")
    print()

    if sys.stdin.isatty() or os.environ.get("UA_WIZARD_PREFLIGHT") == "1":
        while True:
            ready = _ask(
                "Ready to begin? [C]ontinue / [W]ait / [Q]uit [C]: ", "c"
            ).lower()
            if ready in ("q", "quit"):
                print("Setup cancelled — nothing was changed. Run `uncommon-agency --setup` when ready.")
                return 0
            if ready in ("w", "wait"):
                again = _ask(
                    "Paused while you gather details. Press Enter to continue (or 'q' to quit): ",
                    "c",
                ).lower()
                if again in ("q", "quit"):
                    print("Setup cancelled — nothing was changed. Run `uncommon-agency --setup` when ready.")
                    return 0
                break
            if ready in ("c", "continue", ""):
                break
            print("    Please enter C (continue), W (wait), or Q (quit).")
        print()

    # -- 1. appliances ----------------------------------------------------
    on_tiiny = _is_tiiny_host()
    appliances = []
    if on_tiiny:
        print("Detected TiinyOS appliance on this machine (http://127.0.0.1:80).")
        inc = _ask("Include this Tiiny appliance as a local target? [Y/n]: ", "y").lower()
        if inc not in ("n", "no"):
            local_name = _ask("Name for this appliance [local-tiiny]: ", "local-tiiny")
            appliances.append((local_name, "http://127.0.0.1:80"))
            print(f"    -> {local_name} at http://127.0.0.1:80")
        raw = _ask("How many additional Tiiny appliances do you have? [0]: ", "0")
    else:
        raw = _ask("How many Tiiny appliances do you have? [0]: ", "0")
    try:
        wanted_appliances = max(0, min(8, int(raw)))
    except ValueError:
        wanted_appliances = 0

    for index in range(wanted_appliances):
        slot = len(appliances)
        default_name = (("tiiny-a", "tiiny-b")[slot]
                        if slot < 2 else f"tiiny-{slot + 1}")
        default_url = f"http://192.0.2.{10 + slot}"
        name = _ask(f"Appliance {slot + 1} name [{default_name}]: ", default_name)
        url = _ask(f"Appliance {slot + 1} address (IP or hostname.local) [{default_url}]: ", default_url)
        if not url.startswith("http"):
            url = "http://" + url
        # Warn gently if the entered host looks like a bare nickname (no dot, not localhost).
        from urllib.parse import urlparse
        host = (urlparse(url).hostname or "").strip().lower()
        if host and "." not in host and host not in ("localhost", "::1"):
            print(f"    ! Note: '{host}' has no IP or domain suffix; use an IP (e.g. 192.168.x.x) or .local name if DNS cannot resolve it.")
        appliances.append((name, url))
        print(f"    -> {name} at {url}")
    if not appliances:
        print("    -> no appliances. The mesh will use local servers, cloud, or both.")

    # -- 2. local servers ------------------------------------------------
    print("\nLooking for local inference servers on this machine...")
    running = []
    for tid, label, url in LOCAL_SERVERS:
        if on_tiiny and tid == "lmstudio":
            # Port 1234 on a Tiiny appliance is TiinyOS's own internal llama.cpp
            # backend, already governed through port 80 — never mislabel as LM Studio.
            print(f"    {label:22} {url:30} skipped (TiinyOS internal backend; governed via port 80)")
            continue
        models = _probe_local(url)
        state = f"answering ({models} models)" if models else "not answering"
        print(f"    {label:22} {url:30} {state}")
        if models:
            running.append(tid)

    known = [tid for tid, _, _ in LOCAL_SERVERS if not (on_tiiny and tid == "lmstudio")]
    names = ", ".join(running)
    hint = "Enter for none" if not names else "Enter for the default"
    chosen = _ask(f"Use which of these? (comma-separated, {hint}) [{names}]: ",
                  names)
    enabled_local = [t.strip() for t in chosen.split(",") if t.strip() in known]
    if not running:
        print("    -> none of them answered. That is fine: a mesh can run on")
        print("       appliances, on cloud targets, or on both.")

    # -- 3. cloud --------------------------------------------------------
    print("\nCloud provider - the paid tier. Choose as many as you like:")
    for index, (tid, label, url, key_env, model) in enumerate(CLOUD_PROVIDERS, 1):
        print(f"    {index}) {label}")
    custom_choice = len(CLOUD_PROVIDERS) + 1
    none_choice = custom_choice + 1
    print(f"    {custom_choice}) Custom router - any OpenAI-compatible endpoint")
    print(f"    {none_choice}) None - local only")
    print("    Comma-separated, e.g. 1,2. Automatic fallback on local 429 is OFF by default (explicit opt-in).")
    default_choice = str(none_choice)
    raw = _ask(f"Choice(s) [{default_choice}]: ", default_choice)

    chosen_tids = []
    want_custom = False
    want_none = False
    for token in [t.strip().lower() for t in raw.split(",")]:
        if not token:
            continue
        if token in ("none", str(none_choice)):
            want_none = True
        elif token in ("custom", str(custom_choice)):
            want_custom = True
        else:
            try:
                number = int(token)
            except ValueError:
                print(f"    -> ignoring '{token}': that is not one of the choices")
                continue
            if 1 <= number <= len(CLOUD_PROVIDERS):
                tid = CLOUD_PROVIDERS[number - 1][0]
                if tid not in chosen_tids:
                    chosen_tids.append(tid)
            else:
                print(f"    -> ignoring '{token}': that is not one of the choices")

    if want_none and (chosen_tids or want_custom):
        print("    -> 'none' cannot be combined with another choice, so no")
        print("       cloud target will be written.")
        chosen_tids, want_custom = [], False

    clouds = []
    for tid in chosen_tids:
        for provider_tid, label, url, key_env, def_model in CLOUD_PROVIDERS:
            if provider_tid != tid:
                continue
            model = _ask(f"Model for {_provider_name(label)} [{def_model}]: ", def_model)
            key = _ask(f"Env var holding the {_provider_name(label)} key "
                       f"[{key_env}]: ", key_env)
            clouds.append({"tid": tid, "label": label, "url": url,
                           "key_env": key, "model": model})
            print(f"    -> {tid} at {url}")
    if want_custom:
        # A custom router: anything OpenAI-compatible the reader runs.
        url = _ask("Base URL of your router: ")
        if url:
            model = _ask("Model id for your router: ")
            key = _ask("Env var holding the key (Enter if none): ")
            clouds.append({"tid": "custom", "label": "Custom router",
                           "url": url, "key_env": key, "model": model})
            print(f"    -> custom at {url}")
    fallback_secondary = ""
    if not clouds:
        print("    -> no cloud target. Nothing will be paid for by accident.")
    else:
        cand = f"{clouds[0]['tid']}/{clouds[0]['model']}" if clouds[0].get("model") else ""
        if cand:
            fb_ans = _ask(
                f"Allow unpinned chat requests to fall back to {cand} on local HTTP 429? [y/N]: ",
                "n",
            ).lower()
            if fb_ans in ("y", "yes"):
                fallback_secondary = cand
                print(f"    -> cloud fallback enabled: {cand} (exact pins, intent, and local-only never fall back)")
            else:
                print("    -> cloud fallback left OFF (strictly local unless a cloud model is named explicitly).")

    # -- 4. write it ------------------------------------------------------
    template = targets.get("tiiny-a")
    template = dict(template) if isinstance(template, dict) else {}

    for tid, spec in targets.items():
        if isinstance(spec, dict) and spec.get("kind") == "tiiny":
            spec["enabled"] = False

    for index, (name, url) in enumerate(appliances):
        spec = targets.get(name)
        if not isinstance(spec, dict):
            spec = dict(template)
            targets[name] = spec
        spec["kind"] = "tiiny"
        spec["enabled"] = True
        spec["admin_url"] = url
        spec["base_url"] = url.rstrip("/") + "/v1"
        spec["key_env"] = ("TIINY_API_KEY" if index == 0
                           else f"TIINY_API_KEY_{index + 1}")
        spec["priority"] = 10 + index
        spec["capabilities"] = list(APPLIANCE_CAPABILITIES)
        spec["extra_body"] = {"chat_template_kwargs": {"enable_thinking": False}}
        # No keep_resident: that names a model the box may not have
        # downloaded, and the gateway re-loads it on every reboot.
        spec.pop("keep_resident", None)
        spec["note"] = f"appliance {index + 1}"

    for tid, label, url in LOCAL_SERVERS:
        spec = targets.get(tid)
        if isinstance(spec, dict):
            spec["enabled"] = tid in enabled_local

    for tid, label, url, key_env, def_model in CLOUD_PROVIDERS:
        spec = targets.get(tid)
        if isinstance(spec, dict):
            spec["enabled"] = False
    for index, cloud in enumerate(clouds):
        tid = cloud["tid"]
        spec = targets.get(tid)
        if not isinstance(spec, dict):
            spec = {"kind": "openai" if tid != "openrouter" else "openrouter",
                    "priority": 60 + index, "capabilities": ["chat"], "models": []}
            targets[tid] = spec
        spec["kind"] = "openrouter" if tid == "openrouter" else "openai"
        spec["base_url"] = cloud["url"]
        spec["enabled"] = True
        spec["priority"] = 60 + index
        spec["capabilities"] = ["chat"]
        if cloud["model"]:
            spec["models"] = [cloud["model"]]
        if cloud["key_env"]:
            spec["key_env"] = cloud["key_env"]
        else:
            spec.pop("key_env", None)

    # Policy: what serves chat, and what takes over when it cannot.
    enabled_ids = [tid for tid, spec in targets.items()
                   if isinstance(spec, dict) and spec.get("enabled", True)]
    appliance_ids = [name for name, _ in appliances]
    local_ids = [t for t in enabled_local if t in targets]
    primary = appliance_ids[0] if appliance_ids else (local_ids[0] if local_ids else "")
    policy = cfg.setdefault("policy", {})
    chat = policy.setdefault("chat", {})
    chat["primary"] = primary
    chat["secondary"] = fallback_secondary

    # Defaults name a TARGET, not a model: the mesh resolves whatever
    # that target can actually serve, and a pinned model id may not be
    # downloaded on this box.
    defaults = cfg.setdefault("defaults", {})
    for capability in ("chat", "embedding", "asr", "image_gen"):
        old = str(defaults.get(capability) or "")
        old_target = old.split("/")[0] if "/" in old else old
        for candidate in appliance_ids + local_ids:
            spec = targets.get(candidate) or {}
            caps = spec.get("capabilities") or []
            if candidate == old_target or capability in caps:
                defaults[capability] = candidate
                break
        else:
            defaults.pop(capability, None)

    cfg["_comment"] = [
        "Uncommon Agency configuration, written by `uncommon-agency --setup`.",
        "",
        "A TARGET is an id, a base URL, an optional credential, and a kind:",
        "",
        "  kind: tiiny     an appliance. Its catalogue comes from the STORE",
        "                   (GET /api/v1/models/online_models), not /v1/models,",
        "                   because /v1/models lists only what is resident.",
        "                   Has a lifecycle: download / start / stop.",
        "  kind: openai    anything speaking OpenAI /v1. No lifecycle.",
        "  kind: anthropic an Anthropic-style API.",
        "",
        "key_env is the NAME of an env var holding the credential. The value",
        "is never written into this file - it is read from the environment",
        "at call time, from your .env file or your shell.",
        "",
        "Scaling up: add a target, give it its own key_env, and switch it on",
        "with \"enabled\": true. Scaling down: switch one off. The mesh",
        "routes around a target that is switched off.",
        "",
        "Cloud targets are the paid tier, and you can enable more than one.",
        "Automatic fallback on local HTTP 429 is OFF by default (explicit",
        "opt-in). When policy.chat.secondary is empty, prompts stay local",
        "unless a request names a cloud model explicitly; when a secondary is",
        "opted in, exact pins, intent placements, and local-only requests",
        "still never fall back to cloud. Change fallback anytime in the",
        "Settings tab (Cloud Fallback card) or via POST /mesh/fallback.",
        "",
        "Check what this resolves to with:",
        "",
        "    uncommon-agency --check",
    ]

    with open(path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2)

    # -- 5. say what was written -----------------------------------------
    print(f"\nConfiguration saved to {path}\n")
    print("  Targets enabled:")
    for tid in enabled_ids:
        spec = targets.get(tid) or {}
        url = spec.get("base_url") or spec.get("admin_url") or ""
        print(f"    {tid:16} {url}")
    if not enabled_ids:
        print("    (none - the mesh has nowhere to send a request yet)")
    print("\n  Chat routing:")
    print(f"    primary:   {chat.get('primary') or '(not set)'}")
    print(f"    secondary: {chat.get('secondary') or '(not set - no fallback)'}")
    if not chat.get("primary"):
        print("    Nothing serves chat yet. Add a target and set")
        print("    policy.chat.primary in this file.")
    keys = [targets[t].get("key_env") for t in enabled_ids
            if isinstance(targets.get(t), dict) and targets[t].get("key_env")]
    if keys:
        print("\n  Credentials: put the VALUES in your env file, never in here.")
        for name in dict.fromkeys(keys):
            print(f"    {name}=...")
        if on_tiiny or path.parent.name == "uncommon-agency":
            print("    On a Tiiny zero-root install, put values in ~/.config/uncommon-agency/env (mode 0600).")
            print("    For TIINY_API_KEY, use your TiinyOS API / bearer token (TiinyOS Settings -> API key,")
            print("    or `tiiny auth key --device-address <ip>` via the Tiiny CLI).")
        else:
            print("    The file the mesh reads is ~/.hermes/.env by default")
            print("    (TIINY_MESH_ENV points somewhere else).")
    print("\n  Next steps — connect your AI agent:")
    print("    1. Export the Uncommon Agency skill into your harness's skills folder:")
    print("         uncommon-agency skill export <skills-dir>")
    print("       (add --all to also export AGENT-GUIDE.md, ADAPTERS.md, and CONFIGURING-OTHER-AGENTS.md)")
    print("    2. Issue each agent its own scoped key (never share the master gateway key):")
    print("         uncommon-agency agent issue my-agent --scope route --scope read")
    print("    3. Hermes Agent users can configure the provider automatically:")
    print("         uncommon-agency hermes setup")
    print("       Other harnesses (Cursor, Aider, OpenCode, OpenClaw, Goose, Cline):")
    print("       see CONFIGURING-OTHER-AGENTS.md and ADAPTERS.md for manual steps and status.")
    print("\nRun `uncommon-agency --check` to see what the config resolves to.")
    return 0

def _run_uninstall(config: str | None, rest: list) -> int:
    """``uncommon-agency uninstall ...`` - the uninstall's own CLI.

    Every argument after the subcommand is handed to the uninstall
    untouched, including ``--help``: it owns its flags, its scope rule
    and its refusals, and the refusal is the safety property.

    What this resolves is the mesh config, through the same resolver
    every other command here uses, so the uninstall looks at the same
    mesh the gateway does:

    * ``TIINY_MESH_CONFIG`` is the gateway's own contract, and is set
      from ``--config`` or from :func:`_config_path`.
    * ``TIINY_VAULT_CONFIG`` is what ``vault.load_vault_config`` reads
      for the ``vault`` section - the boxes the guarded delete path
      needs. Its default is already the mesh config file, so this only
      bites when a different config is named, and an operator who set
      it deliberately keeps it.
    """
    from . import uninstall

    path = Path(config).expanduser() if config else _config_path()
    os.environ["TIINY_MESH_CONFIG"] = str(path)
    os.environ.setdefault("TIINY_VAULT_CONFIG", str(path))
    return uninstall.main(list(rest))


def _run_upgrade(config: str | None, to: str | None) -> int:
    """Handle the 'upgrade' subcommand.

    Determines target version (PyPI latest if no --to given), checks
    busy state, backs up metadata, runs the upgrade, then reports
    rollback instructions.
    """
    from . import config_paths as cfg
    from . import upgrade

    if config:
        os.environ["TIINY_MESH_CONFIG"] = str(Path(config).expanduser())

    # Resolve target version
    current = upgrade.current_version()
    if to is None:
        check = upgrade.check_for_updates(current)
        if check["available"]:
            to = check["latest"]
        else:
            print(f"Already up to date: {check['message']}")
            return 0
    print(f"Upgrading from {current} to {to}")

    # Check busy
    busy = upgrade.refuse_if_busy()
    if not busy["allowed"]:
        for item in busy["active"]:
            print(f"  - {item}")
        print(f"\n{busy['refuse_msg']}")
        return 1

    # Back up metadata
    backup = upgrade.backup_metadata()
    print(f"Backed up metadata to: {backup['backup_path']}")
    print(f"  files: {', '.join(backup['files']) if backup['files'] else '(none)'}")

    # Get install method
    method = upgrade.detect_install_method()
    print(f"Install method: {method['method']}")

    # Run upgrade via pip
    if method["method"] == "venv" and method["venv_path"]:
        venv = method["venv_path"]
        if hasattr(sys, "base_prefix"):
            pip_cmd = [sys.executable, "-m", "pip", "install",
                       f"uncommon-agency=={to}"]
        else:
            pip_cmd = [f"{venv}/bin/python", "-m", "pip",
                       "install", f"uncommon-agency=={to}"]
    else:
        pip_cmd = [sys.executable, "-m", "pip", "install",
                   f"uncommon-agency=={to}"]

    print(f"Running: {' '.join(pip_cmd)}")
    result = subprocess.run(pip_cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"Upgrade failed: {result.stderr[:500]}")
        # Show rollback instructions
        rb = upgrade.rollback_instruction(current, backup["backup_path"])
        print(f"\n{rb}")
        return 1

    # The package is upgraded. That is NOT the same as "the new code is
    # serving", and reporting the first as if it were the second is how
    # an upgrade ends up being a lie. So: check what is actually running,
    # restart it if it belongs to the package, and verify.
    print(f"Installed {to}.")
    rb = upgrade.rollback_instruction(current, backup["backup_path"])
    url = upgrade.gateway_url()
    plan = upgrade.gateway_restart_plan(to, current)

    if plan["mode"] == "package":
        ok_all = True
        for label in plan["restart_labels"]:
            ok, message = upgrade.restart_gateway(label)
            print(f"  {message}")
            ok_all = ok_all and ok
        if not ok_all:
            print("\nThe gateway could not be restarted automatically.")
            print(f"\n{rb}")
            return 1
        matched, payload = upgrade.verify_running_version(url, to)
        if not matched:
            print("\nThe upgrade installed, but the running gateway did not "
                  "verify as %s:" % to)
            print("  %s" % payload.get("error", payload))
            print("\nThe upgrade is NOT complete. Roll back now with:")
            print(f"\n{rb}")
            return 1
        print(f"Gateway health OK, running version {payload.get('version')}.")
        print(f"\nSuccessfully upgraded to {to}.")
        print(f"Rollback to {current}: pip install 'uncommon-agency=={current}'")
        return 0

    # The gateway is NOT the installed package - it is a separately
    # deployed copy. The package was replaced; the file that serves was
    # not. Say so, and give the exact step that actually changes it.
    print("\nNOTE: the gateway is running a separately deployed copy of "
          "gateway.py,")
    print("not the installed package, so the package upgrade did not change "
          "the")
    print("code that is serving. To finish:")
    if plan["mode"] == "deployed":
        for job in plan["jobs"]:
            print("  1. deploy the new gateway.py to the path the job runs:")
            for arg in job["command"]:
                if arg.endswith("gateway.py"):
                    print("       %s" % arg)
            print("  2. restart it:  launchctl kickstart -k gui/$(id -u)/%s"
                  % job["label"])
    else:
        print("  1. restart the gateway that is serving (no launchd job was "
              "found,")
        print("     so start it the way you normally do)")
    print(f"\nThen check it answers with the new version: {url}/mesh/health")
    print(f"\nRollback to {current}: pip install 'uncommon-agency=={current}'")
    return 0

def _agent_issue(args, agent_registry) -> int:
    """Issue a key. It is printed once and is never stored.

    **Scopes are explicit.** There is no "every scope" default and no
    default at all: a caller who names nothing gets nothing, and the
    registry would refuse an empty scope list anyway. An unknown scope
    is refused here rather than silently dropped - the registry filters
    what it does not recognise, and a typo that quietly grants less
    than was asked for is a failure nobody notices until it matters.
    """
    scopes = list(dict.fromkeys(args.scope))
    unknown = [s for s in scopes if s not in agent_registry.SCOPES]
    if unknown:
        print(f"uncommon-agency: unknown scope(s): {', '.join(unknown)}")
        print(f"  a key may hold: {', '.join(agent_registry.SCOPES)}")
        return 2
    if not scopes:
        print("uncommon-agency: refusing to issue a key with no scopes.")
        print(f"  name at least one --scope ({', '.join(agent_registry.SCOPES)}). "
              "A caller asking for nothing gets nothing, and no scope is "
              "granted by default.")
        return 2
    try:
        row = agent_registry.issue(args.name, owner=args.owner,
                                   scopes=scopes,
                                   model_preferences=args.model_pref,
                                   display_name=args.display_name)
    except ValueError as exc:
        print(f"uncommon-agency: {exc}")
        return 2
    except agent_registry.StoreCorrupt as exc:
        print(f"uncommon-agency: {exc}")
        return 2
    except OSError as exc:
        print(f"uncommon-agency: cannot write the agent registry: {exc}")
        return 2
    agent_registry.audit("issued", row["id"], ",".join(row["scopes"]), True,
                         "issued from the command line")
    print(f"issued to {row['id']}: {', '.join(row['scopes'])}")
    print(f"  key: {row['key']}")
    print(f"  fingerprint: {row['fingerprint']}")
    print("  this is the only time the key is shown: the registry stores its")
    print("  fingerprint, not the key, so it cannot be read back later.")
    print(f"  store: {agent_registry.agent_keys_path()}")
    return 0

def _agent_revoke(args, agent_registry) -> int:
    """Revoke a key. It stops working on the next request."""
    try:
        row = agent_registry.revoke(args.name)
    except agent_registry.StoreCorrupt as exc:
        print(f"uncommon-agency: {exc}")
        return 2
    except OSError as exc:
        print(f"uncommon-agency: cannot write the agent registry: {exc}")
        return 2
    if row.get("error"):
        print(f"uncommon-agency: {row['error']}")
        return 1
    agent_registry.audit("revoked", row["id"], "", True,
                         "revoked from the command line")
    print(f"revoked {row['id']} - its key stops working on the next request")
    return 0

def _run_agent(args) -> int:
    """``uncommon-agency agent issue|revoke`` - the registry's verbs.

    The registry is imported here rather than at module level for the
    same reason the MCP server is: a command that only parses must not
    pull in a module nobody asked for.

    Both verbs write the store ``agent_registry`` resolves - the one
    the gateway reads - because they call the registry's own functions
    and name no path of their own. ``--config`` does not move it: the
    store lives beside the config directory, not inside the config.
    """
    from . import agent_registry

    if args.agent_command == "issue":
        return _agent_issue(args, agent_registry)
    if args.agent_command == "revoke":
        return _agent_revoke(args, agent_registry)
    if args.agent_command == "models":
        from . import hermes_setup
        return hermes_setup.list_curated_models(
            gateway_url=getattr(args, "gateway_url", None),
            targets=getattr(args, "target", None),
            include_downloaded=getattr(args, "include_downloaded", False),
            as_json=getattr(args, "json", False),
        )
    print("uncommon-agency: agent needs a command: issue, revoke, or models")
    return 2


def _run_hermes(args) -> int:
    """``uncommon-agency hermes setup|refresh|doctor|remove``."""
    from . import hermes_setup

    cmd = getattr(args, "hermes_command", None)
    if cmd == "setup":
        return hermes_setup.setup_hermes(
            profiles=getattr(args, "profile", None),
            all_profiles=getattr(args, "all_profiles", False),
            gateway_url=getattr(args, "gateway_url", None),
            hermes_bin=getattr(args, "hermes_bin", None),
            hermes_root=getattr(args, "hermes_root", None),
            targets=getattr(args, "target", None),
            models=getattr(args, "model", None),
            default_model=getattr(args, "default_model", None),
            include_downloaded=getattr(args, "include_downloaded", False),
            reserve=getattr(args, "reserve", False),
            rotate_token=getattr(args, "rotate_token", False),
            allow_untested_hermes=getattr(args, "allow_untested_hermes", False),
            dry_run=getattr(args, "dry_run", False),
            yes=getattr(args, "yes", False),
            as_json=getattr(args, "json", False),
        )
    if cmd == "refresh":
        return hermes_setup.refresh_hermes(
            profiles=getattr(args, "profile", None),
            all_profiles=getattr(args, "all_profiles", False),
            gateway_url=getattr(args, "gateway_url", None),
            hermes_bin=getattr(args, "hermes_bin", None),
            hermes_root=getattr(args, "hermes_root", None),
            include_downloaded=getattr(args, "include_downloaded", False),
            default_model=getattr(args, "default_model", None),
            dry_run=getattr(args, "dry_run", False),
            yes=getattr(args, "yes", False),
            as_json=getattr(args, "json", False),
        )
    if cmd == "doctor":
        return hermes_setup.doctor_hermes(
            profiles=getattr(args, "profile", None),
            gateway_url=getattr(args, "gateway_url", None),
            hermes_bin=getattr(args, "hermes_bin", None),
            hermes_root=getattr(args, "hermes_root", None),
            smoke=getattr(args, "smoke", False),
            smoke_model=getattr(args, "smoke_model", None),
            as_json=getattr(args, "json", False),
        )
    if cmd == "remove":
        return hermes_setup.remove_hermes(
            profiles=getattr(args, "profile", None),
            hermes_bin=getattr(args, "hermes_bin", None),
            hermes_root=getattr(args, "hermes_root", None),
            revoke_token=getattr(args, "revoke_token", False),
            dry_run=getattr(args, "dry_run", False),
            yes=getattr(args, "yes", False),
            as_json=getattr(args, "json", False),
        )
    print("uncommon-agency: hermes needs a command: setup, refresh, doctor, or remove")
    return 2

def _read_shipped_skill_files() -> dict[str, bytes]:
    """Read all shipped skill files whether running from disk or a .pyz ZipApp."""
    import zipfile

    rel_files = (
        "uncommon-agency/SKILL.md",
        "AGENT-GUIDE.md",
        "ADAPTERS.md",
        "CONFIGURING-OTHER-AGENTS.md",
    )
    here = Path(__file__).resolve()
    # 1. Standard on-disk package or flat-tree layout
    for base in (here.parent / "skill", here.parent.parent / "skill"):
        if (base / "uncommon-agency" / "SKILL.md").is_file():
            out: dict[str, bytes] = {}
            for rel in rel_files:
                p = base / rel
                if p.is_file():
                    out[rel] = p.read_bytes()
            return out

    # 2. ZipApp (with or without .pyz suffix, e.g. ~/.local/bin/uncommon-agency)
    archive_path: Path | None = None
    for parent in here.parents:
        if parent.is_file() and zipfile.is_zipfile(parent):
            archive_path = parent
            break
    if archive_path is None:
        for entry in sys.path:
            p = Path(entry)
            if p.is_file() and zipfile.is_zipfile(p):
                archive_path = p
                break
    if archive_path is not None:
        out = {}
        with zipfile.ZipFile(archive_path, "r") as zf:
            names = set(zf.namelist())
            for rel in rel_files:
                member = f"uncommon_agency/skill/{rel}"
                if member in names:
                    out[rel] = zf.read(member)
        if out:
            return out

    return {}


def _run_skill(args) -> int:
    """``uncommon-agency skill export|path`` — export the shipped agent skill.

    Works identically from a pip/venv install and from the standalone .pyz
    ZipApp, and refuses to overwrite an existing skill directory unless
    ``--force`` is passed explicitly.
    """
    cmd = getattr(args, "skill_command", None)
    if cmd == "path":
        here = Path(__file__).resolve()
        for base in (here.parent / "skill", here.parent.parent / "skill"):
            if (base / "uncommon-agency" / "SKILL.md").is_file():
                print(base)
                return 0
        print("Running from a single-file ZipApp (.pyz); there is no unpacked skill directory.")
        print("Export the skill to a directory with:")
        print("  uncommon-agency skill export <skills-dir>          # writes uncommon-agency/SKILL.md")
        print("  uncommon-agency skill export <skills-dir> --all    # also writes AGENT-GUIDE.md, ADAPTERS.md, CONFIGURING-OTHER-AGENTS.md")
        return 0

    if cmd == "export":
        dest_root = Path(args.dest).expanduser()
        include_all = bool(getattr(args, "all", False))
        force = bool(getattr(args, "force", False))

        shipped = _read_shipped_skill_files()
        if "uncommon-agency/SKILL.md" not in shipped:
            print("uncommon-agency: shipped skill files not found in this installation.", file=sys.stderr)
            return 1

        to_write = (
            list(shipped.keys())
            if include_all
            else ["uncommon-agency/SKILL.md"]
        )

        # Nest companion docs cleanly inside <dest>/uncommon-agency/ so the
        # caller's skills directory stays tidy.
        dest_map = {
            rel: (
                dest_root / rel
                if rel.startswith("uncommon-agency/")
                else dest_root / "uncommon-agency" / rel
            )
            for rel in to_write
        }

        # Refuse to clobber any existing target file unless --force was given.
        existing = [target for target in dest_map.values() if target.exists()]
        if existing and not force:
            print("uncommon-agency: refusing to overwrite existing skill file(s):", file=sys.stderr)
            for p in existing:
                print(f"  {p}", file=sys.stderr)
            print("Re-run with --force to overwrite, or pick a different destination directory.", file=sys.stderr)
            return 1

        written: list[Path] = []
        for rel, target in dest_map.items():
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(shipped[rel])
            written.append(target)

        print(f"Exported Uncommon Agency skill to {dest_root / 'uncommon-agency'}:")
        for p in written:
            print(f"  {p}")
        if not include_all:
            print("\nCompanion docs (AGENT-GUIDE.md, ADAPTERS.md, CONFIGURING-OTHER-AGENTS.md)")
            print(f"are also shipped; re-run with `--all` (e.g. `uncommon-agency skill export {dest_root} --all --force`) to export them.")
        print("\nNext steps:")
        print("  • Issue your agent its own scoped key:")
        print("      uncommon-agency agent issue my-agent --scope route --scope read")
        print("  • Hermes Agent users: run `uncommon-agency hermes setup` to wire the provider.")
        print("  • Other harnesses: see CONFIGURING-OTHER-AGENTS.md and ADAPTERS.md (manual setup).")
        return 0

    print("uncommon-agency: skill needs a command: export or path", file=sys.stderr)
    return 2


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="uncommon-agency",
        description="OpenAI-compatible gateway across your Tiiny appliances, "
                    "local inference servers and cloud models.",
    )
    parser.add_argument("--config", default=None, help="path to the mesh config JSON")
    parser.add_argument("--check", action="store_true",
                        help="validate the config and print the resolved targets, then exit")
    parser.add_argument("--setup", action="store_true",
                        help="interactive setup wizard: appliances, local servers and cloud providers (each optional)")
    parser.add_argument("--fingerprint", default=None, metavar="CERT.pem",
                        help="print the SHA-256 fingerprint of a certificate, in "
                             "the SSH known_hosts form and as hex, so it can be "
                             "pinned. This is the operator's side of TLS "
                             "pinning: the pin is the trust anchor.")
    parser.add_argument("--mcp", action="store_true",
                        help="run as an MCP stdio server exposing the Tiiny Vault "
                             "(OWASP, DevDocs, OSV) as tools, instead of serving HTTP")
    parser.add_argument("--version", action="store_true",
                        help="print the current version and exit")
    parser.add_argument("--check-updates", action="store_true",
                        help="query PyPI and report current/latest version")
    parser.add_argument("--host", default="127.0.0.1", help="bind address (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8767, help="bind port (default: 8767)")

    # The operator commands. They are added to THIS parser rather than a
    # second one, so every flag above keeps working exactly as it did:
    # without a subcommand, nothing below is reached.
    sub = parser.add_subparsers(
        dest="command", metavar="{uninstall,upgrade,agent,hermes,skill}",
        help="an operator command; without one, the gateway starts")
    p_uninstall = sub.add_parser(
        "uninstall", add_help=False,
        help="remove what the mesh installed, by explicit scope (dry run by "
             "default; --help after it shows the uninstall's own flags)")
    p_uninstall.add_argument("--config", default=argparse.SUPPRESS,
                             help="path to the mesh config JSON")
    p_upgrade = sub.add_parser(
        "upgrade", help="upgrade the package; check first with --check-updates")
    p_upgrade.add_argument("--config", default=argparse.SUPPRESS,
                           help="path to the mesh config JSON")
    p_upgrade.add_argument("--to", default=None,
                           help="target version; defaults to latest on PyPI")
    p_agent = sub.add_parser(
        "agent", help="issue and revoke the agent keys the gateway enforces")
    agent_sub = p_agent.add_subparsers(dest="agent_command", required=True)
    p_issue = agent_sub.add_parser(
        "issue", help="issue a key to an agent and print it once")
    p_issue.add_argument("name", help="the agent's id")
    p_issue.add_argument("--scope", action="append", default=[], metavar="SCOPE",
                         help="a scope to grant; repeatable. There is no "
                              "default: a caller asking for nothing gets nothing")
    p_issue.add_argument("--owner", default="", help="the agent's owner")
    p_issue.add_argument("--display-name", default="",
                         help="display name; defaults to the agent id")
    p_issue.add_argument("--model-pref", action="append", default=[],
                         help="a preferred model; repeatable")
    p_revoke = agent_sub.add_parser("revoke", help="revoke an agent's key")
    p_revoke.add_argument("name", help="the agent's id")
    p_models = agent_sub.add_parser("models", help="list curated models for agent configuration")
    p_models.add_argument("--curated", action="store_true", default=True,
                          help="filter to curated chat models (default: True)")
    p_models.add_argument("--target", action="append", default=[],
                          help="filter by target ID; repeatable")
    p_models.add_argument("--include-downloaded", action="store_true",
                          help="include downloaded but unstarted models")
    p_models.add_argument("--gateway-url", default=None,
                          help="gateway root URL (default: http://127.0.0.1:8767)")
    p_models.add_argument("--json", action="store_true", help="output as JSON")

    # Hermes automated provider management
    p_hermes = sub.add_parser(
        "hermes", help="automated Hermes custom provider setup and management")
    hermes_sub = p_hermes.add_subparsers(dest="hermes_command", required=True)

    # hermes setup
    h_setup = hermes_sub.add_parser("setup", help="set up Uncommon Agency in Hermes profiles")
    h_setup.add_argument("--profile", action="append", default=[], help="profile ID to configure; repeatable")
    h_setup.add_argument("--all-profiles", action="store_true", help="configure all local Hermes profiles")
    h_setup.add_argument("--gateway-url", default=None, help="gateway root URL")
    h_setup.add_argument("--hermes-bin", default=None, help="path to hermes binary")
    h_setup.add_argument("--hermes-root", default=None, help="path to hermes home directory")
    h_setup.add_argument("--target", action="append", default=[], help="filter by target ID; repeatable")
    h_setup.add_argument("--model", action="append", default=[], help="explicit mesh_id to include; repeatable")
    h_setup.add_argument("--default-model", default=None, help="default mesh_id to select in Hermes")
    h_setup.add_argument("--include-downloaded", action="store_true", help="include downloaded but unstarted models")
    h_setup.add_argument("--reserve", action="store_true", help="grant reserve scope to profile token")
    h_setup.add_argument("--rotate-token", action="store_true", help="revoke and re-issue token if existing row exists")
    h_setup.add_argument("--allow-untested-hermes", action="store_true", help="proceed with untested Hermes versions")
    h_setup.add_argument("--dry-run", action="store_true", help="print actions without modifying config or issuing keys")
    h_setup.add_argument("--yes", action="store_true", help="skip interactive confirmation")
    h_setup.add_argument("--json", action="store_true", help="output machine-readable JSON")

    # hermes refresh
    h_refresh = hermes_sub.add_parser("refresh", help="refresh models list in Hermes profiles from catalogue")
    h_refresh.add_argument("--profile", action="append", default=[], help="profile ID to refresh; repeatable")
    h_refresh.add_argument("--all-profiles", action="store_true", help="refresh all configured profiles")
    h_refresh.add_argument("--include-downloaded", action="store_true", help="include downloaded models")
    h_refresh.add_argument("--default-model", default=None, help="override default model")
    h_refresh.add_argument("--gateway-url", default=None, help="gateway root URL")
    h_refresh.add_argument("--hermes-bin", default=None, help="path to hermes binary")
    h_refresh.add_argument("--hermes-root", default=None, help="path to hermes home directory")
    h_refresh.add_argument("--dry-run", action="store_true", help="print actions without modifying config")
    h_refresh.add_argument("--yes", action="store_true", help="skip confirmation")
    h_refresh.add_argument("--json", action="store_true", help="output machine-readable JSON")

    # hermes doctor
    h_doc = hermes_sub.add_parser("doctor", help="diagnose Hermes configuration and gateway connectivity")
    h_doc.add_argument("--profile", action="append", default=[], help="profile ID to check; repeatable")
    h_doc.add_argument("--gateway-url", default=None, help="gateway root URL")
    h_doc.add_argument("--hermes-bin", default=None, help="path to hermes binary")
    h_doc.add_argument("--hermes-root", default=None, help="path to hermes home directory")
    h_doc.add_argument("--smoke", action="store_true", help="run a test completion request")
    h_doc.add_argument("--smoke-model", default=None, help="model mesh_id to use for smoke test")
    h_doc.add_argument("--json", action="store_true", help="output machine-readable JSON")

    # hermes remove
    h_rm = hermes_sub.add_parser("remove", help="remove Uncommon Agency provider from Hermes profiles")
    h_rm.add_argument("--profile", action="append", default=[], help="profile ID to remove from; repeatable")
    h_rm.add_argument("--hermes-bin", default=None, help="path to hermes binary")
    h_rm.add_argument("--hermes-root", default=None, help="path to hermes home directory")
    h_rm.add_argument("--revoke-token", action="store_true", help="also revoke the agent key and remove from .env")
    h_rm.add_argument("--dry-run", action="store_true", help="print actions without modifying config")
    h_rm.add_argument("--yes", action="store_true", help="skip confirmation")
    h_rm.add_argument("--json", action="store_true", help="output machine-readable JSON")

    # Skill export (works from both pip/venv and standalone .pyz ZipApp)
    p_skill = sub.add_parser(
        "skill", help="export the shipped generic agent skill and companion guides")
    skill_sub = p_skill.add_subparsers(dest="skill_command", required=True)
    s_export = skill_sub.add_parser(
        "export", help="write uncommon-agency/SKILL.md into a target skills directory")
    s_export.add_argument("dest", help="destination directory where uncommon-agency/ will be written")
    s_export.add_argument("--all", action="store_true",
                          help="also export AGENT-GUIDE.md, ADAPTERS.md, and CONFIGURING-OTHER-AGENTS.md")
    s_export.add_argument("--force", action="store_true",
                          help="overwrite existing files at the destination")
    skill_sub.add_parser(
        "path", help="print the installed skill directory (or export instructions for .pyz)")

    # parse_known_args rather than parse_args, because the uninstall
    # forwards what it does not recognise to its own parser. The strict
    # behaviour is put back for every other path: a stray argument
    # without a subcommand is still an error, exactly as it was.
    args, extra = parser.parse_known_args(argv)

    if args.command == "uninstall":
        return _run_uninstall(args.config, extra)
    if args.command == "upgrade":
        return _run_upgrade(args.config, getattr(args, "to", None))
    if args.command == "agent":
        if extra:
            parser.error("unrecognized arguments: %s" % " ".join(extra))
        return _run_agent(args)
    if args.command == "hermes":
        if extra:
            parser.error("unrecognized arguments: %s" % " ".join(extra))
        return _run_hermes(args)
    if args.command == "skill":
        if extra:
            parser.error("unrecognized arguments: %s" % " ".join(extra))
        return _run_skill(args)
    if extra:
        parser.error("unrecognized arguments: %s" % " ".join(extra))

    if args.fingerprint:
        from . import tls_pinning

        tls_pinning.print_fingerprint(args.fingerprint)
        return 0
    if args.version:
        from .upgrade import current_version
        print(current_version())
        return 0
    if args.check_updates:
        from .upgrade import check_for_updates
        result = check_for_updates()
        print(result["message"])
        if result.get("available"):
            print(f"  current:  {result['current']}")
            print(f"  latest:   {result['latest']}")
            print(f"  upgrade:  {result['message']}")
        return 0
    if args.check:
        return _check(args.config)
    if args.setup:
        return _setup_wizard(args.config)
    if args.mcp:
        # The MCP server talks to the mesh over HTTP, so the mesh has to be
        # running. It is launched here rather than imported so that the
        # server has no dependency the mesh itself does not have.
        if args.config:
            os.environ["TIINY_MESH_CONFIG"] = args.config
        else:
            os.environ.setdefault("TIINY_MESH_CONFIG", str(_config_path()))
        from . import mcp_server

        return mcp_server.main()

    # Start the server. The gateway reads its own port and config from the
    # environment, so set them and hand over.
    os.environ["TIINY_MESH_PORT"] = str(args.port)
    # The bind address is the gateway's decision, not the shell's: it
    # decides whether the gateway is on the network, and everything
    # about LAN auth follows from it.
    if args.host and args.host != "127.0.0.1":
        os.environ["TIINY_MESH_BIND"] = args.host
    if args.config:
        os.environ["TIINY_MESH_CONFIG"] = args.config
    else:
        os.environ.setdefault("TIINY_MESH_CONFIG", str(_config_path()))

    from . import gateway

    gateway.main()
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
