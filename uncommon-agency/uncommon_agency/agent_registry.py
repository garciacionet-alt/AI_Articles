"""Registry of agents that attach to Uncommon Agency, and their per-agent keys.

The gateway takes a self-asserted ``X-Tiiny-Agent`` header and trusts it.
Any client can claim any name. This registry replaces that trust with an
issued credential: the gateway issues a per-agent key, the agent presents
it with every request, and the store verifies it.

A key hashed at rest means the store cannot be replayed — it holds a
fingerprint, never the key. A key with independent scopes means an agent
granted ``route`` cannot read the ledger, and an agent with ``read`` cannot
send model requests through the gateway. Nothing implies anything else.

The store is a JSON file resolved through the sibling ``config_paths``
module — a hardcoded path is a single point of failure, and the gateway
already learned that the hard way. The audit is an append-only file, one
JSON object per line, because a log that can be rewritten is not a log.

This module is standard library only, like the rest of the mesh.
"""

from __future__ import annotations

import json
import os
import secrets
import tempfile
import threading
import time
import hashlib
from pathlib import Path

from . import config_paths

#: The scopes an agent key may hold. Each is independent — ``route``
#: does not imply ``read``, ``read`` does not imply ``reserve``,
#: nothing implies ``admin``, and ``panel`` governs browser control panel
#: mutations (/mesh/config/keep_resident, /mesh/config/auto_restore,
#: /mesh/manifest/overrides). A browser credential for panel operation
#: requires both ``read`` and ``panel`` (read for panel reads/status,
#: panel for mutations).
#:
#: ``schedule`` is the PLACEMENT scope: it is what ``intent.INTENT_SCOPE``
#: checks before the mesh will honour an ``X-UA-Intent`` header and pick a
#: candidate for a job. It is deliberately NOT implied by ``reserve`` --
#: holding a box is not the same permission as choosing where work runs.
#: Before it was added here it could not be issued at all, so the intent
#: path was dead code: the gateway asked for a scope no identity could
#: ever hold, and every intent was silently downgraded to a hard pin.
SCOPES = ("route", "read", "reserve", "admin", "panel", "schedule")


class StoreCorrupt(Exception):
    """The registry could not be read, and must not be guessed at.

    This exists because of the way a corrupt store used to fail. A store
    that could not be parsed was read as a store with no agents in it —
    and a store with no agents in it means every key is unknown, which
    means every agent is refused, everywhere, at once, with a message
    that says "unauthorised" and nothing about the file that is actually
    broken.

    A broken store is not a set of missing agents. It is a different
    thing, and it says so.
    """


#: The store is read-modify-written by every request that arrives, and
#: the gateway serves those on more than one thread. Without a lock,
#: two of them read the same store, changed different rows of it, and
#: wrote it back — and one of those two changes was lost every time.
_STORE_LOCK = threading.Lock()


def agent_keys_path() -> Path:
    """Where the agent keys live."""
    return config_paths.path("agent_keys.json")


def agent_audit_path() -> Path:
    """Where the agent audit is written."""
    return config_paths.path("agent_audit.jsonl")


# ---------------------------------------------------------------------------
# the store


def load() -> dict:
    """The agent registry, read now.

    Read at call time rather than cached: a key revoked a second ago
    must stop working a second ago, and a cache is how that fails
    quietly.

    A file that cannot be parsed is a broken store, and it raises
    rather than reading as an empty one. The difference matters: an
    empty store refuses every agent in the mesh, and says "unauthorised"
    while doing it, which sends whoever is looking for the fault in
    the wrong direction entirely.
    """
    path = agent_keys_path()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"agents": []}
    except OSError:
        return {"agents": []}
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise StoreCorrupt(
            "%s cannot be parsed: %s" % (path, exc)) from exc
    if not isinstance(data, dict):
        raise StoreCorrupt("%s is not an agent registry" % path)
    if not isinstance(data.get("agents"), list):
        raise StoreCorrupt("%s has no agents list" % path)
    return data


