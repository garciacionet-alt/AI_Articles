#!/usr/bin/env python3
"""AMC (Agent Memory Commons) health witnessing for Uncommon Agency.

Reports on the Agent Memory Commons — the shared note space for the
operator's agents.  The semantic database and note tree are operator
choices; Engraphis and Obsidian are examples of the kinds of semantic
databases and note trees operators may use, but are not requirements.

The operator configures each component via the ``components`` list in
the ``amc`` block, or via legacy top-level keys for backward
compatibility with existing deployments.

Standard library only.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_ENGRAPHIS_DB = Path.home() / ".engraphis" / "engraphis.db"
# The vault lives in iCloud Drive on macOS. That path does not exist on
# Linux, so it is a DEFAULT and not a requirement: TIINY_VAULT_PATH (or
# HERMES_VAULT) overrides it, and a platform without the directory simply
# reports the memory layer as absent rather than failing to start.
DEFAULT_VAULT_PATH = Path(os.environ.get(
    "TIINY_VAULT_PATH",
    str(Path.home() / "Library" / "Mobile Documents" / "clouddocs" / "OpenHuman" / "projects"),
))

# Default path for the commons itself — the vault root the operator
# chooses.  Reuses the same environment-resolution as the legacy
# vault path, but is explicitly named for the generic case.
DEFAULT_COMMONS_PATH = Path(os.environ.get(
    "TIINY_VAULT_PATH",
    str(Path.home() / "Library" / "Mobile Documents" / "clouddocs" / "OpenHuman" / "projects"),
))

_CACHE: dict = {}
_CACHE_TIME = 0.0


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _format_age(seconds: float | None) -> str:
    if seconds is None:
        return "never"
    if seconds < 60:
        return f"{int(seconds)}s ago"
    if seconds < 3600:
        return f"{int(seconds // 60)}m ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h ago"
    return f"{int(seconds // 86400)}d ago"


def _is_process_running(pattern: str) -> bool:
    """Check if a process matching *pattern* is running.

    ``pgrep -f`` is the primary route because it is present on both macOS
    and Linux, but it is not everywhere: a minimal container image may not
    ship procps. The fallback reads ``/proc`` directly, which is Linux-only
    and the reason this function has a branch at all. If neither works the
    answer is False — a monitor that cannot see the process reports it as
    down, which is the safe direction for a health probe.
    """
    try:
        res = subprocess.run(["pgrep", "-f", pattern],
                             capture_output=True, text=True, timeout=3)
        if res.returncode == 0:
            return True
        # pgrep ran and found nothing: that is a real answer on a platform
        # that has pgrep. Only fall through when pgrep is absent entirely.
        if res.returncode == 1:
            return False
    except FileNotFoundError:
        pass
    except Exception:
        return False

    # No pgrep. Read /proc directly (Linux, and WSL).
    try:
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            try:
                with open(f"/proc/{entry}/cmdline", "rb") as fh:
                    cmdline = fh.read().replace(b"\x00", b" ").decode("utf-8", "replace")
            except Exception:
                continue
            if pattern in cmdline:
                return True
    except Exception:
        pass
    return False


# ---------------------------------------------------------------------------
# Legacy probe functions — thin wrappers for backward-compatible config.
# ---------------------------------------------------------------------------
# These are preserved so that any existing code that calls
# probe_engraphis / probe_obsidian / probe_idrive directly continues to
# work.  They are *not* part of the new component model.


def probe_engraphis(db_path: str | Path) -> dict:
    """Probe Engraphis semantic memory layer.

    Legacy wrapper — kept for backward compatibility.  Prefer
    :func:`probe_database` for new deployments.
    """
    return probe_database(db_path, id="engraphis", label="Engraphis", role="semantic memory layer")


def probe_obsidian(vault_path: str | Path) -> dict:
    """Probe Obsidian indexed memory tree.

    Legacy wrapper — kept for backward compatibility.  Prefer
    :func:`probe_index` for new deployments.
    """
    return probe_index(vault_path, id="obsidian", label="Obsidian", role="indexed memory tree")


def probe_idrive(paths: list[str | Path]) -> dict:
    """Probe the shared and replicated sandbox filesystem.

    Legacy wrapper — kept for backward compatibility.  Prefer
    :func:`probe_paths` for new deployments.
    """
    return probe_paths(paths, id="idrive", label="iDrive", role="shared & replicated sandbox filesystem")


# ---------------------------------------------------------------------------
# Generic probe functions — the new component model.
# ---------------------------------------------------------------------------


def probe_path(path: str | Path, *,
               id: str = "", label: str = "Path", role: str = "path",
               fallback_state: str = "down") -> dict:
    """Probe a single file or directory *path*.

    Returns a subsystem dict keyed by the probe contract:
    ``id``, ``label``, ``role``, ``state``, ``summary``, ``detail``, ``error``.

    * ``state`` is ``"up"`` when the path exists, ``fallback_state`` when absent.
    * ``detail`` includes ``path``.
    """
    p = Path(path).expanduser()
    detail: dict = {"path": str(p)}
    if not p.exists():
        return {
            "id": id, "label": label, "role": role,
            "state": fallback_state,
            "summary": f"{label.lower()} not found",
            "detail": detail, "error": None,
        }
    try:
        st = p.stat()
        return {
            "id": id, "label": label, "role": role,
            "state": "up",
            "summary": f"exists ({st.st_size} bytes)",
            "detail": {**detail, "exists": True},
            "error": None,
        }
    except Exception as e:
        return {
            "id": id, "label": label, "role": role,
            "state": "degraded",
            "summary": "error stat'ing path",
            "detail": detail, "error": str(e),
        }


def probe_database(db_path: str | Path, *,
                   id: str = "database",
                   label: str = "Semantic database",
                   role: str = "semantic memory layer") -> dict:
    """Probe a SQLite-family database.

    The database file must exist and be readable.  If an SQLite process
    is running the component is ``up``; stale writes (> 24 h) make it
    ``degraded``.

    * ``detail`` includes ``path``, ``size_mb``, ``last_write_age_s``,
      ``last_write`` (ISO), ``process_running``.
    """
    p = Path(db_path).expanduser()
    base = {
        "id": id, "label": label, "role": role,
        "detail": {"path": str(p)},
    }
    if not p.exists():
        return {**base, "state": "down", "summary": "database not found",
                "error": "database file missing"}

    try:
        size_bytes = p.stat().st_size
        mtime = p.stat().st_mtime
        wal = p.parent / (p.name + "-wal")
        if wal.exists():
            mtime = max(mtime, wal.stat().st_mtime)

        age_s = max(0.0, time.time() - mtime)
        proc_running = _is_process_running(label.split()[0].lower())

        state = "up" if age_s < 86400 else "degraded"
        summary = f"last write {_format_age(age_s)} ({size_bytes // (1024*1024)} MB)"

        return {
            **base,
            "state": state,
            "summary": summary,
            "detail": {
                "path": str(p),
                "size_mb": round(size_bytes / (1024 * 1024), 2),
                "last_write_age_s": round(age_s, 1),
                "last_write": datetime.fromtimestamp(mtime, timezone.utc).isoformat(),
                "process_running": proc_running,
            },
            "error": None,
        }
    except Exception as e:
        return {
            **base, "state": "degraded",
            "summary": "error reading database",
            "error": str(e),
        }


def probe_index(vault_path: str | Path, *,
                id: str = "index",
                label: str = "Note tree",
                role: str = "indexed memory tree") -> dict:
    """Probe a directory of notes (e.g. an Obsidian vault).

    Bounded walk for the newest ``.md`` file (up to 3 s or 20 000
    files).  Reports ``state`` based on the freshness of the latest
    note and whether the companion app is running.

    * ``detail`` includes ``vault_path``, ``process_running``,
      ``last_index_age_s``, ``last_index_event``, ``latest_note``,
      ``files_scanned``.
    """
    vp = Path(vault_path).expanduser()
    base = {
        "id": id, "label": label, "role": role,
        "detail": {"vault_path": str(vp)},
    }
    if not vp.exists() or not vp.is_dir():
        return {**base, "state": "down",
                "summary": "vault directory missing",
                "error": "path not found"}

    proc_running = _is_process_running(label.split()[0].lower())

    newest_mtime = 0.0
    newest_file = ""
    file_count = 0
    start_t = time.time()

    skip_dirs = {".git", ".obsidian", ".cache", "node_modules", ".trash"}
    try:
        for root, dirs, files in os.walk(str(vp)):
            dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".")]
            for f in files:
                if f.endswith(".md"):
                    file_count += 1
                    fp = os.path.join(root, f)
                    try:
                        mt = os.path.getmtime(fp)
                        if mt > newest_mtime:
                            newest_mtime = mt
                            newest_file = f
                    except OSError:
                        pass
                if file_count >= 20000 or (time.time() - start_t) > 3.0:
                    break
            if file_count >= 20000 or (time.time() - start_t) > 3.0:
                break
    except Exception:
        pass

    age_s = max(0.0, time.time() - newest_mtime) if newest_mtime > 0 else None

    if proc_running and age_s is not None and age_s < 86400:
        state = "up"
    elif proc_running or (age_s is not None and age_s < 86400):
        state = "degraded"
    else:
        state = "down"

    summary = f"indexed {_format_age(age_s)}" if age_s is not None else "no notes found"
    if not proc_running:
        summary += " (app not running)"

    return {
        **base,
        "state": state,
        "summary": summary,
        "detail": {
            "vault_path": str(vp),
            "process_running": proc_running,
            "last_index_age_s": round(age_s, 1) if age_s is not None else None,
            "last_index_event": datetime.fromtimestamp(newest_mtime, timezone.utc).isoformat() if newest_mtime > 0 else None,
            "latest_note": newest_file,
            "files_scanned": file_count,
        },
        "error": None,
    }


# ---------------------------------------------------------------------------
# Legacy _detect_provider / _materialised helpers (for probe_paths).
# ---------------------------------------------------------------------------


def _detect_provider(p: Path) -> str:
    """Return the cloud-storage provider for *p*.

    Returns one of: "iCloud", "OneDrive", "GoogleDrive", "local".

    The heuristics look at path components because CloudStorage
    FileProvider paths differ by provider:

    * iCloud:      ~/Library/Documents/clouddocs
    * OneDrive:    ~/Library/CloudStorage/OneDrive-*
    * Google Drive: ~/Library/CloudStorage/GoogleDrive-*
    * Local:       anything else
    """
    p_str = str(p.expanduser()).lower()
    if "clouddocs" in p_str or "mobile documents/clouddocs" in p_str:
        return "iCloud"
    if "onedrive" in p_str:
        return "OneDrive"
    if "gddirectsync" in p_str:
        return "GoogleDrive"
    if "google" in p_str and "drive" in p_str:
        return "GoogleDrive"
    return "local"


def _provider_label(provider: str) -> str:
    """Human-readable label for a provider."""
    return {"iCloud": "iCloud Drive", "OneDrive": "OneDrive",
            "GoogleDrive": "Google Drive", "local": "iDrive"}.get(
        provider, provider)


def _materialised(path: Path, sample: int = 40, depth: int = 3) -> tuple[int, int]:
    """How many of the files under *path* are actually on this machine.

    Counts placeholders (UF_DATALESS flag) to detect cloud-sync
    stubs that haven't been materialised locally.
    """
    total = 0
    placeholders = 0
    stack = [(path, 0)]
    while stack and total < sample:
        here, level = stack.pop()
        if level > depth:
            continue
        try:
            entries = list(os.scandir(here))
        except OSError:
            continue
        for entry in entries[:64]:
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append((Path(entry.path), level + 1))
                    continue
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            total += 1
            if getattr(st, "st_flags", 0) & 0x40000000:
                placeholders += 1
            if total >= sample:
                break
    return total, placeholders


def probe_paths(paths: list[str | Path], *,
                id: str = "paths",
                label: str = "Replicated storage",
                role: str = "replicated filesystem") -> dict:
    """Probe a list of filesystem paths.

    Supports iCloud Drive, OneDrive, Google Drive, and local paths.
    Detects provider per path and produces a combined report.

    * ``detail`` includes ``paths`` (comma-separated), ``providers``
      (list), ``free`` (first path's GB), provider details.
    """
    if not paths:
        return {
            "id": id, "label": label, "role": role,
            "state": "not-configured",
            "summary": "not configured on this host",
            "detail": {"paths": ""},
            "error": None,
        }

    present: list[dict] = []
    missing: list[str] = []
    providers_seen: set[str] = set()

    for p in paths:
        sp = Path(str(p)).expanduser()
        if sp.exists():
            entry = {"path": str(sp), "mounted": os.path.ismount(sp)}
            try:
                st = os.statvfs(sp)
                entry["free_gb"] = round((st.f_bavail * st.f_frsize) / (1024 ** 3), 1)
                entry["total_gb"] = round((st.f_blocks * st.f_frsize) / (1024 ** 3), 1)
            except Exception:
                pass
            providers_seen.add(_detect_provider(sp))
            present.append(entry)
        else:
            missing.append(str(sp))

    if missing and not present:
        state = "down"
        summary = f"path missing ({missing[0]})"
    elif missing:
        state = "degraded"
        summary = f"{len(present)} present, {len(missing)} missing"
    else:
        state = "up"
        mounts = len([e for e in present if e["mounted"]])
        summary = (f"{len(present)} mount(s) active" if mounts == len(present)
                   else f"{len(present)} path(s) available")

    provider_labels = [_provider_label(p) for p in sorted(providers_seen)]
    summary_prefix = ", ".join(provider_labels) if provider_labels else f"{len(present)} path(s) available"

    total_sampled = 0
    total_placeholders = 0
    for entry in present:
        n, ph = _materialised(Path(entry["path"]))
        total_sampled += n
        total_placeholders += ph

    provider_details: dict[str, dict] = {}
    for provider in ("iCloud", "OneDrive", "GoogleDrive"):
        provider_paths_list = [e for e in present if _detect_provider(Path(e["path"])) == provider]
        if not provider_paths_list:
            continue
        n, ph = 0, 0
        for pp in provider_paths_list:
            ps, pp_h = _materialised(Path(pp["path"]))
            n += ps
            ph += pp_h
        provider_details[provider] = {
            "files": f"{n - ph} of {n} local" if n else None,
            "status": "files local" if ph == 0 else f"{ph} file(s) not downloaded",
        }

    if total_placeholders > 0:
        state = "degraded"

    if total_placeholders > 0:
        summary = f"{summary_prefix}, {total_placeholders} file(s) not downloaded"
    elif total_sampled:
        summary = f"{summary_prefix}, files local"
    else:
        summary = summary_prefix

    detail = {
        "paths": ", ".join(e["path"] for e in present),
        "providers": list(sorted(providers_seen)),
    }
    if present and present[0].get("free_gb") is not None:
        detail["free"] = f"{present[0]['free_gb']} GB of {present[0].get('total_gb')} GB"

    return {
        "id": id, "label": label, "role": role,
        "state": state, "summary": summary,
        "detail": detail,
        "error": f"missing paths: {missing}" if missing else None,
    }


# ---------------------------------------------------------------------------
# Component resolution and collect().
# ---------------------------------------------------------------------------

# Legacy config keys that should be mapped to components for
# backward-compatibility.
LEGACY_KEYS = ("engraphis_db", "vault_path", "idrive_paths")


def _resolve_components(amc_cfg: dict) -> list[dict]:
    """Resolve the component list from *amc_cfg*.

    Precedence:

    1. If ``amc_cfg`` has a ``components`` list, use it verbatim.
    2. Else if any legacy key is present, map it to components.
    3. Else return a single ``commons`` component.
    """
    if "components" in amc_cfg:
        return list(amc_cfg["components"])

    if any(k in amc_cfg for k in LEGACY_KEYS):
        components = []
        if "engraphis_db" in amc_cfg:
            components.append({
                "id": "engraphis",
                "label": "Semantic database",
                "role": "semantic memory layer",
                "kind": "database",
                "path": amc_cfg["engraphis_db"],
            })
        if "vault_path" in amc_cfg:
            components.append({
                "id": "obsidian",
                "label": "Note tree",
                "role": "indexed memory tree",
                "kind": "index",
                "path": amc_cfg["vault_path"],
            })
        if "idrive_paths" in amc_cfg:
            components.append({
                "id": "idrive",
                "label": "Replicated storage",
                "role": "replicated filesystem",
                "kind": "paths",
                "paths": list(amc_cfg["idrive_paths"]),
            })
        return components

    # Default: the commons itself.
    return [{
        "id": "commons",
        "label": "Agent Memory Commons",
        "role": "shared note space",
        "kind": "index",
        "path": str(amc_cfg.get("commons_path") or DEFAULT_COMMONS_PATH),
    }]


def _probe_component(comp: dict) -> dict:
    """Run the appropriate generic probe for one component dict."""
    kind = comp.get("kind", "path")
    cid = comp.get("id", kind)
    clabel = comp.get("label", comp.get("id", kind).title())
    crow = comp.get("role", kind)

    if kind == "path":
        return probe_path(comp["path"], id=cid, label=clabel, role=crow)
    elif kind == "database":
        return probe_database(comp["path"], id=cid, label=clabel, role=crow)
    elif kind == "index":
        return probe_index(comp["path"], id=cid, label=clabel, role=crow)
    elif kind == "paths":
        return probe_paths(comp.get("paths", []), id=cid, label=clabel, role=crow)
    else:
        return {
            "id": cid, "label": clabel, "role": crow,
            "state": "down",
            "summary": f"unknown kind: {kind}",
            "detail": {}, "error": f"unknown kind: {kind}",
        }


def collect(config: dict | None = None) -> dict:
    """Collect AMC status across subsystems.

    Accepts a dict and returns ``{"object": "list", "fetched_at": <iso>,
    "subsystems": [<probe results>]}``.

    Config contract:

    * ``config["amc"]["components"]`` — a list of component dicts.
      Each component may override ``id``, ``label``, ``role``,
      ``kind``.  ``kind`` is one of: ``"path"``, ``"database"``,
      ``"index"``, ``"paths"``.

    * Legacy keys (still supported): ``"engraphis_db"``,
      ``"vault_path"``, ``"idrive_paths"``.  These map to the
      corresponding generic component types so existing deployments
      behave identically.

    * ``config["amc"]["poll_seconds"]`` — cache TTL (default 300 s).
    """
    global _CACHE, _CACHE_TIME
    cfg = config or {}
    amc_cfg = cfg.get("amc") or {}

    poll_s = int(amc_cfg.get("poll_seconds") or 300)
    now = time.time()
    if _CACHE and (now - _CACHE_TIME) < poll_s and not config.get("force"):
        return _CACHE

    components = _resolve_components(amc_cfg)
    subsystems = [_probe_component(c) for c in components]

    res = {
        "object": "list",
        "fetched_at": _iso_now(),
        "subsystems": subsystems,
    }
    _CACHE = res
    _CACHE_TIME = now
    return res
