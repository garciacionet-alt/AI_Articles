#!/usr/bin/env python3
"""tiiny_ctl.py — the device controller for the Tiiny model-routing skill.

The routing plugin chooses a model per subtask. This script owns everything
around that choice: the plan, the cross-agent lock, the load, the restore, and
the catalogue refresh.

Why the split
-------------
The delegation plugin has exactly one hook, ``route_task``, and it is called
once per subtask *before* any child runs. There is no "batch finished" hook,
so a plugin cannot know when it is safe to evict a model, and it cannot know
whether a sibling agent is already using the device. Loading therefore has to
live outside the plugin, in a step the manager agent drives explicitly and can
see:

    plan  ->  reserve  ->  load  ->  delegate  ->  release

Between ``plan`` and ``load`` the plan file (``~/.hermes/tiiny-plan.json``) is
what the two halves share: it records which model was assigned to which goal,
so the plugin routes the child to the model this script just loaded.

The lock
--------
Tiiny is one shared box. Two agents delegating at the same time will fight
over the same resident models and the same NPU pool. The lock makes that
visible instead of silent:

  * ``~/.hermes/tiiny-lock.json`` is the mutex. It is taken with
    ``flock`` over a file created with ``O_EXCL`` semantics, so two agents
    cannot both believe they hold it. It expires, so a crashed agent does not
    lock the device forever.
  * The vault's ``hot.md`` carries the announcement — the AMC's own board of
    what is in flight — so agents that are not Hermes profiles can see that
    the device is spoken for.

The sandbox this often runs in cannot unlink or rename files. That is why the
lock is *released by writing a released state into it* rather than by deleting
it, and why the hold file is truncated rather than removed.

Commands
--------
    status                      device, resident set, lock, hold, plan
    plan --goal G [--goal G]    pick models, check the NPU fit, write the plan
    reserve --owner NAME        take the lock and announce it
    load [--model M] [--wave N] load what the batch needs, verify residency
    release [--force]           restore the device, clear the lock and the plan
    catalog [--refresh]         diff the live Model Store against the snapshot
    image "a job description"   pick the right image model for the job

Exit codes: 0 success, 1 the operation failed, 2 the usage was wrong.
"""

from __future__ import annotations

import argparse
import json
import shutil
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# --- paths ------------------------------------------------------------------

HERE = Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
HERMES_HOME = Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser()

try:
    from . import devices as D
except Exception:
    try:
        import importlib.util
        for cand in (HERE / "devices.py", HERMES_HOME / "mesh" / "devices.py"):
            if cand.exists():
                spec = importlib.util.spec_from_file_location("devices", cand)
                if spec and spec.loader:
                    D = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(D)
                    break
        else:
            D = None
    except Exception:
        D = None


def _shared_home() -> Path:
    """The BASE Hermes home, even when HERMES_HOME points at a profile.

    Four files are shared state across every profile: the plan, the
    cross-agent lock, the hold file, and the catalogue snapshot.

    Two readers live in the base home and will not look anywhere else:

    - the delegation plugin reads the plan from ``~/.hermes/tiiny-plan.json``
      on purpose — "every profile's manager agent must see the same plan";
    - every profile writes the hold to ``~/.hermes/tiiny-hold``, so one
      agent's record of what it loaded is visible to the next.

    When HERMES_HOME is a profile directory (``.../hermes/profiles/<name>``)
    a naive ``HERMES_HOME / "tiiny-hold"`` writes the hold somewhere the other
    agents never read, so two agents each believe they hold the device. The
    shared files have to be resolved against the base home, not the profile.
    """
    home = HERMES_HOME
    if home.name != "profiles" and home.parent.name == "profiles":
        return home.parent.parent
    return home


def _dotenv_value(name: str) -> str:
    """Read one value out of the BASE Hermes home's ``.env``.

    The base home, not the profile's. The profile directory is where
    HERMES_HOME points when a profile runs, and a profile's own .env
    does not carry the shared settings - the appliance bearer and the
    vault path live in ``~/.hermes/.env``, where every profile reads
    them from.

    Reading the profile's .env here is why the lock announcement was
    silent: ``TIINY_VAULT`` is set in the base home, so the controller
    never found the vault, never wrote the "device is BUSY" notice into
    hot.md, and every other agent read a board that said the device was
    free while it was held.

    Nothing is printed but the one value asked for, and it is never
    logged.
    """
    try:
        for line in (_shared_home() / ".env").read_text().splitlines():
            line = line.strip()
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip().strip("'\"")
    except Exception:
        pass
    return ""


def _caller_owner() -> str:
    """Who is calling.

    The lock is between AGENTS, not between processes: two Hermes profiles on
    one machine are two agents sharing one appliance. TIINY_OWNER wins;
    otherwise the active profile's name, because that is what identifies the
    agent. Falls back to the OS user.

    An empty string means "unknown", and unknown callers are treated as
    NOT the owner of anything — an unidentified agent must not be able to
    take a device another agent is holding.
    """
    env = os.environ.get("TIINY_OWNER", "").strip()
    if env:
        return env
    home = HERMES_HOME
    if home.name != "profiles" and home.parent.name == "profiles":
        return home.name
    return os.environ.get("USER", "").strip()


def _lock_holder() -> dict | None:
    """The lock payload while it is held by someone, or None.

    "Held" means: state is held AND it has not expired. An expired lock is
    free for the taking — that is how a crashed agent does not hold the
    device forever.
    """
    current = lock_read() or {}
    if current.get("state") != "held":
        return None
    try:
        expires = float(current.get("expires") or 0)
    except (TypeError, ValueError):
        expires = 0
    if expires <= time.time():
        return None
    return current


def _held_by_other(owner: str, holder: dict | None) -> bool:
    """True when the device is held by an agent that is not ``owner``.

    An empty ``owner`` is "unknown caller" and never matches the holder, so
    an agent that cannot identify itself cannot disturb another agent's
    device.
    """
    if not holder:
        return False
    held_by = holder.get("owner") or ""
    return held_by != owner


def _held_by_another(owner: str, force: bool = False) -> tuple[bool, str]:
    """Who holds this device, mesh and local, and whether to refuse.

    The controller must not load onto a device that another agent holds.
    Today it only checks the local lock file. It does not ask the mesh.
    So a hold taken through the mesh — or by another agent on another
    machine, or by an older controller — is invisible to this guard,
    and two agents can end up loading onto the same appliance and
    evicting each other's models.

    This helper checks BOTH the local lock AND the mesh reservation. It
    returns ``(True, human_reason)`` when the work must be refused,
    ``(False, "")`` when it may proceed. ``--force`` always lets it pass.

    A mesh that is unreachable is NOT a reason to refuse work — proceed
    as though the mesh said nothing.
    """
    # --- force is a universal override ---
    if force:
        return False, ""

    # --- 1. Check the local lock first (the existing guard) ---
    holder = _lock_holder()
    if holder and _held_by_other(owner, holder):
        expires = float(holder.get("expires") or 0)
        detail = holder.get("task") or "no task recorded"
        return True, (
            f"refusing to proceed: the device is held by "
            f"{holder.get('owner')} ({detail}) until "
            f"{time.strftime('%H:%M:%S', time.localtime(expires))}. "
            "Use --force if that is wrong."
        )

    # --- 2. Local lock is clear — ask the mesh ---
    avail = _mesh_availability_for_device()
    if avail:
        reserved_by = avail.get("reserved_by")
        if reserved_by and reserved_by != owner:
            # ``reserved_for`` is the mesh's ``expires_in``: how many SECONDS
            # are left, not a clock. Reading it as an epoch renders a date
            # in 1970, which is how a hold looks "expired" to the person
            # reading the refusal. Add it to the current time instead.
            left = avail.get("reserved_for", 0)
            try:
                remaining = max(0, int(float(left)))
                exp_str = time.strftime(
                    "%H:%M:%S", time.localtime(time.time() + remaining)
                )
                left_str = f" ({remaining}s left)"
            except (TypeError, ValueError, OSError):
                exp_str = str(left)
                left_str = ""
            reason = (
                f"refusing to proceed: the mesh says the device is reserved "
                f"by {reserved_by} until {exp_str}{left_str}. "
                "Use --force if that is wrong."
            )
            return True, reason
        # reserved_by == owner: our own reservation, proceed
    # mesh unreachable / no data: proceed as today

    return False, ""


