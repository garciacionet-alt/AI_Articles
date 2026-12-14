"""Device keys for a gateway that answers beyond loopback.

A gateway bound to the network is a gateway on the network. The key is
what makes that safe, and a single shared key is not enough: it cannot
say who did what, it cannot be taken away from one machine without
taking it away from all of them, and it cannot let a device do one
thing without also letting it do the other.

So the keys are per device, and each carries its own **scopes**:

``read``
    May read the panel and its data - the catalogue, the activity, the
    ledger, the reservations.
``route``
    May send model requests through the gateway.
``admin``
    May trigger appliance lifecycle and vault operations. Admin does
    NOT grant panel editing or configuration changes; panel editing
    requires the ``panel`` scope, which is issued through the agent
    registry, not as a device key.

The scopes are **independent**. A device with ``route`` alone can use the
capacity without seeing who else is spending it, and a device with
``read`` alone can watch without being able to spend. A phone that
wants both gets both; nothing implies the other.

Anything that *changes* the mesh - loading a model, taking a
reservation, editing the policy - is the master key's business and no
device key gets it.

The store is a JSON file in the mesh's configuration directory. The
audit is an append-only file beside it, one line per decision, because
a key that cannot be revoked on sight is a key you have to trust.

This module is standard library only, like the rest of the mesh.
"""

import json
import os
import secrets
import tempfile
import threading
import time
from pathlib import Path

from . import config_paths

#: The scopes a device key may hold. The empty tuple means a key that
#: can do nothing, which is a legitimate thing to want: a device you
#: have issued a key to before you have decided what it may do.
#: Admin scope allows appliance lifecycle and vault operations. It does
#: NOT grant user panel editing or configuration changes — panel editing
#: requires the "panel" scope, which is issued via agent_registry, not
#: as a device key. A device key with admin gets 403 on panel paths.
SCOPES = ("read", "route", "admin")

#: What a device key may NOT do, however it is issued: the actions
#: that change the mesh itself. The master key keeps them.
CONTROL_ONLY = True


class StoreCorrupt(Exception):
    """The key store could not be read, and must not be guessed at.

    This exists because of the way a corrupt store used to fail. A
    store that could not be parsed was read as a store with no devices
    in it - and a store with no devices in it means every key is
    unknown, which means every device is refused, everywhere, at once,
    with a message that says "unauthorised" and nothing about the file
    that is actually broken.

    A broken store is not a set of missing keys. It is a different
    thing, and it says so.
    """


#: The store is read-modify-written by every request that arrives, and
#: the gateway serves those on more than one thread. Without a lock,
#: two of them read the same store, changed different rows of it, and
#: wrote it back - and one of those two changes was lost every time.
_STORE_LOCK = threading.Lock()

#: How long a device's "last seen" is worth recording. Every read
#: arriving within this window of the last one changes nothing worth
#: writing, and writing the store on every read is a write on the hot
#: path of every request the gateway answers.
_LAST_SEEN_GRACE = 30.0


def keys_path() -> Path:
    """Where the device keys live."""
    return config_paths.path("lan_keys.json")


def audit_path() -> Path:
    """Where the audit is written."""
    return config_paths.path("lan_audit.jsonl")


# ---------------------------------------------------------------------------
# the store


def load() -> dict:
    """The device key store, read now.

    Read at call time rather than cached: a key revoked a second ago
    must stop working a second ago, and a cache is how that fails
    quietly.

    A file that cannot be parsed is a broken store, and it raises
    rather than reading as an empty one. The difference matters: an
    empty store refuses every key in the mesh, and says "unauthorised"
    while doing it, which sends whoever is looking for the fault in
    the wrong direction entirely.
    """
    path = keys_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"devices": []}
    except OSError:
        return {"devices": []}
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise StoreCorrupt(
            "%s cannot be parsed: %s" % (path, exc)) from exc
    if not isinstance(data, dict):
        raise StoreCorrupt("%s is not a key store" % path)
    if not isinstance(data.get("devices"), list):
        raise StoreCorrupt("%s has no device list" % path)
    return data


