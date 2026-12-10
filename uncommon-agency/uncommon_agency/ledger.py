#!/usr/bin/env python3
"""The agency ledger — one month of what the mesh was asked to do.

The product's own description promises an "agency ledger: requests,
latency, spend, per-target health". This module is where that promise
is kept, and it is deliberately boring: an append-only file per day,
one JSON object per line, standard library only.

Three decisions worth stating, because each of them was a choice
against an alternative that looked better.

**Why a file per day and not one file.** A single append-only file
grows without bound and needs a compaction pass, and compaction is
where ledger bugs live: a crash mid-compaction loses the window that
matters. A file per day makes the bound structural — a month of
history is thirty-one files, and the bound is enforced by deleting
files, not by a policy that a bug can violate.

**Why JSONL and not SQLite.** SQLite would give queries and atomicity
for free. It would also add a database to a project whose entire
claim is that it has no runtime dependencies, and it would put a
lock file next to a ledger that a reader might want to `tail`. The
aggregations this needs are sums over a bounded number of lines, and
they are computed in memory anyway. If the ledger ever needs to be
queried by something other than this project, SQLite is the answer.

**Why "unattributed" is a first-class bucket and not an absence.** The
agent identity arrives as a header, and a header is optional: a curl in
a terminal, a browser test, or any OpenAI-compatible client that has
not been told about the mesh's conventions will not send one. If
unattributed traffic were simply missing from the totals, then the
totals would look complete and be wrong — the failure mode is a report
that says "friendly used 4 million tokens" when the mesh actually
served nine million. So every aggregate carries the unattributed bucket
explicitly, and it is labelled as such in the API rather than being
folded into somebody's name.

**Identity is not authentication.** The mesh key says "this is a
trusted client". It does not say who that client is. The agent name
does, and it is a claim, not a proof: anybody holding the mesh key can
claim any name. That is fine here, because the ledger is accounting,
not access control. The reservation protects a box from accidental
collisions between cooperating agents, not from an adversary.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Iterator

try:  # the flat tree imports siblings by bare name
    from . import config_paths
except ImportError:  # pragma: no cover - the package layout
    from . import config_paths  # type: ignore

#: How long the ledger keeps history. A month, because the Week tab
#: asks for a month and because a month is long enough to see a
#: pattern and short enough that the disk cost is a rounding error.
RETENTION_DAYS = 31

#: The bucket for traffic that arrived without an agent name. It is a
#: name like any other in the API, so a report cannot silently lose it.
UNATTRIBUTED = ""

_LAST_PRUNE = 0.0


def ledger_dir() -> Path:
    """Where the ledger lives.

    Beside the reservations, under the configuration home, because the
    two answer the same question from different angles: what is
    promised, and what actually happened.
    """
    return config_paths.config_home() / "ledger"


def _day_path(ts: float) -> Path:
    """The file that holds the day `ts` falls in.

    The day is the *local* day. A report that says "Tuesday" has to
    mean the reader's Tuesday, not UTC's, or it is wrong for most of
    the day.
    """
    return ledger_dir() / (time.strftime("%Y-%m-%d", time.localtime(ts)) + ".jsonl")


def _prune(now: float) -> int:
    """Delete the day files older than the retention window.

    Runs at most once a minute: a readdir on every request would be
    silly, and the bound only has to be approximate to be useful.
    """
    global _LAST_PRUNE
    if now - _LAST_PRUNE < 60:
        return 0
    _LAST_PRUNE = now
    removed = 0
    keep = time.strftime("%Y-%m-%d", time.localtime(now - RETENTION_DAYS * 86400))
    directory = ledger_dir()
    if not directory.exists():
        return 0
    for path in directory.glob("*.jsonl"):
        if path.stem < keep:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
    return removed


def record(entry: dict) -> bool:
    """Append one entry to the ledger.

    Never raises. A ledger that can take the gateway down is worse than
    a ledger that misses an entry, so every failure here is swallowed
    and reported as a False.

    The write is one ``write()`` of one line to a file opened in
    append mode. On POSIX an append-mode write is atomic with respect
    to the file offset, so two gateway threads recording at the same
    moment cannot interleave halves of each other's lines.
    """
    try:
        now = time.time()
        row = dict(entry)
        row.setdefault("ts", now)
        directory = ledger_dir()
        directory.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass
        path = _day_path(row["ts"])
        line = json.dumps(row, separators=(",", ":"), sort_keys=True) + "\n"
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(line)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        _prune(now)
        return True
    except Exception:
        return False


def entries(days: int = RETENTION_DAYS) -> Iterator[dict]:
    """Yield the entries from the last `days` days, oldest first.

    A damaged line is skipped rather than raised. A ledger with one bad
    line in it is still a ledger; a ledger that raises on read is not.
    """
    if days <= 0:
        return
    directory = ledger_dir()
    if not directory.exists():
        return
    cutoff = time.time() - days * 86400
    for path in sorted(directory.glob("*.jsonl")):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except Exception:
                        continue
                    if not isinstance(row, dict):
                        continue
                    ts = row.get("ts")
                    if isinstance(ts, (int, float)) and ts < cutoff:
                        continue
                    yield row
        except OSError:
            continue


def _empty_bucket() -> dict:
    return {"requests": 0, "counted": 0, "prompt": 0, "completion": 0, "total": 0}


def _add(bucket: dict, row: dict) -> None:
    bucket["requests"] += 1
    if row.get("counted"):
        bucket["counted"] += 1
    for field in ("prompt", "completion", "total"):
        value = row.get(field)
        if isinstance(value, (int, float)):
            bucket[field] += int(value)


#: The summary is read on every poll of the control panel, and summing a
#: month of rows on every poll is work for no benefit: the numbers do not
#: change faster than the requests do. Ten seconds is short enough that
#: a reader never sees a stale number and long enough that the panel's
#: poll does not become the load.
_SUMMARY_CACHE: dict = {}


def summarize(days: int = 7) -> dict:
    """The Week tab's shape: totals, by day, by agent, by source, by model.

    The buckets are the same shape everywhere, so the tab can render
    them with one code path. And every one of them carries the
    unattributed bucket when there is unattributed traffic, so the
    reader can see the traffic they cannot name instead of wondering
    where it went.
    """
    cached = _SUMMARY_CACHE.get(days)
    now = time.time()
    if cached and now - cached[0] < 10:
        return cached[1]

    totals = _empty_bucket()
    by_day: dict[str, dict] = {}
    by_agent: dict[str, dict] = {}
    by_source: dict[str, dict] = {}
    by_model: dict[str, dict] = {}
    by_target: dict[str, dict] = {}
    counted = 0

    reservations_seen = 0
    for row in entries(days):
        # A reservation is not a request. The ledger holds two kinds of
        # row - a request and a reservation event - and only the first
        # was served by a model. Counting both would report five
        # requests when two happened, and would file the reservations
        # under no source at all, because a reservation has no source.
        if row.get("kind") == "reservation":
            reservations_seen += 1
            continue
        counted += 1
        ts = row.get("ts")
        when = time.strftime("%Y-%m-%d", time.localtime(ts)) if isinstance(ts, (int, float)) else ""
        agent = row.get("agent")
        agent = agent if isinstance(agent, str) else UNATTRIBUTED
        source = row.get("source")
        source = source if isinstance(source, str) and source else "unknown"
        model = row.get("model")
        model = model if isinstance(model, str) and model else "unknown"
        target = row.get("target")
        target = target if isinstance(target, str) and target else "unknown"

        _add(totals, row)
        _add(by_day.setdefault(when, _empty_bucket()), row)
        _add(by_agent.setdefault(agent, _empty_bucket()), row)
        _add(by_source.setdefault(source, _empty_bucket()), row)
        _add(by_model.setdefault(model, _empty_bucket()), row)
        _add(by_target.setdefault(target, _empty_bucket()), row)

    def _named(buckets: dict) -> list[dict]:
        rows = []
        for name, bucket in buckets.items():
            row = dict(bucket)
            row["name"] = name if name != UNATTRIBUTED else "unattributed"
            row["attributed"] = name != UNATTRIBUTED
            rows.append(row)
        rows.sort(key=lambda r: (-r["total"], r["name"]))
        return rows

    summary = {
        "days": days,
        "entries": counted + reservations_seen,
        "requests": counted,
        "reservation_events": reservations_seen,
        "reservations": reservations(days),
        "totals": totals,
        "by_day": [{"date": when, **bucket} for when, bucket in sorted(by_day.items())],
        "by_agent": _named(by_agent),
        "by_source": _named(by_source),
        "by_model": _named(by_model),
        "by_target": _named(by_target),
    }
    _SUMMARY_CACHE[days] = (now, summary)
    return summary


def record_reservation(entry: dict, event: str, agent: str = "",
                       devices: list | None = None, purpose: str = "",
                       reservation_id: str = "", starts_at: float = 0.0,
                       expires_at: float = 0.0) -> bool:
    """Record a reservation window opening or closing.

    The reservation store keeps the CURRENT state — who holds what right
    now — and nothing about what used to be true. A month of history
    needs the windows themselves, and this is where they are written.

    It is deliberately written from the gateway rather than from inside
    the reservations module, because the reservations module is another
    agent's surface: a window is an event that happened to the fleet,
    and the fleet's ledger is the gateway's business. Two agents editing
    one module is how a merge conflict turns into a lost afternoon.
    """
    return record({
        "kind": "reservation",
        "event": event,
        "agent": agent,
        "devices": list(devices or []),
        "purpose": purpose,
        "reservation_id": reservation_id,
        "starts_at": starts_at,
        "expires_at": expires_at,
    })


def reservations(days: int = RETENTION_DAYS) -> list[dict]:
    """The reservation windows of the last `days` days.

    A window is an acquisition and, possibly, a release. A window whose
    TTL ran out is closed by its expiry, not by an event — nobody
    releases a window that simply elapsed, so a window with no release
    is closed at the time it was due to end. That is the honest reading:
    the mesh stops honouring a hold when it expires, whether or not
    anybody said so.
    """
    acquired: dict[str, dict] = {}
    released: dict[str, float] = {}
    for row in entries(days):
        if row.get("kind") != "reservation":
            continue
        rid = str(row.get("reservation_id") or "")
        if not rid:
            continue
        event = row.get("event")
        if event == "acquired":
            acquired[rid] = row
        elif event == "released":
            ts = row.get("ts")
            if isinstance(ts, (int, float)):
                released[rid] = min(released.get(rid, ts), ts)
    now = time.time()
    windows = []
    for rid, row in acquired.items():
        ts = row.get("ts")
        start = ts if isinstance(ts, (int, float)) else now
        expires = row.get("expires_at")
        if not isinstance(expires, (int, float)) or expires <= 0:
            expires = start
        end = released.get(rid, expires)
        windows.append({
            "id": rid,
            "agent": row.get("agent") or UNATTRIBUTED,
            "devices": list(row.get("devices") or []),
            "purpose": row.get("purpose") or "",
            "start": start,
            "end": end,
            "released": rid in released,
            "open": rid not in released and end > now,
        })
    windows.sort(key=lambda w: w["start"])
    return windows
