#!/usr/bin/env python3
"""AMC (Agent Memory Commons) health witnessing for TiinyMesh.

Witnesses host-side status for:
1. Engraphis (semantic memory layer)
2. Obsidian (indexed memory tree)
3. iDrive (replicated sandbox filesystem)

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
    str(Path.home() / "Library" / "Mobile Documents" / "CloudDocs" / "OpenHuman" / "projects"),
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


def probe_engraphis(db_path: str | Path) -> dict:
    """Probe Engraphis semantic memory layer."""
    p = Path(db_path).expanduser()
    if not p.exists():
        return {
            "id": "engraphis",
            "label": "Engraphis",
            "role": "semantic memory layer",
            "state": "down",
            "summary": "database not found",
            "detail": {"path": str(p)},
            "error": "engraphis.db missing",
        }

    try:
        size_bytes = p.stat().st_size
        mtime = p.stat().st_mtime
        wal = p.parent / (p.name + "-wal")
        if wal.exists():
            mtime = max(mtime, wal.stat().st_mtime)

        age_s = max(0.0, time.time() - mtime)
        proc_running = _is_process_running("engraphis")

        state = "up" if age_s < 86400 else "degraded"
        summary = f"last write {_format_age(age_s)} ({size_bytes // (1024*1024)} MB)"

        return {
            "id": "engraphis",
            "label": "Engraphis",
            "role": "semantic memory layer",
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
            "id": "engraphis",
            "label": "Engraphis",
            "role": "semantic memory layer",
            "state": "degraded",
            "summary": "error reading db",
            "detail": {"path": str(p)},
            "error": str(e),
        }


def probe_obsidian(vault_path: str | Path) -> dict:
    """Probe Obsidian indexed memory tree."""
    vp = Path(vault_path).expanduser()
    if not vp.exists() or not vp.is_dir():
        return {
            "id": "obsidian",
            "label": "Obsidian",
            "role": "indexed memory tree",
            "state": "down",
            "summary": "vault directory missing",
            "detail": {"vault_path": str(vp)},
            "error": "vault path not found",
        }

    proc_running = _is_process_running("Obsidian")

    # Bounded scan for newest markdown file mtime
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

    # Determine state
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
        "id": "obsidian",
        "label": "Obsidian",
        "role": "indexed memory tree",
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


def _is_icloud_path(p: Path) -> bool:
    """Is this path inside the iCloud Drive the host keeps in step?

    iCloud Drive is not a mounted volume - it is a folder the file
    provider manages - so the ordinary "is it mounted" question does
    not apply to it, and answering "no" would report a perfectly
    healthy filesystem as broken.
    """
    root = Path.home() / "Library" / "Mobile Documents" / "CloudDocs"
    try:
        p.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _materialised(path: Path, sample: int = 40, depth: int = 3) -> tuple[int, int]:
    """How many of the files under a path are actually on this machine.

    A file the system has not fetched yet is a placeholder: it is
    listed, but its contents live on the far side. Calling the drive
    healthy while its files are still elsewhere is a lie an agent could
    act on, so this counts the placeholders.

    The walk is bounded on purpose - a sample answers the question
    without spending a filesystem scan on every poll.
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
            # UF_DATALESS: the entry exists, the data does not.
            if getattr(st, "st_flags", 0) & 0x40000000:
                placeholders += 1
            if total >= sample:
                break
    return total, placeholders


def probe_idrive(paths: list[str | Path]) -> dict:
    """Probe the shared and replicated filesystem.

    A configured path can be a mounted volume or a folder the system
    keeps in step for us. iCloud Drive is the second kind: it is never
    a mount point, and it is the thing the AMC vault and the whole
    shared work product actually live on. So "present" is the test for
    health, and "mounted" is only one way to be present.
    """
    if not paths:
        return {
            "id": "idrive",
            "label": "iDrive",
            "role": "shared & replicated sandbox filesystem",
            "state": "not-configured",
            "summary": "not configured on this host",
            "detail": {"paths": ""},
            "error": None,
        }

    present = []
    missing = []
    icloud = False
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
            if _is_icloud_path(sp):
                icloud = True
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

    detail = {"paths": ", ".join(e["path"] for e in present)}
    if present and present[0].get("free_gb") is not None:
        detail["free"] = f"{present[0]['free_gb']} GB of {present[0].get('total_gb')} GB"

    # Sample every configured path, so a list of shared locations is
    # reported on as a whole.
    sampled = 0
    placeholders = 0
    for entry in present:
        n, not_here = _materialised(Path(entry["path"]))
        sampled += n
        placeholders += not_here

    if icloud:
        # The path being inside the iCloud Drive is a fact about the
        # filesystem. The question that matters is whether the files are
        # actually here - a drive whose contents are still placeholders
        # is present but not usable.
        if sampled:
            detail["files"] = f"{sampled - placeholders} of {sampled} local"
        if placeholders:
            state = "degraded"
            summary = f"iCloud Drive, {placeholders} file(s) not downloaded"
        else:
            summary = "iCloud Drive, files local" if sampled else "iCloud Drive"

    return {
        "id": "idrive",
        "label": "iDrive",
        "role": "shared & replicated sandbox filesystem",
        "state": state,
        "summary": summary,
        "detail": detail,
        "error": f"missing paths: {missing}" if missing else None,
    }



def collect(config: dict | None = None) -> dict:
    """Collect AMC status across subsystems."""
    global _CACHE, _CACHE_TIME
    cfg = config or {}
    amc_cfg = cfg.get("amc") or {}

    poll_s = int(amc_cfg.get("poll_seconds") or 300)
    now = time.time()
    if _CACHE and (now - _CACHE_TIME) < poll_s and not config.get("force"):
        return _CACHE

    db_path = amc_cfg.get("engraphis_db") or str(DEFAULT_ENGRAPHIS_DB)
    vault_path = amc_cfg.get("vault_path") or str(DEFAULT_VAULT_PATH)
    idrive_paths = amc_cfg.get("idrive_paths") or []

    res = {
        "object": "list",
        "fetched_at": _iso_now(),
        "subsystems": [
            probe_engraphis(db_path),
            probe_obsidian(vault_path),
            probe_idrive(idrive_paths),
        ],
    }
    _CACHE = res
    _CACHE_TIME = now
    return res
