"""In-app upgrade mechanism for the Uncommon Agency package.

User-initiated only. No auto-update, no telemetry beyond a PyPI check.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:  # the installed package: this module sits inside uncommon_agency
    from . import config_paths
except ImportError:  # the flat tree: this file sits beside the other modules
    import config_paths

# ----------------------------------------------------------------------- version


def current_version() -> str:
    """Return the installed version string, e.g. '0.10.6'.

    This module lives in TWO layouts and has to answer in both:

      * the flat tree, where this file sits beside the other modules and
        is imported as a top-level module - there is no package around
        it, so a relative import raises ImportError;
      * the installed package, where this file is inside the package and
        ``from . import __version__`` is the correct way to ask.

    So try the package way first and fall back to reading the same
    declaration out of the package's ``__init__.py``, which is where the
    number is written in the first place. The alternative - writing the
    version in two places - is how the package and the distribution
    drifted apart once already.
    """
    try:
        from . import __version__
        return __version__
    except ImportError:
        pass

    import re
    here = Path(__file__).resolve().parent
    for candidate in (here / "__init__.py",
                      here / "uncommon_agency" / "__init__.py"):
        try:
            text = candidate.read_text(encoding="utf-8")
        except OSError:
            continue
        found = re.search(r'^__version__\s*=\s*"([^"]+)"', text, re.M)
        if found:
            return found.group(1)

    # The distribution's own metadata is the last word: it is what the
    # reader's installer actually recorded.
    try:
        from importlib.metadata import version
        return version("uncommon-agency")
    except Exception:
        return "unknown"


def _read_pypi(version: str | None = None) -> dict | None:
    """Query PyPI for the JSON info about this package.

    Uses urllib with a workaround for macOS Python SSL cert issues,
    falling back to curl. Returns the parsed JSON or None on failure.
    """
    url = "https://pypi.org/pypi/uncommon-agency/json"
    if version:
        url += f"/{version}"
    # Try urllib first (fastest path)
    try:
        import urllib.request
        with urllib.request.urlopen(url, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        pass
    # Fallback: use curl (handles system CA certs on macOS)
    try:
        import subprocess
        result = subprocess.run(
            ["curl", "-s", "--fail", "--max-time", "8", url],
            capture_output=True, text=True, timeout=12)
        if result.returncode == 0:
            return json.loads(result.stdout)
    except Exception:
        pass
    return None


def check_for_updates(current: str | None = None) -> dict:
    """Check PyPI for a newer version.

    Returns a dict with keys: current, latest, available, message.
    No telemetry beyond the PyPI HTTP request itself.
    """
    if current is None:
        current = current_version()
    payload = _read_pypi()
    if payload is None:
        return {"current": current, "latest": None, "available": False,
                "message": "Could not reach PyPI to check for updates."}
    info = payload.get("info", {})
    latest = info.get("version", "")
    available = _version_gt(latest, current)
    if not available:
        return {"current": current, "latest": latest, "available": False,
                "message": f"Up to date — running {current} (latest {latest})."}
    return {"current": current, "latest": latest, "available": True,
            "message": f"Upgrade available: {current} → {latest}"}


def _version_gt(latest: str, current: str) -> bool:
    """True when *latest* is strictly greater than *current*.

    Uses simple numeric tuple comparison on split dot-parts.
    """
    def _parts(v):
        return tuple(int(p) if p.isdigit() else 0
                     for p in str(v).split(".") if p)
    return _parts(latest) > _parts(current)


def _detect_venv() -> str | None:
    """Detect the venv path if running inside one, else None."""
    base = getattr(sys, "base_prefix", None)
    if base and base != sys.prefix:
        return sys.prefix
    return None


def _is_pipx() -> bool:
    """True when the running executable is under a pipx tree."""
    exe = str(Path(sys.executable).resolve())
    return ("pipx" in exe or
            ".local/bin" in exe or
            "AppData" in exe)


def detect_install_method() -> dict:
    """Detect how uncommon-agency was installed.

    Returns {'method': 'pipx'|'venv'|'unknown',
            'pipx_path': str|None, 'venv_path': str|None}.
    """
    pipx_path = None
    venv_path = _detect_venv()
    is_pipx = _is_pipx()
    method = "unknown"
    if is_pipx:
        method = "pipx"
        pipx_path = str(Path(sys.executable).resolve())
    elif venv_path:
        method = "venv"
    return {"method": method, "pipx_path": pipx_path,
            "venv_path": venv_path}


def exact_upgrade_command(target: str, method_info: dict) -> str:
    """Return the exact shell command to upgrade to *target* version.

    Uses the detected install method to produce a pinned command.
    If method is unknown, returns a best-effort pip command.
    """
    if method_info["method"] == "pipx":
        return f"pipx upgrade uncommon-agency=={target}"
    if method_info["method"] == "venv":
        return f"{sys.executable} -m pip install --upgrade 'uncommon-agency=={target}'"
    return f"pip install 'uncommon-agency=={target}'"


def backup_metadata(backup_dir: Path | None = None) -> dict:
    """Back up the app's metadata. Returns path and files included.

    If backup_dir is None, creates a dated directory in /tmp.
    Backs up the config directory contents, reservations, and ledger.
    Never prints key material.
    """
    config_home = config_paths.config_home()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    if backup_dir is None:
        backup_dir = Path(f"/tmp/uncommon-agency-backup-{stamp}")
    backup_dir.mkdir(parents=True, exist_ok=True)
    files = []
    # Copy everything from config_home into the backup dir
    if config_home.exists():
        for item in config_home.iterdir():
            dest = backup_dir / item.name
            if item.is_dir():
                shutil.copytree(item, dest, dirs_exist_ok=True)
            else:
                shutil.copy2(item, dest)
            files.append(item.name)
    return {"backup_path": str(backup_dir), "files": files,
            "config_home": str(config_home),
            "files_count": len(files)}


def refuse_if_busy(reservations_fn=None, locks_fn=None) -> dict:
    """Check if an upgrade can proceed. Refuses when busy.

    *reservations_fn* and *locks_fn* are injected for testing.
    """
    active = []
    _reservations_fn = reservations_fn or _get_active
    _locks_fn = locks_fn or _get_controller_locks
    for entry in _reservations_fn():
        for dev in entry.get("devices", [entry.get("device", "?")]):
            expires = float(entry.get("expires", 0))
            when = datetime.fromtimestamp(expires, tz=timezone.utc).isoformat()
            owner = entry.get("owner", "?")
            active.append(f"reservation: {owner} on {dev} (until {when})")
    for lock in _locks_fn():
        dev = lock.get("device", "unknown")
        active.append(f"controller lock: {lock.get('identity','?')} on {dev}")
    if active:
        return {"allowed": False, "active": active,
                "refuse_msg": (f"Upgrade refused: {len(active)} item(s) active. "
                               "Retry when these clear. Do not cancel another agent's work.")}
    return {"allowed": True, "active": [], "refuse_msg": None}


def _get_active():
    """Current active reservations."""
    try:  # the installed package
        from . import reservations as res
    except ImportError:  # the flat tree
        import reservations as res
    return res.active()


def _get_controller_locks():
    """Current controller lock files."""
    try:  # the installed package
        from . import reservations as res
    except ImportError:  # the flat tree
        import reservations as res
    return res.controller_locks()


def rollback_instruction(old_version: str, backup_path: str) -> str:
    """Return a string with the exact steps to roll back to *old_version*.

    Names the previous version, the backup location, and the command to
    reinstall the old version.
    """
    return (f"Rollback to {old_version}:\n"
            f"  1. Backup is at: {backup_path}\n"
            f"  2. Reinstall old version:\n"
            f"     pip install 'uncommon-agency=={old_version}'\n"
            f"  3. If metadata changed shape, restore the backup:\n"
            f"     cp -r {backup_path}/* {config_paths.config_home()}\n"
            f"  4. Restart the gateway.")


# --------------------------------------------------------------- the gateway
#
# "The upgrade finished" is not the same claim as "the new code is
# serving". Those are different questions, and on a machine where the
# gateway is a separately DEPLOYED copy rather than the installed
# package, the answer to the second question is NO - pip replaced the
# package, and the process that answers on 8767 is still running the
# old file. An upgrade that reported success there would be lying, and
# "an upgraded package with the old process still serving is not an
# upgrade" is the rule this exists to enforce.
#
# So: find out how the gateway is actually running, restart it if it
# belongs to the package, and if it does not, say plainly that the
# serving code was not changed and give the exact step that changes it.

#: The launchd labels a Uncommon Agency gateway may be registered under.
GATEWAY_LABELS = ("ai.tiiny.mesh.gateway", "ai.uncommon-agency.lan-gateway")


def gateway_url() -> str:
    """Where the local gateway answers. Loopback by default."""
    url = (os.environ.get("TIINY_MESH_URL") or "").strip()
    if url:
        return url.rstrip("/")
    return "http://127.0.0.1:8767"


def installed_package_dir() -> str:
    """The directory the installed package lives in, or "" if unknown."""
    try:
        from importlib.metadata import distribution
        return str(Path(distribution("uncommon-agency").locate_file("")).resolve())
    except Exception:
        return ""


def find_gateway_jobs() -> list[dict]:
    """The Uncommon Agency gateway launchd jobs that are loaded.

    Reads the plists rather than trusting `launchctl list`, because the
    plist is where the ProgramArguments are - and the command is what
    says which copy of the code is actually serving.
    """
    found = []
    agents = Path.home() / "Library" / "LaunchAgents"
    if not agents.is_dir():
        return found
    for label in GATEWAY_LABELS:
        plist = agents / (label + ".plist")
        if not plist.exists():
            continue
        try:
            text = plist.read_text(encoding="utf-8")
        except OSError:
            continue
        args = []
        in_args = False
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("<key>ProgramArguments</key>"):
                in_args = True
                continue
            if in_args:
                if "<string>" in stripped:
                    args.append(stripped.split("<string>", 1)[1]
                                .split("</string>", 1)[0].strip())
                elif stripped.startswith("</array>"):
                    break
        found.append({"label": label, "plist": str(plist), "command": args})
    return found


def gateway_is_package_managed(command: list[str]) -> bool:
    """True when the running gateway IS the installed package.

    The test is simple and it is the whole point: the gateway's own
    script path has to live inside the installed package directory. If
    it does not - a separately deployed copy, which is how a long-lived
    installation usually runs - then replacing the package changed
    nothing that is serving.
    """
    package_dir = installed_package_dir()
    if not package_dir:
        return False
    for arg in command:
        if arg.endswith("gateway.py"):
            try:
                Path(arg).resolve().relative_to(Path(package_dir))
                return True
            except (ValueError, OSError):
                return False
    return False


def restart_gateway(label: str, timeout: int = 20) -> tuple[bool, str]:
    """Restart one launchd job and say whether it worked."""
    try:
        result = subprocess.run(
            ["launchctl", "kickstart", "-k", "gui/%d/%s" % (os.getuid(), label)],
            capture_output=True, text=True, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return False, "could not restart %s: %s" % (label, exc)
    if result.returncode != 0:
        return False, ("could not restart %s: %s"
                       % (label, (result.stderr or "").strip()[:200]))
    return True, "restarted %s" % label


def wait_for_health(url: str, timeout: float = 30.0) -> tuple[bool, dict]:
    """Poll the gateway's health until it answers, or give up.

    A restart is not instantaneous and a gateway that is coming back
    answers for a while before it answers properly, so "did it come
    back" is a wait, not an instant.
    """
    import urllib.error
    import urllib.request
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            request = urllib.request.Request(url + "/mesh/health")
            with urllib.request.urlopen(request, timeout=5) as response:
                payload = json.loads(response.read().decode("utf-8", "replace"))
            if isinstance(payload, dict) and payload.get("ok"):
                return True, payload
            last = "health answered but not ok: %s" % payload
        except Exception as exc:  # noqa: BLE001
            last = str(exc)[:120]
        time.sleep(1.0)
    return False, {"error": last or "no answer"}


def verify_running_version(url: str, target: str,
                           timeout: float = 30.0) -> tuple[bool, dict]:
    """Restart nothing; just ask the running gateway what it is.

    Returns (matches, payload). The gateway reports its own version in
    its health answer, so this compares what is SERVING against what
    was installed.
    """
    ok, payload = wait_for_health(url, timeout=timeout)
    if not ok:
        return False, payload
    running = str(payload.get("version") or "")
    if not running:
        return False, {"error": "the running gateway does not report a version",
                       "health": payload}
    if running != target:
        return False, {"error": "the running gateway is %s, not %s"
                               % (running, target),
                       "running": running, "health": payload}
    return True, payload


def gateway_restart_plan(target: str, current: str) -> dict:
    """What it will take for the SERVING code to actually become target.

    Two outcomes, and the difference matters more than it looks:

      * the gateway IS the installed package - a restart is enough, and
        we can do it and then check;
      * the gateway is a separately deployed copy - restarting changes
        nothing, because the file on disk was never replaced. The honest
        answer is the exact deploy-and-restart step, not a fake success.
    """
    jobs = find_gateway_jobs()
    package_dir = installed_package_dir()
    for job in jobs:
        if gateway_is_package_managed(job["command"]):
            return {"mode": "package", "jobs": jobs, "package_dir": package_dir,
                    "restart_labels": [job["label"]]}
    if jobs:
        return {"mode": "deployed", "jobs": jobs, "package_dir": package_dir,
                "restart_labels": []}
    return {"mode": "unknown", "jobs": [], "package_dir": package_dir,
            "restart_labels": []}
