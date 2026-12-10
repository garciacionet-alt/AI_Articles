"""reservations.py — who has which Tiiny, and for how long.

A Tiiny has one shared NPU pool. Two agents that both load models onto the
same box will evict each other: the second load frees the NPU share the
first one was using, and the first agent's work dies mid-flight. The
device has no opinion about this — it serves whoever asks — so the
coordination has to live above it.

This module is that coordination, and it lives inside Uncommon Agency on
purpose. The mesh is the only thing every agent already talks to, so
making the mesh the authority means an agent asks the question it is
already asking ("where do I run this?") and gets the answer it needs:
"that box is reserved by someone else for another 6 minutes, here is a
free one."

Three states, and they are different questions:

  * **reserved** — an agent has claimed the box for a period. It may be
    idle right now. This is a claim on the right to use it.
  * **busy** — the box is actually computing. The device says so, in its
    own ``occupants`` array, and the mesh samples it in ``activity.py``.
  * **free** — neither of the above.

A reservation is a TTL marker: it names the holder, the purpose, and an
expiry. It does not outlive its TTL, so a crashed agent cannot hold a box
forever. The state is a single JSON file written atomically and guarded by
an advisory lock, so two agents reserving at the same moment cannot both
win the same box.

Only Tiiny boxes can be reserved. The mesh also routes to local servers
on the Mac and to cloud APIs; neither is an exclusive finite resource the
way an appliance's NPU is, and pretending otherwise would make the
availability report lie.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import config_paths  # noqa: E402

#: Where the reservations live. Next to the mesh config and the holds,
#: because it is the same class of thing: shared mesh state.
RESERVATIONS_DIR = Path(
    os.environ.get("TIINY_RESERVATIONS_DIR", str(config_paths.config_home()))
)
RESERVATIONS_FILE = RESERVATIONS_DIR / "reservations.json"

#: Where the controller lock files live — the base Hermes home.
#: Overridable via env var so the test suite can point at a tmpdir.
#: The default mirrors how the module resolves its own store path.
TIINY_LOCKS_DIR = Path(
    os.environ.get("TIINY_LOCKS_DIR", Path.home() / ".hermes")
)

#: The longest a reservation may last. A day. Long enough for a real job,
#: short enough that a forgotten reservation does not strand a box for ever.
MAX_TTL = 24 * 60 * 60

#: The shortest. Below this a reservation is just a race, and races are
#: better served by the lock.
MIN_TTL = 30

def _now() -> float:
    return time.time()

def _ensure_dir() -> None:
    RESERVATIONS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(RESERVATIONS_DIR, 0o700)
    except OSError:
        pass

def _read() -> dict:
    """The whole reservation file, or an empty structure."""
    try:
        doc = json.loads(RESERVATIONS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"reservations": []}
    if not isinstance(doc, dict):
        return {"reservations": []}
    doc.setdefault("reservations", [])
    return doc

def _write(doc: dict) -> None:
    """Write atomically: temp file, then rename. A reader never sees half."""
    _ensure_dir()
    tmp = RESERVATIONS_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(RESERVATIONS_FILE)

def _lock():
    """An advisory lock on the reservations file.

    Two agents reserving the same box at the same moment must not both
    succeed, so the read-modify-write is serialised by the kernel. The
    lock is advisory and non-blocking here: the caller retries.

    ``fcntl`` is POSIX (macOS and Linux). Windows has no ``fcntl``; the
    ``msvcrt`` branch is the equivalent, and the module stays importable
    there even though the mesh's own runtime is not Windows-native yet.
    """
    _ensure_dir()
    lock_path = RESERVATIONS_DIR / "reservations.lock"
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except ImportError:  # pragma: no cover - Windows
        try:
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return fd
        except OSError:
            os.close(fd)
            raise
    except OSError:
        os.close(fd)
        raise

def _unlock(fd: int) -> None:
    try:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)
    except ImportError:  # pragma: no cover - Windows
        try:
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    try:
        os.close(fd)
    except OSError:
        pass

def _start(entry: dict) -> float:
    """Effective start time of a reservation entry (resolves legacy no-starts_at)."""
    if "starts_at" in entry:
        return float(entry["starts_at"])
    return float(entry.get("created") or 0)

def _expired(entry: dict) -> bool:
    return _now() >= float(entry.get("expires") or 0)

def holds_now(entry: dict) -> bool:
    """True when this reservation's window covers the present moment."""
    start = _start(entry)
    expires = float(entry.get("expires") or 0)
    now = _now()
    return start <= now < expires