def _mesh_availability_for_device() -> dict | None:
    """What the mesh says about our active device.

    Queries ``GET /mesh/availability``, looks up the row for the active
    device name, and returns it — or ``None`` on any failure, so callers
    can proceed without the mesh.
    """
    dev = active_device()
    if not dev or not dev.name:
        return None
    try:
        status, data = _mesh_request(
            "GET", "/mesh/availability", timeout=5.0
        )
        if status not in (200, 201) or not isinstance(data, dict):
            return None
        targets = data.get("targets")
        if not isinstance(targets, list):
            return None
        for row in targets:
            if isinstance(row, dict) and row.get("device") == dev.name:
                return row
        return None
    except Exception:
        return None


def _find_vault() -> Path | None:
    """Find the vault root — the directory that holds ``hot.md``.

    The controller runs from two places: the vault's skill directory (the
    master copy) and an installed copy under ``~/.hermes/scripts``. In the
    first case the vault is two levels up; in the second it is nowhere near.
    So look for the marker instead of assuming a depth: the vault root is the
    directory that has both ``hot.md`` and ``skills/`` in it.

    Three ways to find it, in order: the ``TIINY_VAULT`` environment
    variable, the same name in ``~/.hermes/.env``, and a walk up from this
    file. The walk is what finds it for the master copy; the other two are
    what an installed copy uses.

    No machine path is hard-coded here. This file is published, and a
    published file must not carry the path of the machine it was written on.
    """
    override = os.environ.get("TIINY_VAULT") or _dotenv_value("TIINY_VAULT")
    if override:
        candidate = Path(override).expanduser()
        return candidate if candidate.exists() else None
    for base in (SKILL_ROOT, HERE):
        for parent in (base, *base.parents):
            try:
                if (parent / "hot.md").exists() and (parent / "skills").exists():
                    return parent
            except OSError:
                continue
    return None


VAULT = _find_vault()