def save(data: dict) -> None:
    """Write the registry back, with the file's own permissions.

    The temporary file has a name of its own rather than a fixed one.
    The gateway answers requests on more than one thread, and two of
    them writing the same temporary path at the same time produce a
    file that is neither one's — a store with two documents in it, which
    reads as corrupt, which reads as empty, which refuses every agent in
    the mesh. That is not a theoretical sequence: it happened, and it
    is why this takes a name from the operating system.

    The write is flushed to disk before the rename, so a crash leaves
    either the old store or the new one, and never half of each.
    """
    path = agent_keys_path()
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


# ---------------------------------------------------------------------------
# the key


def fingerprint(key: str) -> str:
    """The identifier a key is known by in the store and the audit.

    Sixteen hex characters of SHA-256 over the key. Enough to recognise
    a key in a log without putting the key in the log.
    """
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# the public API


def issue(agent_id: str, owner: str = "",
          scopes=("route", "read"), model_preferences=None,
          display_name: str = "", metadata: dict | None = None) -> dict:
    """Issue a key to an agent.

    The key is shown once and never stored in the clear: what is kept
    is its SHA-256 fingerprint, and the check hashes what arrives and
    compares. A store of plaintext keys is a store of credentials, and
    this file is a configuration directory, not a vault.
    """
    agent_id = str(agent_id).strip()
    if not agent_id:
        raise ValueError("an agent needs a name")
    scopes = tuple(s for s in scopes if s in SCOPES)
    if not scopes:
        raise ValueError("a key needs at least one scope: %s" % ", ".join(SCOPES))
    plain = secrets.token_urlsafe(32)
    with _STORE_LOCK:
        data = load()
        for row in data["agents"]:
            if row.get("id") == agent_id and not row.get("revoked"):
                raise ValueError(
                    "%s already holds a key; revoke it before issuing another"
                    % agent_id)
        row = {
            "id": agent_id,
            "display_name": str(display_name or agent_id),
            "key": None,  # never stored
            "fingerprint": fingerprint(plain),
            "owner": str(owner or ""),
            "created": time.time(),
            "last_seen": None,
            "revoked": False,
            "revoked_at": None,
            "scopes": list(scopes),
            "model_preferences": list(model_preferences) if model_preferences else [],
            # What this agent IS, in the operator's terms: a cron job's id
            # and name, so the ledger can name the job without guessing
            # from a string.
            "metadata": dict(metadata) if metadata else {},
            "usage": [],
        }
        data["agents"].append(row)
        save(data)
    return {"id": agent_id, "display_name": row["display_name"],
            "key": plain, "scopes": list(scopes),
            "metadata": dict(row["metadata"]),
            "fingerprint": row["fingerprint"]}


def resolve_agent(presented_key: str = "", asserted_name: str = "") -> dict:
    """Resolve a request to a registered agent, or to unattributed.

    A presented key that verifies wins. A self-asserted ``X-Tiiny-Agent``
    name with no key (or a bad key) is ``"unattributed"`` — never the
    asserted name — because trusting the header is what this registry
    replaces. No key and no name is also unattributed.
    """
    if presented_key:
        who = verify(presented_key)
        if who["agent"]:
            return {"agent": who["agent"], "scopes": who["scopes"],
                    "metadata": who.get("metadata") or {},
                    "registered": True}
    return {"agent": "unattributed", "scopes": [], "metadata": {},
            "registered": False}


def verify(key: str) -> dict:
    """What a presented key is, and what it may do.

    Returns ``{"agent": str, "scopes": [...]}``. A key that is in no
    store is the agent's business, and this says so rather than
    guessing.
    """
    digest = fingerprint(key)
    with _STORE_LOCK:
        data = load()
        for row in data["agents"]:
            if row.get("revoked"):
                continue
            if not secrets.compare_digest(str(row.get("fingerprint", "")), digest):
                continue
            row["last_seen"] = time.time()
            save(data)
            return {"agent": row.get("id") or "?",
                    "scopes": list(row.get("scopes") or []),
                    "metadata": dict(row.get("metadata") or {})}
    return {"agent": "", "scopes": []}