def entry_devices(entry: dict) -> list[str]:
    """The device names a reservation covers.

    A reservation for more than one box stores ``device`` as a LIST, so
    code that assumes a single string gets a list where it expected a
    name - and a list is unhashable, which is how the control panel
    started returning HTTP 500 the moment a multi-box reservation
    existed. One normalizer, used everywhere.
    """
    raw = entry.get("devices")
    if raw is None:
        raw = entry.get("device")
    if isinstance(raw, str):
        raw = [raw]
    out = []
    for d in raw or []:
        if isinstance(d, str) and d and d not in out:
            out.append(d)
    return out

def _same_identity(lock_owner: str, owner: str) -> bool:
    """True when a controller lock and a reservation belong to the same agent.

    The two stores name the same job differently. A controller lock records
    the run that took it as ``identity:pid`` -- the identity is stable, the
    pid makes every process unique -- while the mesh's own reservation
    records the stable identity alone. A plain equality test therefore
    makes the mesh refuse a job's own RENEWAL of its own claim: the
    reservation quietly stops being refreshed and lapses in the middle of
    the work it was taken for.

    The pid suffix is the only difference that is allowed. Two different
    agents are two different identities, whoever they are.
    """
    lock_owner = str(lock_owner or "").strip()
    owner = str(owner or "").strip()
    if not lock_owner or not owner:
        return False
    if lock_owner == owner:
        return True
    return lock_owner.startswith(owner + ":")