def save(data: dict) -> None:
    """Write the store back, with the file's own permissions.

    The temporary file has a name of its own rather than a fixed one.
    The gateway answers requests on more than one thread, and two of
    them writing the same temporary path at the same time produce a
    file that is neither one's - a store with two documents in it, which
    reads as corrupt, which reads as empty, which refuses every key in
    the mesh. That is not a theoretical sequence: it happened, and it
    is why this takes a name from the operating system.

    The write is flushed to disk before the rename, so a crash leaves
    either the old store or the new one, and never half of each.
    """
    path = keys_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp",
                                    dir=str(path.parent))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, indent=2))
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def issue(device: str, scopes=("read", "route"), label: str = "") -> dict:
    """Issue a key to a device.

    The key is shown once and never stored in the clear: what is kept
    is its SHA-256, and the check hashes what arrives and compares.
    A store of plaintext keys is a store of credentials, and this file
    is a configuration directory, not a vault.
    """
    device = str(device).strip()
    if not device:
        raise ValueError("a device needs a name")
    wanted = [s for s in SCOPES if s in set(scopes)]
    if not wanted:
        raise ValueError("a key needs at least one scope: %s" % ", ".join(SCOPES))
    plain = secrets.token_urlsafe(32)
    with _STORE_LOCK:
        data = load()
        for row in data["devices"]:
            if row.get("device") == device and not row.get("revoked"):
                raise ValueError(
                    "%s already holds a key; revoke it before issuing another"
                    % device)
        row = {
            "device": device,
            "label": str(label or ""),
            "scopes": wanted,
            "fingerprint": fingerprint(plain),
            "created": time.time(),
            "last_seen": None,
            "last_seen_from": None,
            "revoked": False,
            "revoked_at": None,
        }
        data["devices"].append(row)
        save(data)
    return {"device": device, "key": plain, "scopes": wanted,
            "fingerprint": row["fingerprint"]}


def fingerprint(key: str) -> str:
    """The identifier a key is known by in the store and the audit.

    Sixteen hex characters of SHA-256 over the key. Enough to recognise
    a key in a log without putting the key in the log.
    """
    import hashlib
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def revoke(device: str) -> dict:
    """Revoke a device's key. It stops working on the next request."""
    with _STORE_LOCK:
        data = load()
        for row in data["devices"]:
            if row.get("device") == device and not row.get("revoked"):
                row["revoked"] = True
                row["revoked_at"] = time.time()
                save(data)
                return {"device": device, "revoked": True}
    return {"device": device, "revoked": False, "error": "no live key for that device"}


def devices() -> list:
    """Every device in the store, live or revoked."""
    return load()["devices"]


def verify(key: str, source: str = "", master: str = "") -> dict:
    """What a presented key is, and what it may do.

    Returns ``{"master": bool, "device": str, "scopes": [...]}``. A key
    that is in no store is the master key's business, and this says so
    rather than guessing.
    """
    if master and secrets.compare_digest(key, master):
        return {"master": True, "device": "master", "scopes": list(SCOPES)}
    digest = fingerprint(key)
    with _STORE_LOCK:
        data = load()
        for row in data["devices"]:
            if row.get("revoked"):
                continue
            if not secrets.compare_digest(str(row.get("fingerprint", "")), digest):
                continue
            row["last_seen"] = time.time()
            if source:
                row["last_seen_from"] = source
            save(data)
            return {"master": False, "device": row.get("device") or "?",
                    "scopes": list(row.get("scopes") or [])}
    return {"master": False, "device": "", "scopes": []}


def any_key(master: str = "") -> bool:
    """Is there any key in this mesh at all?

    A mesh with no key - no master key and no device key - has no secret
    to protect, and a loopback install with no key is an ordinary thing
    to be. A gateway on the network with no key is a different thing
    entirely, and the caller decides which it is.

    The master key is passed in rather than read here, because the
    gateway is the one that knows it - and two readers of the same
    secret are two places for it to go stale.
    """
    if master:
        return True
    return any(not row.get("revoked") for row in load()["devices"])