def metadata_for(agent_id: str) -> dict:
    """What an agent is, with the agent-id fallback.

    The contract with the ledger: a scheduled job is identified by the
    agent id ``cron:<job-id>`` and carries ``{kind: "cron", job_id,
    job_name}`` in its metadata. The ledger lifts the job id and the job
    name from the metadata; when there is no metadata - a row that
    predates it - it falls back to parsing the agent id, so the job is
    still named instead of coming out as "unattributed".

    Returns ``{"kind", "job_id", "job_name"}`` with whatever could be
    determined. Never raises: an unknown agent is an empty answer.
    """
    meta: dict = {}
    try:
        with _STORE_LOCK:
            data = load()
            for row in data.get("agents", []):
                if row.get("id") == agent_id and not row.get("revoked"):
                    meta = dict(row.get("metadata") or {})
                    break
    except Exception:
        meta = {}
    kind = str(meta.get("kind") or "")
    job_id = str(meta.get("job_id") or "")
    job_name = str(meta.get("job_name") or "")
    if not job_id and agent_id.startswith("cron:"):
        job_id = agent_id.split(":", 1)[1]
        kind = kind or "cron"
    if not kind and job_id:
        kind = "cron"
    return {"kind": kind, "job_id": job_id, "job_name": job_name,
            "agent_id": agent_id}


def revoke(agent_id: str) -> dict:
    """Revoke an agent's key. It stops working on the next request."""
    with _STORE_LOCK:
        data = load()
        for row in data["agents"]:
            if row.get("id") == agent_id and not row.get("revoked"):
                row["revoked"] = True
                row["revoked_at"] = time.time()
                save(data)
                return {"id": agent_id, "revoked": True}
    return {"id": agent_id, "revoked": False,
            "error": "no live key for that agent"}


def check_scope(agent_id: str, scope: str) -> bool:
    """Does this agent have this scope?

    Returns False rather than raising when the agent does not exist:
    an unknown agent has no scopes, and "no" is the safe answer.
    """
    with _STORE_LOCK:
        data = load()
        for row in data["agents"]:
            if row.get("id") == agent_id and not row.get("revoked"):
                return scope in (row.get("scopes") or [])
    return False


def agents() -> list:
    """Every agent in the store, live or revoked."""
    return load()["agents"]


def record_usage(agent_id: str, model: str,
                 prompt_tokens: int = 0, completion_tokens: int = 0,
                 total_tokens: int = 0, counted: bool = True) -> dict:
    """Record usage for an agent, attributed by model.

    The ledger records all traffic; this attributes it to a registered
    agent so the Week History tab can show spend per agent, per model.
    The caller is responsible for calling this only after verification.

    The entry is written into the store's per-agent usage list, which
    the Week History tab can read directly rather than re-aggregating
    the ledger — because the ledger has no agent_id column, and
    reconstructing attribution from a self-asserted header is trusting
    the same thing we are replacing.
    """
    agent_id = str(agent_id).strip()
    entry = {
        "ts": time.time(),
        "model": str(model),
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "counted": counted,
    }
    with _STORE_LOCK:
        data = load()
        for row in data["agents"]:
            if row.get("id") == agent_id:
                row["usage"].append(entry)
                save(data)
                return entry
    return entry  # agent not found — record anyway, someone will notice


def get_usage(agent_id: str) -> list:
    """Usage history for this agent, in chronological order."""
    with _STORE_LOCK:
        data = load()
        for row in data["agents"]:
            if row.get("id") == agent_id:
                return list(row.get("usage") or [])
    return []