def controller_locks() -> list[dict]:
    """Scan the controller lock files and return current holds.

    Controller locks live in ``TIINY_LOCKS_DIR`` (default ~/.hermes/), one
    file per device: ``tiiny-lock-<device>.json``.  A file name like
    ``tiiny-lock-tiiny-a.json`` resolves to device ``tiiny-a``.

    Only locks whose ``state`` is ``"held"`` AND whose ``expires`` is in
    the future are returned.  Expired and released locks are treated as
    free — a crashed agent does not hold a device forever.

    The device-less fallback file ``tiiny-lock.json`` (no device name in
    the file name) is **skipped** entirely; it cannot be attributed to
    any device for blocking purposes.  Corrupt / unparseable lock files
    are silently ignored so the mesh is not brought down by a broken
    neighbor.

    Returns a list of normalised dicts in the same shape the mesh's own
    reservations use:

        {"device": "<device>", "owner": "<owner>", "purpose": "<task>",
         "models": [...], "created": <epoch>, "expires": <epoch>}
    """
    now = _now()
    holds: list[dict] = []
    try:
        entries = TIINY_LOCKS_DIR.glob("tiiny-lock*.json")
    except OSError:
        return holds

    for lock_path in entries:
        name = lock_path.name  # e.g. "tiiny-lock-tiiny-a.json"
        # Skip the device-less fallback
        if name == "tiiny-lock.json":
            continue
        # Strip prefix and suffix to get the device name
        if not name.startswith("tiiny-lock-") or not name.endswith(".json"):
            continue
        device = name[len("tiiny-lock-"):-len(".json")]
        if not device:
            continue  # empty device name is useless

        # Read defensively — a partially-written or corrupt file must not
        # crash the mesh.
        try:
            raw = json.loads(lock_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            continue

        if not isinstance(raw, dict):
            continue

        # Only "held" locks with a future expiry count.
        if raw.get("state") != "held":
            continue
        expires = float(raw.get("expires") or 0)
        if now >= expires:
            continue  # expired — the agent died and no longer holds

        holds.append({
            "device": device,
            "owner": str(raw.get("owner") or ""),
            "purpose": str(raw.get("task") or ""),
            "models": list(raw.get("models") or []),
            "created": raw.get("created"),
            "expires": expires,
            # The panel shows how long a hold lasts. Without this it shows
            # "0 seconds remaining" on a lock that is held for another
            # half hour -- which reads as "about to expire" when it is not.
            "expires_in": max(0, int(expires - now)),
        })

    return holds

def _public(entry: dict, now: float | None = None) -> dict:
    """A reservation as an agent sees it."""
    now = now if now is not None else _now()
    expires = float(entry.get("expires") or 0)
    starts_at = _start(entry)
    if expires <= now:
        state = "expired"
    elif starts_at > now:
        state = "scheduled"
    else:
        state = "active"
    return {
        "id": entry.get("id"),
        "device": entry.get("device"),
        "devices": entry_devices(entry),
        "owner": entry.get("owner"),
        "purpose": entry.get("purpose"),
        "models": list(entry.get("models") or []),
        "created": entry.get("created"),
        "starts_at": starts_at,
        "expires": expires,
        "expires_in": max(0, int(expires - now)),
        "expired": expires <= now,
        "state": state,
    }

def active() -> list[dict]:
    """Every live reservation, soonest expiry first.

    Includes both the mesh's own live entries and any active controller
    locks, deduped so a device held in both places is not duplicated.
    Mesh entries win when both exist.
    """
    now = _now()
    doc = _read()
    live = [e for e in doc.get("reservations", [])
            if isinstance(e, dict) and not _expired(e)]
    live.sort(key=lambda e: float(e.get("expires") or 0))
    result = [_public(e, now) for e in live]

    # Add controller holds that don't already appear in the mesh store
    mesh_held = set()
    for r in result:
        for d in entry_devices(r):
            mesh_held.add(d)

    for hold in controller_locks():
        dev = hold["device"]
        if dev not in mesh_held:
            result.append(hold)

    # Sort by expiry (soonest first)
    result.sort(key=lambda e: float(e.get("expires") or 0))
    return result

def for_device(device: str) -> dict | None:
    """The live reservation on one device, or None.

    A reservation for two boxes holds BOTH of them, so this has to match
    on the device list, not on the single-device field.

    Controller locks are checked after the mesh's own store so the mesh's
    entries always win when both exist for the same device.
    """
    # 1) Mesh reservations (authoritative)
    for entry in active():
        if device in entry_devices(entry):
            return entry
    # 2) Controller locks (fallback — mesh didn't already hold)
    for hold in controller_locks():
        if hold["device"] == device:
            return hold
    return None

def holder(device: str, agent: str) -> bool:
    """Is *agent* the current holder of *device*?

    An empty agent name matches nothing: an unidentified caller is not the
    holder, so a reserved box stays reserved to everybody else.
    """
    if not agent:
        return False
    entry = for_device(device)
    if entry is None:
        return False
    return str(entry.get("owner") or "") == str(agent)

def reserve(devices: list[str], owner: str, ttl: int = 900,
            purpose: str = "", models: list[str] | None = None,
            starts_at: float | None = None, retry: int = 40
            ) -> tuple[dict | None, str]:
    """Reserve one or more Tiiny boxes, all or nothing.

    Returns ``(reservation, error)``. ``reservation`` is None on failure.

    All-or-nothing is the point: an agent that asked for two boxes and got
    one is worse off than an agent that got none, because it now holds half
    of what it needs and does not know it.
    """
    owner = (owner or "").strip()
    if not owner:
        return None, "a reservation needs an owner - who is asking?"
    wanted = [d for d in (devices or []) if d]
    if not wanted:
        return None, "a reservation needs at least one device"

    ttl = int(ttl or 0)
    if ttl < MIN_TTL:
        ttl = MIN_TTL
    if ttl > MAX_TTL:
        ttl = MAX_TTL

    now = _now()
    if starts_at is None:
        starts_at = now  # current behaviour: start immediately

    expires = starts_at + ttl

    for attempt in range(max(1, retry)):
        fd = None
        try:
            fd = _lock()
        except OSError:
            time.sleep(0.05)
            continue
        try:
            doc = _read()
            entries = [e for e in doc.get("reservations", []) if isinstance(e, dict)]
            live = [e for e in entries if not _expired(e)]

            # Window-based conflict: two reservations conflict only when
            # they share a device AND their windows overlap.
            # Window = (starts_at, expires).  Overlap when a.start < b.end
            # and b.start < a.end.  Touching edges do NOT overlap.
            # The holder's own reservation is extended, not rejected.
            def _windows_overlap(e1: dict, e2: dict) -> bool:
                s1 = _start(e1)
                ex1 = float(e1.get("expires") or 0)
                s2 = _start(e2)
                ex2 = float(e2.get("expires") or 0)
                return s1 < ex2 and s2 < ex1

            new_start = float(starts_at)
            conflicts = []  # (entry, owner_of_entry, device)
            my_entries = []
            for e in live:
                other_start = _start(e)
                other_expires = float(e.get("expires") or 0)
                # Must check every live reservation for device + window overlap
                e_device = e.get("device")
                for w in wanted:
                    if str(e_device) == str(w) and _windows_overlap(e,
                            { "starts_at": new_start, "expires": expires }):
                        owner_of = str(e.get("owner") or "")
                        if owner_of == owner:
                            my_entries.append(e)
                        else:
                            conflicts.append((e, owner_of, e_device))
                        break  # this e already matched w, don't re-match same e

            if conflicts:
                # Refuse: name the device, the holder, and the window
                c = conflicts[0]
                c_start = _start(c[0])
                c_expires = float(c[0].get("expires") or 0)
                # Format the window for the error message
                c_start_dt = datetime.fromtimestamp(c_start, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
                c_ex_dt = datetime.fromtimestamp(c_expires, tz=timezone.utc).strftime("%H:%M")
                return None, (
                    f"already reserved: {c[2]} by {c[1]} "
                    f"for {c_start_dt}-{c_ex_dt}"
                )

            # A controller lock is a claim too. The mesh's own store and the
            # controller's lock files are ONE reservation store (see
            # controller_locks()), so a box another agent has locked cannot
            # be reserved out from under it. Without this check the mesh
            # double-books a box that is already in use -- the exact
            # collision the reservation mechanism exists to prevent.
            for hold in controller_locks():
                if hold["device"] not in wanted:
                    continue
                hold_owner = str(hold.get("owner") or "")
                if hold_owner and _same_identity(hold_owner, owner):
                    continue          # our own lock: we may extend it
                left = int(float(hold.get("expires") or 0) - _now())
                return None, (
                    f"already locked: {hold['device']} by "
                    f"{hold_owner or 'another agent'} for {left}s"
                )

            if my_entries:
                # Extend the holder's own reservation rather than adding a
                # second one for the same box.
                for e in my_entries:
                    e["expires"] = expires
                    if purpose:
                        e["purpose"] = purpose
                    if models:
                        e["models"] = list(models)
                doc["reservations"] = entries
                _write(doc)
                return _public(my_entries[0], now), ""

            entry = {
                "id": uuid.uuid4().hex[:12],
                "device": wanted[0] if len(wanted) == 1 else wanted,
                "devices": wanted,
                "owner": owner,
                "purpose": purpose or "",
                "models": list(models or []),
                "created": now,
                "starts_at": starts_at,
                "expires": expires,
            }
            entries.append(entry)
            doc["reservations"] = entries
            _write(doc)
            return _public(entry, now), ""
        finally:
            if fd is not None:
                _unlock(fd)

    return None, "could not take the reservations lock - another agent is reserving right now"

def release(reservation_id: str, owner: str = "", force: bool = False) -> tuple[bool, str]:
    """Release a reservation early.

    Only the holder may release its own reservation, unless *force*. The
    force path exists for the operator: a crashed agent's reservation has
    a TTL, but waiting out a 20-minute TTL to unblock a box is not a good
    answer when you know the agent is gone.
    """
    reservation_id = (reservation_id or "").strip()
    if not reservation_id:
        return False, "no reservation id given"
    owner = (owner or "").strip()

    fd = None
    for attempt in range(40):
        try:
            fd = _lock()
            break
        except OSError:
            time.sleep(0.05)
    if fd is None:
        return False, "could not take the reservations lock"

    try:
        doc = _read()
        entries = [e for e in doc.get("reservations", []) if isinstance(e, dict)]
        keep = []
        found = None
        for e in entries:
            if e.get("id") == reservation_id:
                found = e
                continue
            keep.append(e)
        if found is None:
            return False, f"no reservation {reservation_id}"
        if owner and not force and str(found.get("owner") or "") != owner:
            return False, f"{reservation_id} belongs to {found.get('owner')}, not {owner}"
        doc["reservations"] = keep
        _write(doc)
        return True, f"released {reservation_id} ({found.get('device')})"
    finally:
        _unlock(fd)

def purge_expired() -> int:
    """Drop expired reservations from the file. Returns how many went."""
    fd = None
    for attempt in range(40):
        try:
            fd = _lock()
            break
        except OSError:
            time.sleep(0.05)
    if fd is None:
        return 0
    try:
        doc = _read()
        entries = [e for e in doc.get("reservations", []) if isinstance(e, dict)]
        live = [e for e in entries if not _expired(e)]
        removed = len(entries) - len(live)
        if removed:
            doc["reservations"] = live
            _write(doc)
        return removed
    finally:
        _unlock(fd)