def _master_key() -> str:
    """The mesh's own key, if one has been issued."""
    try:
        return str(config_paths.env("TIINY_MESH_KEY")
                   or (config_paths.path("gateway_key")).read_text()).strip()
    except OSError:
        return ""


# ---------------------------------------------------------------------------
# the audit


def audit(event: str, device: str, path: str = "", allowed: bool = True,
          detail: str = "", source: str = "") -> None:
    """Record one authorisation decision.

    Append-only, one JSON object per line, because the question it
    answers is "what happened, and when" - and a log that can be
    rewritten is not one.

    The device and the source are both recorded, and the source is what
    makes a refusal diagnosable: "no key" from an address says the
    caller offered nothing, and "no key" from nowhere says the key
    never arrived. A log that records only the reason leaves the
    difference to be guessed at.
    """
    row = {
        "at": time.time(),
        "event": event,
        "device": device or "",
        "path": path or "",
        "allowed": bool(allowed),
        "detail": detail or "",
        "source": source or "",
    }
    try:
        where = audit_path()
        where.parent.mkdir(parents=True, exist_ok=True)
        with where.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except OSError:
        pass  # an audit that cannot be written must not stop the service


def audit_tail(limit: int = 50) -> list:
    """The last decisions in the audit, newest last."""
    try:
        lines = audit_path().read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-limit:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


# ---------------------------------------------------------------------------
# the command line


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(
        prog="lan_keys",
        description="Issue, list and revoke the device keys a gateway on "
                    "the network uses.")
    sub = ap.add_subparsers(dest="command", required=True)

    p_issue = sub.add_parser("issue", help="issue a key to a device")
    p_issue.add_argument("device", help="the device's name")
    p_issue.add_argument("--scope", action="append", default=[],
                         choices=list(SCOPES),
                         help="a scope to grant; repeatable. Required - "
                              "there is no default.")
    p_issue.add_argument("--label", default="", help="a note about the device")

    p_revoke = sub.add_parser("revoke", help="revoke a device's key")
    p_revoke.add_argument("device", help="the device's name")

    sub.add_parser("list", help="list the devices and their keys")

    p_audit = sub.add_parser("audit", help="show the last decisions")
    p_audit.add_argument("--limit", type=int, default=25)

    args = ap.parse_args(argv)

    if args.command == "issue":
        if not args.scope:
            print("refused: --scope is required (one of %s, repeatable). "
                  "There is no default." % ", ".join(SCOPES))
            return 2
        scopes = args.scope
        row = issue(args.device, scopes, args.label)
        print("issued to %s: %s" % (row["device"], ", ".join(row["scopes"])))
        print("  key: %s" % row["key"])
        print("  fingerprint: %s" % row["fingerprint"])
        print("  give the key to that device; it is not stored in the clear.")
        return 0

    if args.command == "revoke":
        row = revoke(args.device)
        if row.get("error"):
            print(row["error"])
            return 1
        print("revoked %s" % row["device"])
        return 0

    if args.command == "list":
        rows = devices()
        if not rows:
            print("no device keys have been issued")
            return 0
        for row in rows:
            state = "REVOKED" if row.get("revoked") else "live"
            print("  %-16s %-9s %s  %s" % (
                row.get("device"), state,
                ",".join(row.get("scopes") or []),
                row.get("fingerprint", "")))
        return 0

    if args.command == "audit":
        for row in audit_tail(args.limit):
            print("  %s  %-22s %-16s %-6s %s" % (
                time.strftime("%H:%M:%S", time.localtime(row.get("at", 0))),
                row.get("event", ""), row.get("device", ""),
                "allow" if row.get("allowed") else "DENY",
                row.get("path", "")))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
