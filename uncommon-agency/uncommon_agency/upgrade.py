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

    Returns a dict with keys: current, latest, available, message,
    release_notes (dict with url, verified, note).
    No telemetry beyond the PyPI HTTP request itself.
    """
    if current is None:
        current = current_version()
    payload = _read_pypi()
    if payload is None:
        return {"current": current, "latest": None, "available": False,
                "message": "Could not reach PyPI to check for updates.",
                "release_notes": {"url": None, "verified": False,
                                  "note": "Release notes unavailable while PyPI cannot be reached."}}
    info = payload.get("info", {})
    latest = info.get("version", "")
    available = _version_gt(latest, current)
    notes = release_notes_for(latest, payload=payload) if latest else {
        "url": None, "verified": False, "note": "No release version reported by PyPI."
    }
    if not available:
        return {"current": current, "latest": latest, "available": False,
                "message": f"Up to date — running {current} (latest {latest}).",
                "release_notes": notes}
    return {"current": current, "latest": latest, "available": True,
            "message": f"Upgrade available: {current} → {latest}",
            "release_notes": notes}


def _url_contains_version(url: str, version: str) -> bool:
    """Fetch a release-notes URL (text/markdown/html) and check if *version* is mentioned."""
    if not url or not version:
        return False
    # Convert GitHub blob URL to raw when checking CHANGELOG.md so the heading is visible.
    probe = url
    if "github.com/" in probe and "/blob/" in probe:
        probe = probe.replace("github.com/", "raw.githubusercontent.com/", 1).replace("/blob/", "/", 1)
    try:
        import urllib.request
        with urllib.request.urlopen(probe, timeout=6) as resp:
            text = resp.read(200_000).decode("utf-8", "replace")
        return (f"## [{version}]" in text or f"## {version}" in text or
                f"v{version}" in text or f"/tag/v{version}" in text or
                f"Release {version}" in text)
    except Exception:
        return False


def release_notes_for(version: str, payload: dict | None = None,
                      fetch_fn=None) -> dict:
    """Locate verified release notes for *version*, or say honestly none were found.

    Per beta spec: link to the release notes / changelog for that version before
    the user commits. If notes for that version cannot be found, say so rather
    than linking somewhere generic and implying they are there.
    """
    ver = str(version or "").strip()
    if not ver:
        return {"url": None, "verified": False,
                "note": "No target version specified for release notes."}
    _fetch = fetch_fn or _url_contains_version
    info = (payload or {}).get("info") or {}
    project_urls = info.get("project_urls") or {}
    candidates: list[str] = []
    for key in ("Release Notes", "Changelog", "Change Log", "Changes"):
        u = project_urls.get(key)
        if isinstance(u, str) and u.strip().startswith(("http://", "https://")):
            candidates.append(u.strip())
    # Also check GitHub releases tag URL if Source/Repository/Homepage points to GitHub.
    for key in ("Source", "Repository", "Homepage"):
        u = project_urls.get(key) or info.get("home_page") or ""
        if isinstance(u, str) and "github.com/" in u:
            base = u.strip().rstrip("/")
            if "/tree/" in base:
                base = base.split("/tree/", 1)[0]
            candidates.append(f"{base}/releases/tag/v{ver}")
            candidates.append(f"{base}/blob/main/CHANGELOG.md")
    seen: set[str] = set()
    for url in candidates:
        if url in seen:
            continue
        seen.add(url)
        if _fetch(url, ver):
            return {"url": url, "verified": True,
                    "note": f"Release notes verified for {ver}."}
    # Check local CHANGELOG.md in case the version matches the installed tree.
    here = Path(__file__).resolve().parent
    for local_cl in (here / "CHANGELOG.md", here.parent / "CHANGELOG.md"):
        try:
            text = local_cl.read_text(encoding="utf-8")
            if f"## [{ver}]" in text or f"## {ver}" in text:
                return {"url": None, "verified": False,
                        "note": f"Notes for {ver} exist in local CHANGELOG.md, but no public release-notes URL was verified."}
        except OSError:
            pass
    return {"url": None, "verified": False,
            "note": f"No published release notes found for version {ver}."}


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


def refuse_if_busy(reservations_fn=None, locks_fn=None,
                   inflight_fn=None) -> dict:
    """Check if an upgrade can proceed. Refuses when busy.

    *reservations_fn*, *locks_fn*, and *inflight_fn* are injected for testing.
    """
    active = []
    _reservations_fn = reservations_fn or _get_active
    _locks_fn = locks_fn or _get_controller_locks
    _inflight_fn = inflight_fn or _get_inflight_requests
    for entry in _reservations_fn():
        for dev in entry.get("devices", [entry.get("device", "?")]):
            expires = float(entry.get("expires", 0))
            when = datetime.fromtimestamp(expires, tz=timezone.utc).isoformat()
            owner = entry.get("owner", "?")
            active.append(f"reservation: {owner} on {dev} (until {when})")
    for lock in _locks_fn():
        dev = lock.get("device", "unknown")
        active.append(f"controller lock: {lock.get('identity','?')} on {dev}")
    for req in _inflight_fn():
        if isinstance(req, dict):
            key = req.get("slot") or req.get("target") or "unknown"
            cnt = int(req.get("count") or 1)
            active.append(f"in-flight request(s): {cnt} active on {key}")
        elif req:
            active.append(f"in-flight request: {req}")
    if active:
        return {"allowed": False, "active": active,
                "refuse_msg": (f"Upgrade refused: {len(active)} item(s) active. "
                               "Retry when these clear. Do not cancel another agent's work.")}
    return {"allowed": True, "active": [], "refuse_msg": None}


def _get_inflight_requests() -> list[dict]:
    """Current in-flight inference requests recorded by mesh._INFLIGHT.

    Checks both the flat-tree module (``sys.modules["mesh"]``) and the
    installed package module (``uncommon_agency.mesh``) so an in-flight
    request is never missed when ``upgrade.py`` lives inside the package
    while ``gateway.py`` runs in the flat tree.
    """
    candidates = []
    for mod_name in ("mesh", "uncommon_agency.mesh"):
        mod = sys.modules.get(mod_name)
        if mod is not None and mod not in candidates:
            candidates.append(mod)
    if not candidates:
        try:
            from . import mesh as _mesh
            candidates.append(_mesh)
        except ImportError:
            try:
                import mesh as _mesh
                candidates.append(_mesh)
            except ImportError:
                return []
    out: list[dict] = []
    seen_tables: set[int] = set()
    for _mesh in candidates:
        guard = getattr(_mesh, "_INFLIGHT_GUARD", None)
        table = getattr(_mesh, "_INFLIGHT", None)
        if table is None or id(table) in seen_tables:
            continue
        seen_tables.add(id(table))
        if guard is not None:
            with guard:
                items = list(table.items())
        else:
            items = list(table.items())
        for slot, count in items:
            if int(count or 0) > 0:
                out.append({"slot": str(slot), "count": int(count)})
    return out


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


def _is_valid_version_token(ver: str) -> bool:
    """Strict allow-list for a PyPI version string passed to pip/pipx."""
    import re
    return bool(re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}(?:(?:a|b|rc|post|dev)[0-9]+)?", str(ver or "").strip()))


def _is_zipapp_runtime() -> bool:
    """True when running from a standalone .pyz archive."""
    here = str(Path(__file__).resolve())
    return ".pyz" in here


def restart_instruction(plan: dict) -> str:
    """Exact restart instruction matching the detected gateway runtime."""
    mode = plan.get("mode") or "unknown"
    jobs = plan.get("jobs") or []
    labels = [j["label"] for j in jobs if j.get("label")]
    if mode == "package" and plan.get("restart_labels"):
        cmds = [f"launchctl kickstart -k gui/$(id -u)/{lbl}"
                for lbl in plan["restart_labels"]]
        return " && ".join(cmds)
    if mode == "deployed":
        if labels:
            restarts = " && ".join(f"launchctl kickstart -k gui/$(id -u)/{lbl}" for lbl in labels)
            return (f"Redeploy the updated package files into the gateway directory, "
                    f"then restart: {restarts}")
        return "Redeploy the updated package files into your gateway directory and restart the gateway service."
    if _is_zipapp_runtime():
        return "Replace ~/.local/bin/uncommon-agency with the new uncommon-agency.pyz and run: systemctl --user restart uncommon-agency.service"
    return "Restart your Uncommon Agency gateway service so the new version is serving, then verify GET /mesh/health."


def upgrade_status_snapshot(current: str | None = None,
                            reservations_fn=None,
                            locks_fn=None,
                            inflight_fn=None) -> dict:
    """Local-only upgrade status snapshot. Never contacts PyPI."""
    cur = current or current_version()
    method = detect_install_method()
    plan = gateway_restart_plan(cur, cur)
    busy = refuse_if_busy(reservations_fn=reservations_fn,
                          locks_fn=locks_fn,
                          inflight_fn=inflight_fn)
    can_self_upgrade = (
        plan.get("mode") == "package"
        and method.get("method") in ("pipx", "venv")
        and not _is_zipapp_runtime()
    )
    return {
        "ok": True,
        "current_version": cur,
        "install_method": method.get("method", "unknown"),
        "gateway_mode": plan.get("mode", "unknown"),
        "can_self_upgrade": can_self_upgrade,
        "busy": busy,
        "restart_step": restart_instruction(plan),
        "auto_upgrade": False,
        "telemetry": False,
    }


def execute_panel_upgrade(target: str, *,
                          current: str | None = None,
                          reservations_fn=None,
                          locks_fn=None,
                          inflight_fn=None,
                          backup_fn=None,
                          method_fn=None,
                          plan_fn=None,
                          run_fn=None,
                          restart_fn=None,
                          verify_fn=None) -> dict:
    """User-initiated upgrade path invoked from the control panel.

    Safety contract:
      1. Validate target version format strictly (no shell metacharacters).
      2. Refuse while busy (reservations, controller locks, or in-flight requests).
      3. Record previous version and back up metadata BEFORE touching anything;
         if backup fails, abort immediately. Never log or return key material.
      4. Always include rollback instructions naming the previous version and
         the backup path.
      5. Only self-upgrade in-process when the running gateway IS the installed
         package inside a known pipx/venv environment. Otherwise return the
         honest pinned exact command + restart step without mutating code.
    """
    ver = str(target or "").strip()
    if not _is_valid_version_token(ver):
        return {"ok": False, "status": 400,
                "error": f"Invalid target version: {ver!r}"}

    prev = current or current_version()
    busy = refuse_if_busy(reservations_fn=reservations_fn,
                          locks_fn=locks_fn,
                          inflight_fn=inflight_fn)
    if not busy.get("allowed"):
        return {
            "ok": False,
            "status": 409,
            "reason": "busy",
            "error": busy.get("refuse_msg") or "Upgrade refused: active work in progress.",
            "active": busy.get("active") or [],
            "previous_version": prev,
            "target_version": ver,
        }

    # Back up metadata BEFORE making any change; abort on failure.
    _backup = backup_fn or backup_metadata
    try:
        backup = _backup()
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "status": 500,
            "reason": "backup_failed",
            "error": f"Metadata backup failed; upgrade aborted before making any changes: {exc}",
            "previous_version": prev,
            "target_version": ver,
        }
    backup_path = str((backup or {}).get("backup_path") or "")
    if not backup_path:
        return {
            "ok": False,
            "status": 500,
            "reason": "backup_failed",
            "error": "Metadata backup returned no backup path; upgrade aborted.",
            "previous_version": prev,
            "target_version": ver,
        }

    rollback = rollback_instruction(prev, backup_path)
    method = (method_fn or detect_install_method)()
    plan = (plan_fn or gateway_restart_plan)(ver, prev)
    exact_cmd = exact_upgrade_command(ver, method)
    restart_step = restart_instruction(plan)
    safe_backup_summary = {
        "backup_path": backup_path,
        "files_count": int((backup or {}).get("files_count") or 0),
    }

    can_self = (
        plan.get("mode") == "package"
        and method.get("method") in ("pipx", "venv")
        and not _is_zipapp_runtime()
    )
    if not can_self:
        return {
            "ok": True,
            "status": 200,
            "mode": "exact_command",
            "message": (
                "Metadata backed up. Because this gateway is not running directly "
                "from a self-replaceable pipx/venv package, run the exact pinned "
                "command below and then restart the gateway."
            ),
            "previous_version": prev,
            "target_version": ver,
            "install_method": method.get("method", "unknown"),
            "gateway_mode": plan.get("mode", "unknown"),
            "backup": safe_backup_summary,
            "command": exact_cmd,
            "restart_step": restart_step,
            "rollback": rollback,
        }

    # Package-managed self-upgrade path: run pinned installer, restart, verify.
    if method.get("method") == "pipx":
        argv = ["pipx", "upgrade", f"uncommon-agency=={ver}"]
    else:
        argv = [sys.executable, "-m", "pip", "install", "--upgrade", f"uncommon-agency=={ver}"]

    _run = run_fn or (lambda cmd: subprocess.run(cmd, capture_output=True, text=True, timeout=180))
    try:
        proc = _run(argv)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "status": 500,
            "mode": "failed",
            "error": f"Installer execution failed: {exc}",
            "previous_version": prev,
            "target_version": ver,
            "backup": safe_backup_summary,
            "command": exact_cmd,
            "rollback": rollback,
        }
    if getattr(proc, "returncode", 1) != 0:
        err_tail = (getattr(proc, "stderr", "") or getattr(proc, "stdout", "") or "").strip()[:400]
        return {
            "ok": False,
            "status": 500,
            "mode": "failed",
            "error": f"Package install failed (exit {getattr(proc, 'returncode', 1)}): {err_tail}",
            "previous_version": prev,
            "target_version": ver,
            "backup": safe_backup_summary,
            "command": exact_cmd,
            "rollback": rollback,
        }

    _restart = restart_fn or restart_gateway
    restarted = []
    for label in plan.get("restart_labels") or []:
        ok, msg = _restart(label)
        restarted.append({"label": label, "ok": bool(ok), "message": msg})
        if not ok:
            return {
                "ok": False,
                "status": 500,
                "mode": "restart_failed",
                "error": f"Package {ver} installed, but gateway restart failed: {msg}",
                "previous_version": prev,
                "target_version": ver,
                "backup": safe_backup_summary,
                "restarted": restarted,
                "rollback": rollback,
            }

    _verify = verify_fn or verify_running_version
    matched, health = _verify(gateway_url(), ver)
    if not matched:
        return {
            "ok": False,
            "status": 500,
            "mode": "verify_failed",
            "error": (f"Package {ver} installed, but running gateway did not verify as {ver}: "
                      f"{health.get('error', health)}"),
            "previous_version": prev,
            "target_version": ver,
            "backup": safe_backup_summary,
            "restarted": restarted,
            "health": health,
            "rollback": rollback,
        }

    return {
        "ok": True,
        "status": 200,
        "mode": "upgraded",
        "message": f"Upgraded from {prev} to {ver} and verified gateway health.",
        "previous_version": prev,
        "target_version": ver,
        "running_version": health.get("version"),
        "backup": safe_backup_summary,
        "restarted": restarted,
        "health": health,
        "rollback": rollback,
    }