def any_agent() -> bool:
    """Is there any agent in this registry at all?

    A registry with no agent — no agent key — is an ordinary thing to
    be on loopback: a local install with no registry is an ordinary
    thing to be. On LAN, an agent must be registered and present a
    key. The difference is in how the caller uses this result, not
    in what it means.
    """
    return any(not row.get("revoked") for row in load()["agents"])


# ---------------------------------------------------------------------------
# the audit


def audit(event: str, agent: str, scope: str = "",
          allowed: bool = True, detail: str = "") -> None:
    """Record one authorisation decision.

    Append-only, one JSON object per line, because the question it
    answers is "what happened, and when" — and a log that can be
    rewritten is not one.
    """
    row = {
        "at": time.time(),
        "event": event,
        "agent": agent or "",
        "scope": scope or "",
        "allowed": bool(allowed),
        "detail": detail or "",
    }
    try:
        where = agent_audit_path()
        where.parent.mkdir(parents=True, exist_ok=True)
        with where.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")
    except OSError:
        pass  # an audit that cannot be written must not stop the service


def audit_tail(limit: int = 50) -> list:
    """The last decisions in the audit, newest last."""
    try:
        lines = agent_audit_path().read_text(encoding="utf-8").splitlines()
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
        prog="agent_registry",
        description="Issue, list and revoke the agent and panel keys Uncommon Agency uses.")
    sub = ap.add_subparsers(dest="command", required=True)

    p_issue = sub.add_parser("issue", help="issue a key to an agent or panel credential")
    p_issue.add_argument("agent", help="the agent's id")
    p_issue.add_argument("--owner", default="", help="the agent's owner")
    p_issue.add_argument("--display-name", default="",
                         help="display name; defaults to the agent id")
    p_issue.add_argument("--scope", action="append", default=[],
                         choices=list(SCOPES),
                         help="a scope to grant; repeatable. Required - "
                              "there is no default, because defaulting "
                              "to every scope once issued admin to a "
                              "caller who asked for nothing.")
    p_issue.add_argument("--model-pref", action="append", default=[],
                         help="a preferred model; repeatable")

    p_revoke = sub.add_parser("revoke", help="revoke an agent's key")
    p_revoke.add_argument("agent", help="the agent's id")

    sub.add_parser("list", help="list the agents and their keys")

    p_audit = sub.add_parser("audit", help="show the last decisions")
    p_audit.add_argument("--limit", type=int, default=25)

    args = ap.parse_args(argv)

    if args.command == "issue":
        if not args.scope:
            print("refused: --scope is required (one of %s, repeatable). "
                  "There is no default; a caller asking for nothing gets "
                  "nothing, not every scope." % ", ".join(SCOPES))
            return 2
        scopes = args.scope
        row = issue(args.agent, args.owner, scopes, args.model_pref,
                    display_name=args.display_name)
        print("issued to %s: %s" % (row["id"], ", ".join(row["scopes"])))
        print("  key: %s" % row["key"])
        print("  fingerprint: %s" % fingerprint(row["key"]))
        print("  give the key to that agent; it is not stored in the clear.")
        return 0

    if args.command == "revoke":
        row = revoke(args.agent)
        if row.get("error"):
            print(row["error"])
            return 1
        print("revoked %s" % row["id"])
        return 0

    if args.command == "list":
        rows = agents()
        if not rows:
            print("no agent keys have been issued")
            return 0
        for row in rows:
            state = "REVOKED" if row.get("revoked") else "live"
            print("  %-16s %-9s %s  %s" % (
                row.get("id"), state,
                ",".join(row.get("scopes") or []),
                row.get("fingerprint", "")))
        return 0

    if args.command == "audit":
        for row in audit_tail(args.limit):
            print("  %s  %-22s %-16s %-6s %s" % (
                time.strftime("%H:%M:%S", time.localtime(row.get("at", 0))),
                row.get("event", ""), row.get("agent", ""),
                "allow" if row.get("allowed") else "DENY",
                row.get("detail", "")))
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