#: Shared state. These live in the BASE Hermes home, not the profile — see
#: `_shared_home` for why, and for the failure that follows if they do not.
# --------------------------------------------------------------------------
# Cross-platform advisory lock
# --------------------------------------------------------------------------
# The lock serialises two agents racing for one device: a load is a SWAP, so
# the loser would evict the model the winner is running on. ``fcntl.flock``
# is the POSIX primitive and is present on macOS and Linux. Windows has no
# ``fcntl``; ``msvcrt.locking`` is its equivalent. The shim exposes the
# same call so the lock body reads the same on every platform.
try:
    import fcntl

    def _lock_exclusive(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _lock_release(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)

except ImportError:  # pragma: no cover - Windows
    import msvcrt

    def _lock_exclusive(fd: int) -> None:
        # msvcrt locks byte ranges, so seek first and lock one byte.
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _lock_release(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


SHARED_HOME = _shared_home()


def _address_from(url: str) -> str:
    """The host part of a base URL as a bare address.

    ``http://192.0.2.51/v1`` -> ``192.0.2.51``. A value with no scheme
    is returned as its first path segment, so ``tiinyhost.local`` survives
    intact.
    """
    text = url.strip()
    if "://" in text:
        text = text.split("://", 1)[1]
    return text.split("/")[0].split(":")[0]


_ACTIVE_DEVICE: Any | None = None


def set_active_device(target: str | None = None) -> Any | None:
    """Set and return the active device from the registry."""
    global _ACTIVE_DEVICE, _SESSION_CHECKED
    _SESSION_CHECKED = None
    if D is None:
        _ACTIVE_DEVICE = None
        return None
    if target:
        dev = D.get_device(target)
        if dev:
            _ACTIVE_DEVICE = dev
            return dev
        reg = D.load_registry()
        for d in reg.values():
            if d.address == target:
                _ACTIVE_DEVICE = d
                return d
    env_target = (
        os.environ.get("TIINY_DEVICE_NAME")
        or os.environ.get("TIINY_DEVICE_ADDRESS")
        or _dotenv_value("TIINY_DEVICE_NAME")
        or _dotenv_value("TIINY_DEVICE_ADDRESS")
    )
    if env_target:
        dev = D.get_device(env_target)
        if dev:
            _ACTIVE_DEVICE = dev
            return dev
    host_env = os.environ.get("TIINY_HOST") or _dotenv_value("TIINY_HOST")
    if host_env:
        host = _address_from(host_env)
        if host and host != "tiinyhost.local":
            dev = D.get_device(host)
            if dev:
                _ACTIVE_DEVICE = dev
                return dev
    reg = D.load_registry()
    if "tiiny-ant" in reg:
        _ACTIVE_DEVICE = reg["tiiny-ant"]
        return _ACTIVE_DEVICE
    elif reg:
        _ACTIVE_DEVICE = next(iter(reg.values()))
        return _ACTIVE_DEVICE
    _ACTIVE_DEVICE = None
    return None


def active_device() -> Any | None:
    global _ACTIVE_DEVICE
    if _ACTIVE_DEVICE is None:
        set_active_device()
    return _ACTIVE_DEVICE


def lock_file() -> Path:
    if os.environ.get("TIINY_LOCK_FILE"):
        return Path(os.environ["TIINY_LOCK_FILE"]).expanduser()
    dev = active_device()
    if dev:
        return SHARED_HOME / f"tiiny-lock-{dev.name}.json"
    return SHARED_HOME / "tiiny-lock.json"


def plan_file() -> Path:
    if os.environ.get("TIINY_PLAN_FILE"):
        return Path(os.environ["TIINY_PLAN_FILE"]).expanduser()
    dev = active_device()
    if dev:
        return SHARED_HOME / f"tiiny-plan-{dev.name}.json"
    return SHARED_HOME / "tiiny-plan.json"


def hold_file() -> Path:
    if os.environ.get("TIINY_HOLD_FILE"):
        return Path(os.environ["TIINY_HOLD_FILE"]).expanduser()
    dev = active_device()
    if dev:
        return SHARED_HOME / f"tiiny-hold-{dev.name}"
    return SHARED_HOME / "tiiny-hold"


LOCK_FILE = Path(os.environ.get("TIINY_LOCK_FILE", str(SHARED_HOME / "tiiny-lock.json")))
PLAN_FILE = Path(os.environ.get("TIINY_PLAN_FILE", str(SHARED_HOME / "tiiny-plan.json")))
HOLD_FILE = Path(os.environ.get("TIINY_HOLD_FILE", str(SHARED_HOME / "tiiny-hold")))
SNAPSHOT_FILE = Path(os.environ.get("TIINY_SNAPSHOT_FILE", str(SHARED_HOME / "tiiny-catalogue.json")))

TIINY_BIN = Path(os.environ.get("TIINY_BIN", "~/.local/tiiny/bin/tiiny")).expanduser()


def inference_base() -> str:
    dev = active_device()
    if dev:
        return dev.base_url()
    return (os.environ.get("TIINY_BASE_URL") or _dotenv_value("TIINY_BASE_URL")
            or "http://openai.api.tiiny/v1").rstrip("/")


def management_base() -> str:
    dev = active_device()
    if dev:
        return dev.admin_url()
    return (os.environ.get("TIINY_HOST") or _dotenv_value("TIINY_HOST")
            or "http://tiinyhost.local").rstrip("/")


INFERENCE_BASE = inference_base()
MANAGEMENT_BASE = management_base()


def _cli_config_device() -> str:
    """The device the control CLI is currently pointed at."""
    try:
        import json
        path = os.path.expanduser("~/.local/tiiny/config.json")
        with open(path) as fh:
            return str(json.load(fh).get("deviceAddress") or "")
    except Exception:
        return ""


def cli_config_path() -> Path | None:
    dev = active_device()
    if dev:
        p = dev.cli_config_path()
        if p.exists():
            return p
    return None


def device_address() -> str:
    """The address every control call has to name."""
    dev = active_device()
    if dev:
        return dev.address
    explicit = os.environ.get("TIINY_DEVICE_ADDRESS") or _dotenv_value("TIINY_DEVICE_ADDRESS")
    if explicit:
        return explicit.strip()
    host = _address_from(management_base())
    if host and host != "tiinyhost.local":
        return host
    addr = _cli_config_device()
    if addr:
        print(f"tiiny_ctl: warning: per-device registry not available, falling back to CLI config device {addr}", file=sys.stderr)
    return addr


#: Probed once per run: (address, is_signed_in).
_SESSION_CHECKED: tuple[str, bool] | None = None


def cli_session_ok() -> bool:
    """True when the control CLI is signed in for the device it must manage."""
    global _SESSION_CHECKED
    addr = device_address()
    cfg_path = cli_config_path()
    if not addr or not TIINY_BIN.exists():
        return True
    cache_key = f"{addr}:{cfg_path}"
    if _SESSION_CHECKED and _SESSION_CHECKED[0] == cache_key:
        return _SESSION_CHECKED[1]
    cmd = [str(TIINY_BIN)]
    if cfg_path:
        cmd += ["--config", str(cfg_path)]
    cmd += ["ls", "-d"]
    if addr and not cfg_path:
        cmd += ["--device-address", addr]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True, text=True, timeout=120,
        )
    except Exception:
        return True
    out = (result.stdout or "") + (result.stderr or "")
    signed_in = "Not logged in" not in out
    _SESSION_CHECKED = (cache_key, signed_in)
    if not signed_in:
        print(f"tiiny_ctl: the control CLI is not signed in for {addr}.", file=sys.stderr)
        if cfg_path:
            print(f"  Using per-device config: {cfg_path}", file=sys.stderr)
        else:
            print("  'tiiny login' is a human step, and the CLI holds ONE session", file=sys.stderr)
            print("  bound to ONE device: signing in here signs the other box out.", file=sys.stderr)
    return signed_in

#: The models `release` restores. There is no watchdog any more — the cron
#: poller was retired on 2026-11-10 and `ensure` replaced it — so this list is
#: now written in exactly ONE place: this file. Every other copy is a symlink
#: into this one, which is what stops the set drifting between scripts.
#:
#: Speech is NOT here. ASR and TTS moved to Off Grid AI Desktop (the local
#: Mac gateway) on 2026-11-10, because the appliance serves one heavy stream
#: at a time — TTS queued behind the appliance's own LLM turn — and because
#: OGAD's speech models cost no NPU on the device at all. Keeping them here
#: meant every release reloaded 12% of a shared pool that nothing used.
REQUIRED_MODELS = (
    "Qwen/Qwen3.6-35B-A3B",
    "openai/gpt-oss-20b",
)

#: The lock's announcement block in hot.md.
LOCK_MARK_START = "<!-- tiiny-device-lock:start -->"
LOCK_MARK_END = "<!-- tiiny-device-lock:end -->"

#: Default lock lifetime, in seconds. Long enough for a long research batch,
#: short enough that a crashed agent does not lock the device overnight.
DEFAULT_TTL = 1800


def _load_tiers():
    """Load the shared tier table by path (see tiers.py for why).

    The table lives next to the plugin in the vault's skill directory, and
    beside the installed plugin under the Hermes tree. Both are searched, so
    the controller works from either copy of itself.

    The published article repository lays the family out differently — the
    plugin sits under ``skill/plugin`` and a copy under ``examples`` — so
    those paths are searched too. Without them a reader who cloned the
    repository and ran the published controller got "could not find the tier
    table" on every command.
    """
    import importlib.util

    candidates = [
        SKILL_ROOT / "plugin" / "tiers.py",
        SKILL_ROOT / "skill" / "plugin" / "tiers.py",
        SKILL_ROOT / "examples" / "tiiny-mesh-router" / "tiers.py",
        HERE / "tiers.py",
        Path(os.path.expanduser(
            "~/.hermes/hermes-agent/plugins/delegation/tiiny-mesh-router/tiers.py")),
    ]
    path = next((c for c in candidates if c.exists()), None)
    if path is None:
        raise SystemExit(
            "could not find the tier table. Looked in: "
            + ", ".join(str(c) for c in candidates)
        )
    spec = importlib.util.spec_from_file_location("tiiny_tiers", path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"could not load the tier table from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tiers = _load_tiers()


# --- device access ----------------------------------------------------------

def device_key() -> str:
    """Return the device bearer, or an empty string.

    Tried in order: explicit environment variable TIINY_API_KEY, the active
    device's configured key_env via the registry, ``~/.hermes/.env`` (where
    Hermes keeps it), and the vault's ``pocketlab/CREDENTIALS.md``.
    The value is never printed.
    """
    value = os.environ.get("TIINY_API_KEY", "").strip()
    if value:
        return value

    dev = active_device()
    if dev:
        k = dev.key(env_file=_shared_home() / ".env")
        if k:
            return k

    dotenv = _shared_home() / ".env"
    try:
        for line in dotenv.read_text().splitlines():
            line = line.strip()
            if line.startswith("TIINY_API_KEY="):
                value = line.split("=", 1)[1].strip().strip("'\"")
                if value:
                    return value
    except Exception:
        pass

    credentials = (VAULT / "pocketlab" / "CREDENTIALS.md") if VAULT else None
    try:
        match = re.search(
            r"TIINY_API_KEY=\s*([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
            credentials.read_text(),
        )
        if match:
            return match.group(1)
    except Exception:
        pass
    return ""


def _mesh_base_url() -> str:
    """The mesh gateway root URL.

    Read ``TIINY_MESH_URL`` from hermes_cli config's
    ``get_env_value_prefer_dotenv`` if that import works, else from
    ``os.environ``, else default to ``http://127.0.0.1:8767``.
    Strip a trailing ``/chat/completions`` and a trailing ``/v1`` (the
    mesh's own routes hang off the root), then strip trailing slashes.

    The dotenv is read first because that is where Hermes keeps it — the
    process environment usually does NOT have it, so reading only
    ``os.environ`` silently falls back to the default host and talks to
    the wrong mesh.
    """
    val = ""
    try:
        from hermes_cli.config import get_env_value_prefer_dotenv
        val = get_env_value_prefer_dotenv("TIINY_MESH_URL") or ""
    except Exception:
        val = ""
    url = (val or os.environ.get("TIINY_MESH_URL") or "http://127.0.0.1:8767").strip()
    url = url.rstrip("/")
    for suffix in ("/chat/completions", "/v1"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
    return url.rstrip("/")


def _mesh_api_key() -> str:
    """The mesh bearer key.

    Read ``TIINY_MESH_KEY`` from the dotenv first, then the process
    environment, then the first line of ``~/.hermes/mesh/gateway_key``.
    Return ``""`` if none of them has one.
    """
    value = ""
    try:
        from hermes_cli.config import get_env_value_prefer_dotenv
        value = get_env_value_prefer_dotenv("TIINY_MESH_KEY") or ""
    except Exception:
        value = ""
    key = (value or os.environ.get("TIINY_MESH_KEY") or "").strip()
    if key:
        return key
    gk = Path(os.path.expanduser("~/.hermes/mesh/gateway_key"))
    try:
        first = gk.read_text().splitlines()[0].strip()
        if first:
            return first
    except Exception:
        pass
    return ""


def _mesh_request(method, path, payload=None, timeout=5.0, agent: str = ""):
    """Send a JSON request to the mesh gateway and return (status, data).

    status is the HTTP status code, or None when the mesh could not be
    reached at all (connection refused, DNS failure, timeout, malformed
    JSON). data is the parsed JSON body or None. THIS FUNCTION MUST NEVER
    RAISE. Catch all errors and return (None, None) or the error's status.

    ``agent`` is the identity the mesh records as the holder. It has to
    be the SAME string the controller used for its own lock, because the
    mesh only lets the holder release its own reservation — an identity
    that differs from the owner is a release that is refused.
    """
    try:
        url = _mesh_base_url() + path
        headers = {"Content-Type": "application/json"}
        key = _mesh_api_key()
        if key:
            headers["Authorization"] = "Bearer " + key
        if agent:
            headers["X-Tiiny-Agent"] = agent
        body = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            data = json.loads(resp.read().decode("utf-8"))
            return status, data
    except urllib.error.HTTPError as exc:
        try:
            status = exc.code
            data = json.loads(exc.read().decode("utf-8"))
            return status, data
        except Exception:
            return exc.code, None
    except urllib.error.URLError:
        return None, None
    except OSError:
        return None, None
    except Exception:
        return None, None


def _request(url: str, key: str, timeout: int = 20) -> dict:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"HTTP {exc.code} from {url}: {exc.read().decode('utf8', 'replace')[:200]}")
    except Exception as exc:
        raise SystemExit(f"could not reach {url}: {exc}")


def resident_ids() -> list[str]:
    """The model ids the inference endpoint can serve right now."""
    key = device_key()
    if not key:
        return []
    payload = _request(inference_base() + "/models", key, timeout=10)
    ids = []
    for entry in payload.get("data") or []:
        value = entry.get("id") if isinstance(entry, dict) else None
        if isinstance(value, str) and "/" in value:
            ids.append(value)
    return sorted(ids)


def catalogue() -> list[dict]:
    """The live Model Store, normalised to the fields the skill cares about."""
    key = device_key()
    if not key:
        raise SystemExit("no device key found (TIINY_API_KEY, ~/.hermes/.env, or the vault)")
    payload = _request(management_base() + "/api/v1/models/online_models", key, timeout=30)
    items = payload["items"] if isinstance(payload, dict) and "items" in payload else payload
    rows = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        rows.append({
            "id": item.get("fullname"),
            "name": item.get("name"),
            "type": item.get("type"),
            "npu": item.get("npu_usage"),
            "context": item.get("context_window"),
            "status": item.get("status"),
            "desc": (item.get("desc") or "").strip(),
        })
    rows.sort(key=lambda r: (str(r.get("type")), -(r.get("npu") or 0), str(r.get("id"))))
    return rows


def catalogue_index() -> dict[str, dict]:
    """The live catalogue keyed by model id."""
    return {row["id"]: row for row in catalogue() if row.get("id")}


def npu_of(model: str, index: dict[str, dict] | None = None) -> int:
    """A model's NPU share, from the device when possible, else the table."""
    if index and model in index and index[model].get("npu") is not None:
        return int(index[model]["npu"])
    value = tiers.model_npu(model)
    return int(value) if value is not None else 0


# --- device state -----------------------------------------------------------

def http_load(model: str) -> bool:
    """Load a model via the device's native HTTP lifecycle API."""
    dev = active_device()
    if not dev:
        return False
    key = dev.key()
    if not key:
        return False
    url = dev.admin_url(f"/api/v1/models/{model}/start")
    req = urllib.request.Request(
        url,
        data=b"{}",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            if resp.status == 200:
                t0 = time.time()
                while time.time() - t0 < 180:
                    status, running = D.probe_running(dev, timeout=5) if D else (0, [])
                    if model in running:
                        return True
                    time.sleep(2)
                return False
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            print(f"tiiny_ctl: HTTP 401 auth_failed for {dev.name} via {dev.key_env}", file=sys.stderr)
            return False
        return False
    except Exception:
        return False
    return False


def http_unload(model: str) -> bool:
    """Unload a model via the device's native HTTP lifecycle API."""
    dev = active_device()
    if not dev:
        return False
    key = dev.key()
    if not key:
        return False
    url = dev.admin_url(f"/api/v1/models/{model}/stop")
    req = urllib.request.Request(
        url,
        data=b"{}",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            if resp.status == 200:
                t0 = time.time()
                while time.time() - t0 < 60:
                    status, running = D.probe_running(dev, timeout=5) if D else (0, [])
                    if model not in running:
                        return True
                    time.sleep(1)
                return True
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            print(f"tiiny_ctl: HTTP 401 auth_failed for {dev.name} via {dev.key_env}", file=sys.stderr)
            return False
        return False
    except Exception:
        return False
    return False


def cli_command(binary: Path, args: list[str]) -> list[str]:
    """Build a command that runs the Tiiny CLI without a TTY.

    The CLI refuses to run when stdout is not a terminal, so it is normally
    wrapped in ``script -q /dev/null <binary>``. That wrapper is a POSIX
    utility: it exists on macOS and on most Linux images, but not on
    Windows and not on a minimal container. When it is absent, run the
    binary directly and let it decide — some builds accept a piped stdout,
    and a direct failure is a clear error rather than a missing-tool one.
    """
    if shutil.which("script"):
        return ["script", "-q", "/dev/null", str(binary)] + args
    return [str(binary)] + args


def cli_load(model: str) -> bool:
    """Load a model onto the device.

    Prefers HTTP lifecycle (/api/v1/models/{model}/start) which is fast,
    needs no pty, and isolates credentials. Falls back to CLI with isolated
    per-device configuration if HTTP lifecycle is unavailable.
    """
    if http_load(model):
        return True

    if not TIINY_BIN.exists():
        print(f"tiiny_ctl: the tiiny CLI is missing at {TIINY_BIN}", file=sys.stderr)
        return False
    addr = device_address()
    cfg_path = cli_config_path()
    if not cli_session_ok():
        return False
    args: list[str] = []
    if cfg_path:
        args += ["--config", str(cfg_path)]
    args += ["load", model, "-y"]
    if addr and not cfg_path:
        args += ["--device-address", addr]
    cmd = cli_command(TIINY_BIN, args)
    try:
        result = subprocess.run(
            cmd,
            capture_output=True, text=True, timeout=900,
        )
    except Exception as exc:
        print(f"tiiny_ctl: load of {model} failed: {exc}", file=sys.stderr)
        return False
    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()[-3:]
        print(f"tiiny_ctl: load of {model} failed: {' '.join(tail)}", file=sys.stderr)
        return False
    return True


def cli_unload(model: str) -> bool:
    """Unload a model from the device, freeing its NPU share.

    Prefers HTTP lifecycle (/api/v1/models/{model}/stop), falls back to CLI.
    """
    if http_unload(model):
        return True

    if not TIINY_BIN.exists():
        print(f"tiiny_ctl: the tiiny CLI is missing at {TIINY_BIN}", file=sys.stderr)
        return False
    addr = device_address()
    cfg_path = cli_config_path()
    args = []
    if cfg_path:
        args += ["--config", str(cfg_path)]
    args += ["unload", model, "-y"]
    if addr and not cfg_path:
        args += ["--device-address", addr]
    cmd = cli_command(TIINY_BIN, args)
    try:
        result = subprocess.run(
            cmd,
            capture_output=True, text=True, timeout=300,
        )
    except Exception as exc:
        print(f"tiiny_ctl: unload of {model} failed: {exc}", file=sys.stderr)
        return False
    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()[-3:]
        print(f"tiiny_ctl: unload of {model} failed: {' '.join(tail)}", file=sys.stderr)
        return False
    return True


def ensure_room(wave: list[str], index: dict[str, dict] | None = None) -> tuple[list[str], list[str]]:
    """Decide what must be evicted so a wave's models can all be resident.

    Returns ``(to evict, kept)``.

    **Why the controller decides this and not the device.** When a load does
    not fit, the device picks what to evict, and it does not know what the
    batch needs. Left to itself it kept the 47% generalist and evicted the
    27% model the wave had just asked for — so the wave's own model was
    missing and its child would have answered ``404 "is not loaded"``.

    So the controller works out what stays before it loads anything: the
    wave's models are sacred, and of everything else the cheapest are kept
    while they fit in what is left. A 5% TTS model is worth keeping; a 47%
    generalist is not, when a wave needs the pool. Everything dropped here
    is restored by ``release``.
    """
    resident = resident_ids()
    wave_set = set(wave)
    wave_share = sum(npu_of(m, index) for m in wave)
    budget = 100 - wave_share

    kept: list[str] = []
    kept_share = 0
    evict: list[str] = []
    others = [m for m in resident if m not in wave_set]
    for model in sorted(others, key=lambda m: npu_of(m, index)):
        share = npu_of(model, index)
        if kept_share + share <= budget:
            kept.append(model)
            kept_share += share
        else:
            evict.append(model)
    return evict, kept


def hold_write(models: list[str]) -> None:
    """Record what this agent deliberately loaded."""
    hf = hold_file()
    hf.parent.mkdir(parents=True, exist_ok=True)
    hf.write_text("".join(f"{m}\n" for m in models))


def hold_clear() -> None:
    """Release the hold."""
    hf = hold_file()
    try:
        hf.write_text("")
    except Exception:
        pass
    try:
        hf.unlink()
    except Exception:
        pass
    try:
        if hf.exists() and hf.stat().st_size > 0:
            raise SystemExit(
                f"tiiny_ctl: could not release the hold at {hf} — "
                "`status` will keep reporting it as held. Truncate it by hand."
            )
    except FileNotFoundError:
        pass


def hold_state() -> list[str]:
    """The models the hold file names."""
    hf = hold_file()
    try:
        return [line.strip() for line in hf.read_text().splitlines() if line.strip()]
    except Exception:
        return []


# --- the lock ---------------------------------------------------------------

def lock_read() -> dict | None:
    """The lock's current contents, or None if there is no lock file."""
    lf = lock_file()
    try:
        return json.loads(lf.read_text())
    except Exception:
        return None


def _lock_fd():
    lf = lock_file()
    lf.parent.mkdir(parents=True, exist_ok=True)
    return os.open(lf, os.O_CREAT | os.O_RDWR, 0o600)


def _lock_write(fd: int, payload: dict) -> None:
    data = json.dumps(payload, indent=1).encode()
    os.ftruncate(fd, 0)
    os.lseek(fd, 0, os.SEEK_SET)
    os.write(fd, data)
    os.fsync(fd)


def lock_acquire(owner: str, task: str, ttl: int, models: list[str] | None = None) -> tuple[dict | None, str]:
    """Take the lock. Returns ``(payload, error)`` — payload is None on failure.

    The critical section is an ``flock`` on the lock file, so two agents
    racing for it are serialised by the kernel rather than by hope. The lock
    itself outlives the process: it is the file's contents, and it expires.

    After writing the local lock, a POST is sent to the mesh gateway so the
    reservation propagates to the shared store.  On a mesh 409 the local
    lock is rolled back.  Mesh failures are non-fatal.
    """
    fd = _lock_fd()
    try:
        try:
            _lock_exclusive(fd)
        except OSError:
            return None, "another process is holding the lock right now"

        now = time.time()
        current = lock_read()
        renewing = False
        payload: dict = {}
        if current and current.get("state") == "held":
            expires = float(current.get("expires") or 0)
            if expires > now:
                if current.get("owner") == owner:
                    # RENEW. The holder extends its own lock. Without this a
                    # long build has to either release the device mid-build
                    # or lose the device to an agent that takes over when the
                    # TTL runs out.
                    renewing = True
                    payload = dict(current)
                    payload["expires"] = now + ttl
                    payload["models"] = models or current.get("models") or []
                    payload["task"] = task or current.get("task", "")
                    payload["pid"] = os.getpid()
                else:
                    return None, (
                        f"the device is held by {current.get('owner')} "
                        f"({current.get('task') or 'no task recorded'}) "
                        f"until {time.strftime('%H:%M:%S', time.localtime(expires))}"
                    )
            else:
                print(
                    f"tiiny_ctl: taking over an expired lock from {current.get('owner')} "
                    f"(expired {time.strftime('%H:%M:%S', time.localtime(expires))})."
                )

        if not renewing:
            payload = {
                "state": "held",
                "owner": owner,
                "task": task,
                "models": models or [],
                "created": now,
                "expires": now + ttl,
                "pid": os.getpid(),
            }

        # -- Ask the mesh BEFORE writing the local lock --------------------
        #
        # The mesh is the shared book. If it says another owner holds this
        # box, the hold is refused and the local lock is never written, so
        # there is no window where the local file claims a hold the mesh
        # has already refused. The mesh's own reserve() extends a
        # reservation the same owner already holds, so the renew path
        # needs no special handling.
        status, data = _try_mesh_reservation(payload)
        # The gateway answers a successful reserve with 201, not 200.
        # Accept any 2xx: what matters is that a reservation came back.
        if (status is not None and 200 <= status < 300
                and data and isinstance(data, dict) and data.get("reservation")):
            rid = (data.get("reservation") or {}).get("id", "")
            if rid:
                payload["mesh_reservation_id"] = rid
        elif status == 409:
            msg = ""
            if isinstance(data, dict):
                msg = str(data.get("message") or data.get("error") or "")
            return None, f"the mesh refused the hold: {msg or 'the device is reserved'}"
        elif status == 400:
            print(
                "tiiny_ctl: the mesh does not know this device as a reservable "
                "Tiiny; the hold is local only.",
                file=sys.stderr,
            )
        elif status is None:
            print(
                "tiiny_ctl: mesh unreachable; this hold is local only.",
                file=sys.stderr,
            )

        _lock_write(fd, payload)
        return payload, ""
    finally:
        try:
            _lock_release(fd)
        finally:
            os.close(fd)


def _try_mesh_reservation(payload: dict) -> tuple[int | None, dict | None]:
    """POST the lock payload to the mesh and return (status, data).

    This is a best-effort call. Any failure (network error, JSON error, etc.)
    returns (None, None) so the caller can fall back to local-only.

    The agent identity travels in BOTH the body and the header, and both
    are the lock's own owner. The body is what the mesh records as the
    holder; the header is what it checks when the reservation is released.
    """
    try:
        dev = active_device()
        if not dev or not dev.name:
            return None, None
        owner = str(payload.get("owner") or "")
        status, data = _mesh_request(
            "POST",
            "/mesh/reservations",
            {
                "devices": [dev.name],
                "agent": owner,
                "ttl": int(payload.get("expires", 0) - payload.get("created", 0)),
                "purpose": payload.get("task", ""),
                "models": list(payload.get("models") or []),
            },
            timeout=5.0,
            agent=owner,
        )
        return status, data
    except Exception:
        return None, None


def lock_release(owner: str, force: bool = False) -> tuple[bool, str]:
    """Release the lock. The file stays; its contents record the release.

    After writing the released state locally, if the old payload carried a
    ``mesh_reservation_id`` a DELETE is sent to the mesh gateway to remove
    the shared reservation.  Best effort — if the mesh is unreachable or
    the delete fails, we ignore it and say so on stderr.
    """
    fd = _lock_fd()
    try:
        try:
            _lock_exclusive(fd)
        except OSError:
            return False, "another process is holding the lock right now"
        current = lock_read() or {}
        if current.get("state") == "held":
            # Strict: the owner must match exactly. An empty owner is not a
            # wildcard — it is "unknown caller", and an unknown caller must
            # not be able to release somebody else's lock.
            if not force and current.get("owner") != owner:
                return False, (
                    f"the lock is held by {current.get('owner')}, not {owner}. "
                    "Use --force if that is wrong."
                )
        _lock_write(fd, {
            "state": "released",
            "owner": current.get("owner", owner),
            "task": current.get("task", ""),
            "released": time.time(),
            "pid": os.getpid(),
        })

        # -- DELETE the mesh reservation (best effort) -----------------------
        if "mesh_reservation_id" in current:
            try:
                _try_mesh_release(
                    str(current["mesh_reservation_id"]),
                    owner=str(current.get("owner") or owner),
                )
            except Exception:
                pass  # best effort — mesh also expires on its own TTL

        return True, ""
    finally:
        try:
            _lock_release(fd)
        finally:
            os.close(fd)


def _try_mesh_release(reservation_id: str, owner: str = "") -> None:
    """DELETE the mesh reservation. Best effort — never raise.

    The identity has to be the reservation's own owner. The mesh only
    lets the holder release its own reservation, so sending a different
    name (or none) earns a refusal and the box stays held until the TTL
    runs out.
    """
    try:
        status, data = _mesh_request(
            "DELETE", f"/mesh/reservations/{reservation_id}", timeout=5.0,
            agent=owner,
        )
        if status not in (200, 404):
            message = ""
            if isinstance(data, dict):
                message = str(data.get("message") or "")
            print(
                f"tiiny_ctl: mesh DELETE {reservation_id} returned {status}"
                + (f" ({message})" if message else ""),
                file=sys.stderr,
            )
    except Exception:
        pass  # mesh also expires on its own TTL


# --- the announcement -------------------------------------------------------

def _hot_md() -> Path | None:
    if VAULT is None:
        return None
    hot = VAULT / "hot.md"
    return hot if hot.exists() else None


def announce_set(text: str) -> bool:
    """Write the announcement block into hot.md. Returns True if it landed."""
    hot = _hot_md()
    if hot is None:
        return False
    body = hot.read_text()
    block = f"{LOCK_MARK_START}\n{text}\n{LOCK_MARK_END}"
    if LOCK_MARK_START in body and LOCK_MARK_END in body:
        head = body[: body.index(LOCK_MARK_START)]
        tail = body[body.index(LOCK_MARK_END) + len(LOCK_MARK_END):]
        updated = head + block + tail
    else:
        updated = body.rstrip() + "\n\n" + block + "\n"
    updated = re.sub(r"(?m)^updated:.*$", f"updated: {time.strftime('%Y-%m-%d')}", updated, count=1)
    hot.write_text(updated)
    return True


def announce_clear() -> bool:
    """Remove the announcement block from hot.md."""
    hot = _hot_md()
    if hot is None:
        return False
    body = hot.read_text()
    if LOCK_MARK_START not in body or LOCK_MARK_END not in body:
        return False
    head = body[: body.index(LOCK_MARK_START)]
    tail = body[body.index(LOCK_MARK_END) + len(LOCK_MARK_END):]
    hot.write_text((head.rstrip() + "\n\n" + tail.lstrip()).rstrip() + "\n")
    return True


# --- the plan ---------------------------------------------------------------

def plan_write(entries: list[dict], waves: list[list[str]], owner: str, task: str) -> dict:
    payload = {
        "batch": time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + f"-{os.getpid():x}",
        "created": time.time(),
        "owner": owner,
        "task": task,
        "entries": entries,
        "waves": waves,
    }
    target_plan = plan_file()
    target_plan.parent.mkdir(parents=True, exist_ok=True)
    target_plan.write_text(json.dumps(payload, indent=1))
    default_plan = SHARED_HOME / "tiiny-plan.json"
    if target_plan != default_plan:
        try:
            default_plan.write_text(json.dumps(payload, indent=1))
        except Exception:
            pass
    return payload


def plan_read() -> dict | None:
    try:
        return json.loads(plan_file().read_text())
    except Exception:
        try:
            return json.loads((SHARED_HOME / "tiiny-plan.json").read_text())
        except Exception:
            return None


def plan_clear() -> None:
    target_plan = plan_file()
    try:
        target_plan.write_text("")
    except Exception:
        pass
    try:
        target_plan.unlink()
    except Exception:
        pass
    default_plan = SHARED_HOME / "tiiny-plan.json"
    if target_plan != default_plan:
        try:
            default_plan.write_text("")
            default_plan.unlink()
        except Exception:
            pass


# --- commands ---------------------------------------------------------------

def cmd_status(args) -> int:
    dev = active_device()
    dev_hdr = f" — {dev.name} ({dev.address})" if dev else ""
    print(f"TIINY DEVICE STATUS{dev_hdr}\n")

    key = device_key()
    key_src = f" ({dev.key_env})" if dev and dev.key_env else ""
    print(f"  key        : {'found' + key_src if key else 'NOT FOUND'}")
    print(f"  inference  : {inference_base()}")
    print(f"  management : {management_base()}")

    try:
        resident = resident_ids()
    except SystemExit as exc:
        print(f"  device     : UNREACHABLE — {exc}")
        resident = []
    else:
        print(f"  device     : reachable")

    index = {}
    try:
        index = catalogue_index()
    except SystemExit:
        pass

    if resident:
        print(f"\n  RESIDENT ({len(resident)} models, "
              f"{sum(npu_of(m, index) for m in resident)}% NPU):")
        for model in resident:
            print(f"    {npu_of(model, index):>3}%  {model}")
    else:
        print("\n  RESIDENT: none known")

    lock = lock_read() or {}
    state = lock.get("state", "none")
    if state == "held":
        expires = float(lock.get("expires") or 0)
        remaining = int(expires - time.time())
        print(f"\n  LOCK: HELD by {lock.get('owner')} — {lock.get('task') or 'no task'} "
              f"({remaining}s left)")
        print(f"        models: {', '.join(lock.get('models') or []) or '(none recorded)'}")
    else:
        print(f"\n  LOCK: {state}")

    held = hold_state()
    print(f"  HOLD: {', '.join(held) if held else '(none)'}")

    plan = plan_read()
    if plan and plan.get("entries"):
        print(f"\n  PLAN {plan.get('batch')}: {len(plan['entries'])} task(s), "
              f"{len(plan.get('waves') or [])} wave(s), owner {plan.get('owner')}")
    else:
        print("\n  PLAN: none")

    return 0


def cmd_plan(args) -> int:
    goals = list(args.goal or [])
    if not goals:
        print("tiiny_ctl: plan needs at least one --goal", file=sys.stderr)
        return 2

    index = catalogue_index()
    resident = set(resident_ids())

    # Which candidate can this device actually run? A model that is not
    # downloaded cannot be loaded, so choosing it would produce a plan that
    # fails at the load step.
    def candidates(tier: str) -> list[str]:
        return [name for name, _npu, _ctx in tiers.TIER_CHOICES[tier]]

    entries = []
    for goal in goals:
        tier = args.tier or tiers.detect_tier(goal)
        if tier not in tiers.TIER_MODEL:
            print(f"tiiny_ctl: unknown tier {tier!r}. Valid: {', '.join(tiers.VALID_TIERS)}",
                  file=sys.stderr)
            return 2
        forced_model = None
        if args.model:
            forced_model = args.model
        chosen = None
        reason = ""
        for name in candidates(tier):
            if forced_model and name != forced_model:
                continue
            status = (index.get(name) or {}).get("status")
            if name in resident:
                chosen, reason = name, "resident"
                break
            if status in ("downloaded", "running"):
                chosen, reason = name, "downloaded"
                break
        if chosen is None:
            chosen = tiers.GENERALIST
            reason = "no downloadable candidate — the generalist"
        entries.append({
            "goal": goal,
            "tier": tier,
            "model": chosen,
            "npu": npu_of(chosen, index),
            "reason": reason,
        })

    # Waves: the device serves one generation-heavy stream at a time, and the
    # models of a wave must fit inside one shared NPU pool. A batch whose
    # models do not fit is split into waves, and each wave is a separate
    # delegation call.
    distinct: list[str] = []
    for entry in entries:
        if entry["model"] not in distinct:
            distinct.append(entry["model"])

    # First-fit decreasing, with the models that are already resident placed
    # first. Resident-first matters: a wave that loads a new specialist
    # evicts whatever does not fit, so keeping the already-loaded model in
    # the first wave saves a load and a reload. Ties break on the larger
    # model, because a large model is the one that constrains the packing.
    ordered = sorted(distinct, key=lambda m: (0 if m in resident else 1, -npu_of(m, index)))
    waves: list[list[str]] = []
    for model in ordered:
        share = npu_of(model, index)
        placed = False
        for wave in waves:
            if sum(npu_of(m, index) for m in wave) + share <= 100:
                wave.append(model)
                placed = True
                break
        if not placed:
            waves.append([model])

    for entry in entries:
        for number, wave in enumerate(waves, start=1):
            if entry["model"] in wave:
                entry["wave"] = number
                break

    payload = plan_write(entries, waves, args.owner or "unassigned", args.task or "")

    print(f"BATCH PLAN  {payload['batch']}")
    print(f"  owner: {payload['owner']}    task: {payload['task'] or '(none recorded)'}\n")
    print(f"  {'#':<3}{'tier':<10}{'model':<42}{'NPU':>5}  {'wave':<5}{'state'}")
    print(f"  {'-'*78}")
    for number, entry in enumerate(entries, start=1):
        print(f"  {number:<3}{entry['tier']:<10}{entry['model']:<42}"
              f"{entry['npu']:>4}%  {entry.get('wave', 1):<5}{entry['reason']}")

    print()
    for number, wave in enumerate(waves, start=1):
        share = sum(npu_of(m, index) for m in wave)
        fits = "fits" if share <= 100 else "DOES NOT FIT"
        evict, kept = ensure_room(wave, index)
        print(f"  WAVE {number}: {share}% NPU — {fits}")
        for model in wave:
            print(f"      {model}")
        if evict:
            print(f"      evicts to make room: {', '.join(evict)}")
        if kept:
            print(f"      stays alongside: {', '.join(kept)}")
        print("      (displacement is computed from the residency now; the")
        print("       controller re-decides it when it actually loads)")

    resident_share = sum(npu_of(m, index) for m in resident)
    batch_share = sum(npu_of(m, index) for m in distinct)
    displaced = [m for m in resident if m not in distinct]
    print(f"\n  batch models total : {batch_share}% NPU")
    print(f"  resident now       : {resident_share}% NPU across {len(resident)} models")
    if displaced:
        print(f"  may be displaced   : {', '.join(displaced)}")
        print("      (release restores the required set when the batch is done)")
    print("\n  The device serves one generation-heavy stream at a time: run one")
    print("  heavy child per wave, not every wave's children at once.")
    return 0


def cmd_reserve(args) -> int:
    payload, error = lock_acquire(args.owner, args.task or "", args.ttl, args.model or [])
    if payload is None:
        print(f"tiiny_ctl: cannot take the lock — {error}", file=sys.stderr)
        return 1

    held = ", ".join(args.model or []) or "(not decided yet)"
    text = (
        "**Tiiny is BUSY — do not schedule device work.**\n"
        f"Held by `{payload['owner']}` for {payload['task'] or 'an unnamed task'} "
        f"since {time.strftime('%H:%M:%S')}. Models: {held}. "
        f"Lock expires {time.strftime('%H:%M:%S', time.localtime(payload['expires']))}. "
        "This notice disappears when the device is released."
    )
    announced = announce_set(text)

    print(f"lock held by {payload['owner']} until "
          f"{time.strftime('%H:%M:%S', time.localtime(payload['expires']))}")
    print(f"  announcement: {'hot.md updated' if announced else 'hot.md not reachable — skipped'}")
    return 0


def cmd_load(args) -> int:
    # GUARD FIRST. A load is a swap on a device with one shared NPU pool, so
    # loading while another agent holds the device silently evicts whatever
    # that agent deliberately loaded. Check before touching anything.
    owner = args.owner or _caller_owner()
    locked, reason = _held_by_another(owner, force=args.force)
    if locked:
        print(f"tiiny_ctl: {reason}", file=sys.stderr)
        return 1

    models = list(args.model or [])
    if not models:
        plan = plan_read()
        if not plan:
            print("tiiny_ctl: no --model and no plan. Run 'plan' first.", file=sys.stderr)
            return 2
        waves = plan.get("waves") or []
        if args.wave:
            if args.wave < 1 or args.wave > len(waves):
                print(f"tiiny_ctl: wave {args.wave} is outside this plan "
                      f"(1..{len(waves)})", file=sys.stderr)
                return 2
            models = list(waves[args.wave - 1])
        else:
            models = [model for wave in waves for model in wave]

    if not models:
        print("tiiny_ctl: nothing to load", file=sys.stderr)
        return 2

    before = set(resident_ids())

    # Record the batch before loading, so `status` shows what is resident
    # because of this run rather than as a leftover from an earlier one.
    hold_write(models)

    # Make room explicitly. When a load does not fit, the device picks what to
    # evict and it does not know what the batch needs — left to itself it
    # kept the 47% generalist and evicted the 27% model the wave had just
    # asked for. The controller decides what stays.
    index = {}
    try:
        index = catalogue_index()
    except SystemExit:
        pass
    evict, kept = ensure_room(models, index)
    for model in evict:
        print(f"  evicting {model} to make room for the wave", flush=True)
        cli_unload(model)
    if evict or kept:
        print(f"  staying alongside: {', '.join(kept) if kept else '(nothing)'}")

    for model in models:
        if model in resident_ids():
            print(f"  already resident: {model}")
            continue
        print(f"  loading {model} ...", flush=True)
        cli_load(model)

    after = set(resident_ids())
    missing = [m for m in models if m not in after]
    evicted = sorted(before - after)

    landed = [m for m in models if m not in missing]
    if landed:
        print(f"\n  loaded      : {', '.join(landed)}")
    if missing:
        # Never print "loaded: X" next to "NOT RESIDENT: X". The old wording
        # claimed the load and then denied it in the same breath, which is
        # exactly the ambiguity that lets a batch fall back to the paid
        # provider without anybody noticing.
        print(f"\n  NOT RESIDENT: {', '.join(missing)}")
    if evicted:
        print(f"  displaced   : {', '.join(evicted)}")
    print(f"  hold        : {', '.join(hold_state())}")

    if missing:
        print("\n  A model that did not land cannot answer: the device will return")
        print("  404 \"is not loaded\" and the child will fall back to the paid")
        print("  provider. If the CLI says 'Not logged in', the device session is")
        print("  logged out and 'tiiny login' is a human step. Check that the")
        print("  model is downloaded, and that its NPU share leaves room for what")
        print("  else the wave needs.", file=sys.stderr)
        return 1
    return 0


def ensure_model(model: str, owner: str | None = None,
                 force: bool = False, quiet: bool = False) -> tuple[bool, str]:
    """Make a model resident on demand and return (success, detail).

    This is the machine-readable interface used by the delegation router.
    Calls ``cmd_ensure``'s logic directly (no subprocess, no CLI) so the
    router can call it inside ``route_task``.

    * **Idempotent.** A model already resident returns ``(True, "resident")``.
    * **Guard-aware.** Refuses while another agent holds the lock.
    * **Evicts only what this caller may evict.** Explicit eviction, not
      device-guessed.
    * **Verifies.** Returns ``(False, "NOT RESIDENT: <model>")`` when the
      device answers 404.

    Returns ``(True, "resident")`` when the model is already running,
    ``(True, "loaded")`` when a load was needed and succeeded,
    ``(False, "locked: ...")`` when the device is held by another agent,
    ``(False, "NOT RESIDENT: <model>")`` when the model failed to load.
    """
    owner = owner or _caller_owner()
    locked, reason = _held_by_another(owner, force=force)
    if locked:
        detail = f"locked: {reason}"
        return False, detail

    resident = set(resident_ids())
    if model in resident:
        return True, "resident"

    # Record what this call loaded.
    hold_write([model])

    index = {}
    try:
        index = catalogue_index()
    except SystemExit:
        pass

    evict, kept = ensure_room([model], index)
    for m in evict:
        if not quiet:
            print(f"  evicting {m} to make room", flush=True)
        cli_unload(m)
    if kept and not quiet:
        print(f"  staying alongside: {', '.join(kept)}")

    if not quiet:
        print(f"  loading {model} ...", flush=True)
    cli_load(model)

    after = set(resident_ids())
    if model in after:
        return True, "loaded"

    return False, f"NOT RESIDENT: {model}"


def cmd_ensure(args) -> int:
    """Make models resident on demand — the replacement for the watchdog.

    The appliance unloads its models on reboot, and nothing else puts them
    back. A five-minute cron poll used to do it by restoring a fixed set,
    which is what made that set the single most-drifted thing in the skill:
    three scripts each carried a copy and each could re-assert an old one.

    This is the demand-driven version. An agent that is about to delegate
    calls `ensure <model>` and gets the model it actually needs, instead of
    waiting for a poll to restore a set it may not want.

    The contract:

    * **Idempotent.** A model already resident is reported and not reloaded,
      so calling it before every batch costs one HTTP round trip.
    * **Guard-aware.** Refuses while another agent holds the lock, for the
      same reason `load` does: a load is a swap, and swapping under another
      agent's feet evicts the model its child is running on.
    * **Evicts only what this caller may evict.** If the model does not fit,
      the controller names what it will displace and unloads it explicitly.
      It never leaves the choice to the device, which has no idea what the
      next child needs.
    * **Verifies.** A model that did not land is reported as a failure, not a
      success, because the device answers `404 "is not loaded"` and Hermes
      then falls back to the paid provider — silently.
    """
    owner = args.owner or _caller_owner()
    locked, reason = _held_by_another(owner, force=args.force)
    if locked:
        print(f"tiiny_ctl: {reason}", file=sys.stderr)
        return 1

    wanted = [m for m in (args.model or []) if m]
    if not wanted:
        print("tiiny_ctl: ensure needs at least one --model", file=sys.stderr)
        return 2

    resident = set(resident_ids())
    missing = [m for m in wanted if m not in resident]
    if not missing:
        print(f"  already resident: {', '.join(wanted)}")
        return 0

    before = set(resident)

    # Record what this call loaded. There is no watchdog to fight any more,
    # so this is bookkeeping rather than an interlock.
    hold_write(missing)

    index = {}
    try:
        index = catalogue_index()
    except SystemExit:
        pass

    evict, kept = ensure_room(missing, index)
    for model in evict:
        print(f"  evicting {model} to make room", flush=True)
        cli_unload(model)
    if kept:
        print(f"  staying alongside: {', '.join(kept)}")

    for model in missing:
        print(f"  loading {model} ...", flush=True)
        cli_load(model)

    after = set(resident_ids())
    still_missing = [m for m in wanted if m not in after]
    displaced = sorted(before - after)

    print(f"\n  ensured     : {', '.join(wanted)}")
    if displaced:
        print(f"  displaced   : {', '.join(displaced)}")
    if still_missing:
        print(f"  NOT RESIDENT: {', '.join(still_missing)}")
        print("\n  A model that did not land cannot answer: the device returns"
              "\n  404 \"is not loaded\" and the child falls back to the paid"
              "\n  provider. Check that it is downloaded, and that its NPU share"
              "\n  leaves room for what else must stay.", file=sys.stderr)
        return 1
    return 0


def cmd_release(args) -> int:
    # GUARD FIRST, and this used to be the whole bug.
    #
    # The old order was: clear the hold, restore the required set, THEN
    # check the lock. So another agent running `release` cleared the hold and
    # evicted the held model before it discovered the lock was not its own.
    # Worse, the old code defaulted the owner to the lock's current owner, so
    # a bare `release` adopted somebody else's lock and released it happily.
    #
    # Ownership is now checked before ANY mutation, and the owner is never
    # inherited from the lock.
    owner = args.owner or _caller_owner()
    locked, reason = _held_by_another(owner, force=args.force)
    if locked:
        print(f"tiiny_ctl: {reason}", file=sys.stderr)
        return 1

    # Clear the hold before restoring, so `status` reports the restore's own
    # result rather than the batch's record of what it had loaded.
    hold_clear()
    print("hold cleared")

    resident = set(resident_ids())
    missing = [m for m in REQUIRED_MODELS if m not in resident]
    for model in missing:
        print(f"  restoring {model} ...", flush=True)
        cli_load(model)

    restored = set(resident_ids())
    still_missing = [m for m in REQUIRED_MODELS if m not in restored]
    if still_missing:
        print(f"  WARNING: still missing {', '.join(still_missing)}", file=sys.stderr)

    plan_clear()
    print("plan cleared")

    ok, error = lock_release(owner, force=args.force)
    print(f"lock released" if ok else f"lock NOT released — {error}")

    cleared = announce_clear()
    print(f"announcement: {'removed from hot.md' if cleared else 'nothing to remove'}")

    print(f"\nresident now: {', '.join(sorted(restored)) or '(none)'}")
    return 0 if ok and not still_missing else 1


def cmd_catalog(args) -> int:
    rows = catalogue()
    index = {row["id"]: row for row in rows if row.get("id")}
    current = {rid: row for rid, row in index.items()}

    previous = {}
    try:
        previous = json.loads(SNAPSHOT_FILE.read_text()).get("models", {})
    except Exception:
        previous = {}

    print(f"MODEL STORE: {len(current)} models\n")

    if not previous:
        print("  No snapshot to compare against. Run with --update to record one.")
        for row in rows:
            print(f"    {str(row.get('npu')):>4}%  {row.get('status'):<16} {row['id']}")
        return 0

    new = sorted(set(current) - set(previous))
    gone = sorted(set(previous) - set(current))
    changed = []
    for rid in sorted(set(current) & set(previous)):
        before, after = previous[rid], current[rid]
        for field in ("npu", "context", "status"):
            if before.get(field) != after.get(field):
                changed.append((rid, field, before.get(field), after.get(field)))
                break

    print(f"  snapshot had {len(previous)} models; the store has {len(current)}")
    if new:
        print(f"\n  NEW ({len(new)}):")
        for rid in new:
            row = current[rid]
            print(f"    + {rid}  [{row.get('type')}] {row.get('npu')}% NPU, "
                  f"status {row.get('status')}")
    if gone:
        print(f"\n  GONE ({len(gone)}):")
        for rid in gone:
            print(f"    - {rid}")
    if changed:
        print(f"\n  CHANGED ({len(changed)}):")
        for rid, field, before, after in changed:
            print(f"    ~ {rid}: {field} {before} -> {after}")
    if not (new or gone or changed):
        print("\n  Nothing changed.")

    tier_models = {name for choices in tiers.TIER_CHOICES.values() for name, _n, _c in choices}
    tier_drift = [rid for rid, *_ in changed if rid in tier_models]
    if tier_drift:
        print(f"\n  The tier table quotes figures for these models, which just changed:")
        for rid in tier_drift:
            print(f"    - {rid}")

    if args.update:
        SNAPSHOT_FILE.write_text(json.dumps({
            "source": management_base() + "/api/v1/models/online_models",
            "read": time.strftime("%Y-%m-%d %H:%M:%S"),
            "model_count": len(current),
            "models": current,
        }, indent=1))
        print(f"\n  snapshot written to {SNAPSHOT_FILE}")

    return 0


def cmd_image(args) -> int:
    kind = args.kind
    model, reason = tiers.pick_special_model(args.description, kind)
    index = catalogue_index()
    row = index.get(model) or {}

    print(f"IMAGE MODEL for: {args.description}\n")
    print(f"  pick    : {model}")
    print(f"  reason  : {reason}")
    print(f"  role    : {tiers.SPECIAL_MODELS.get(model, (0, '', 'n/a', ''))[2]}")
    print(f"  NPU     : {row.get('npu', tiers.model_npu(model))}%")
    print(f"  state   : {row.get('status', 'unknown')}"
          f"{' — RESIDENT' if model in resident_ids() else ''}")
    if model in tiers.KNOWN_GOOD_SIZES:
        print(f"  sizes   : {', '.join(tiers.KNOWN_GOOD_SIZES[model])}")

    alternatives = [
        rid for rid, entry in tiers.SPECIAL_MODELS.items()
        if entry[1] == kind and rid != model
    ]
    if alternatives:
        print("\n  other candidates for this kind:")
        for rid in alternatives:
            status = (index.get(rid) or {}).get("status", "?")
            npu = (index.get(rid) or {}).get("npu", tiers.model_npu(rid))
            note = "" if status in ("downloaded", "running") else "  (not downloaded — download it first)"
            print(f"    {rid}  {npu}% NPU, {status}{note}")

    if args.load:
        print()
        hold_write([model])
        if model not in resident_ids():
            print(f"  loading {model} ...", flush=True)
            cli_load(model)
        if model in resident_ids():
            print(f"  loaded and resident. Release with 'tiiny_ctl.py release'.")
            return 0
        print("  the model did not land", file=sys.stderr)
        return 1
    return 0


# --- entry point ------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(
        description="Control the Tiiny device: plan, lock, load, release, refresh.",
    )
    parser.add_argument("--device", help="target device name (e.g. tiiny-ant, tiiny-octo) or IP address")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("status", help="device, resident set, lock, hold, plan")

    plan = sub.add_parser("plan", help="pick models, check the NPU fit, write the plan")
    plan.add_argument("--goal", action="append", help="a task goal; repeat for a batch")
    plan.add_argument("--tier", choices=tiers.VALID_TIERS, help="force one tier for every goal")
    plan.add_argument("--model", help="force one model for every goal")
    plan.add_argument("--owner", default=os.environ.get("TIINY_OWNER", ""), help="who is planning")
    plan.add_argument("--task", default="", help="what the batch is for")

    reserve = sub.add_parser("reserve", help="take the cross-agent lock")
    reserve.add_argument("--owner", required=True, help="who is taking the device")
    reserve.add_argument("--task", default="", help="what it is for")
    reserve.add_argument("--model", action="append", help="a model the batch needs")
    reserve.add_argument("--ttl", type=int, default=DEFAULT_TTL, help="lock lifetime in seconds")

    load = sub.add_parser("load", help="load what the batch needs")
    load.add_argument("--model", action="append", help="a model to load")
    load.add_argument("--wave", type=int, help="load only this wave of the plan")
    load.add_argument("--owner", default=os.environ.get("TIINY_OWNER", ""),
                      help="who is loading; defaults to the active profile")
    load.add_argument("--force", action="store_true",
                      help="load even if another agent holds the device")

    ensure = sub.add_parser(
        "ensure", help="make models resident on demand (replaces the watchdog)")
    ensure.add_argument("--model", action="append", required=True,
                        help="a model that must be resident; repeat for several")
    ensure.add_argument("--owner", default=os.environ.get("TIINY_OWNER", ""),
                        help="who is asking; defaults to the active profile")
    ensure.add_argument("--force", action="store_true",
                        help="load even if another agent holds the device")

    release = sub.add_parser("release", help="restore the device and clear the lock")
    release.add_argument("--owner", default=os.environ.get("TIINY_OWNER", ""),
                         help="who is releasing; defaults to the active profile")
    release.add_argument("--force", action="store_true", help="release a lock held by someone else")

    catalog = sub.add_parser("catalog", help="diff the live Model Store against the snapshot")
    catalog.add_argument("--update", action="store_true", help="record the snapshot")
    catalog.add_argument("--refresh", action="store_true", help="refresh and record in one step")

    image = sub.add_parser("image", help="pick the right image model for a job")
    image.add_argument("description", help="what the image is for")
    image.add_argument("--kind", default="image", choices=sorted(tiers.SPECIAL_DEFAULTS))
    image.add_argument("--load", action="store_true", help="load the chosen model")

    args = parser.parse_args()
    if getattr(args, "device", None):
        set_active_device(args.device)

    if not args.command:
        parser.print_help()
        return 2

    if args.command == "status":
        return cmd_status(args)
    if args.command == "plan":
        return cmd_plan(args)
    if args.command == "reserve":
        return cmd_reserve(args)
    if args.command == "load":
        return cmd_load(args)
    if args.command == "ensure":
        return cmd_ensure(args)
    if args.command == "release":
        return cmd_release(args)
    if args.command == "catalog":
        if args.refresh:
            args.update = True
        return cmd_catalog(args)
    if args.command == "image":
        return cmd_image(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())
