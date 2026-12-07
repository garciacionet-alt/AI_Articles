"""Catalogue what is already in an appliance's vault (decision D7).

The mesh ships with an **empty registry**. That is deliberate: the
published solution must not assume that every user wants the same corpus
or the same use case. But an appliance's vault is rarely empty when the
mesh arrives. It holds whatever was there before — including the
TiinyOS chat agent's own memories, which grow every time somebody talks
to it.

So the mesh **catalogues** what it finds. A catalogue is not a
takeover: this module reads an appliance's inventory and writes a
registry record for each source it discovers. It never deletes, never
evicts, and never claims anything on the operator's behalf.

Two rules govern everything here.

**Catalogue what is there; do not take it.** Every discovered source is
written as ``by="observed"`` and unmanaged. Provenance says the mesh
did not write it. Custody says nobody has claimed it. Both are true at
catalogue time, and both are the safe answer.

**A candidate is not a claim.** A source that *looks* like corpus data
is catalogued as a candidate and presented to the operator with an
offer to adopt it. Adopting is a separate, explicit act (see
:func:`vault_sources.claim_source`).


The classification signal
--------------------------

The appliance reports ``source_type`` on every source, and the obvious
reading of it is wrong. Measured on ``tiiny-a``:

=========================  ======  =====================================
``source_type``            count   what it actually is
=========================  ======  =====================================
``dialogue``                   208  the OSV/PYSEC **corpus** — bulk
                                    content that arrived without a name
``file``                        31  the OWASP cheat sheets — real
                                    documents with names and paths
``conversation_day``            21  the chat agent's own journal
=========================  ======  =====================================

``dialogue`` sounds like conversation and is actually the bulk corpus,
so ``source_type`` does **not** separate corpus data from memory data.
The signal that does is **shape**:

* a source with a **filename** was placed there as a file;
* a source with **no filename** arrived as bulk content;
* a ``conversation_day`` source is named after its day and is the
  appliance's own memory.

The rules, in order:

1. A source the **registry already knows** is left alone. The catalogue
   never overwrites what the mesh already recorded.
2. A source with **no filename** is **bulk content**: ``uncategorized``,
   ``observed``, unmanaged. The catalogue does not guess that bulk
   content is a corpus.
3. A source with a **filename** is a **corpus candidate**: ``corpus``,
   ``observed``, unmanaged, and surfaced to the operator with an offer
   to adopt it.
4. A ``conversation_day`` source is the **appliance's memory**:
   ``uncategorized``, ``observed``, unmanaged — always, whatever else it
   looks like.

A dated document is treated as corpus data; a document named after a
single day is treated as a journal entry. Those are the same shape, and
the second reading is the more cautious one.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

#: The category a catalogued source can carry. ``corpus`` means it looks
#: like a document somebody placed deliberately; ``uncategorized`` means
#: the catalog has seen it and not classified it.
CATEGORY_CORPUS = "corpus"
CATEGORY_UNCATEGORIZED = "uncategorized"

#: A conversation-day source is named after the day it covers. That shape
#: is a journal, not a corpus, even though it also has a filename.
_DAY_NAME_LENGTH = 10  # "2026-12-04"


class CatalogError(Exception):
    """Something went wrong reading an appliance's inventory."""


def _looks_like_a_day(filename: str) -> bool:
    """Is this filename a bare date, the way a chat journal is named?

    ``2026-12-04.txt`` is a journal entry. ``2026-12-04-article-016.md``
    is a document. The extension is ignored: what matters is whether
    the name is *only* a day.
    """
    stem = filename.split(".")[0]
    if len(stem) != _DAY_NAME_LENGTH:
        return False
    parts = stem.split("-")
    if len(parts) != 3:
        return False
    try:
        year, month, day = (int(part) for part in parts)
    except ValueError:
        return False
    if not (2000 <= year <= 2999 and 1 <= month <= 12 and 1 <= day <= 31):
        return False
    return True


def classify(source: dict) -> str:
    """Return the category for one appliance source record.

    The category is one of :data:`CATEGORY_CORPUS` or
    :data:`CATEGORY_UNCATEGORIZED`. The function is pure — it reads the
    record and decides, and decides the same way every time. That
    matters because a catalogue the operator cannot predict is not one
    they can trust.
    """
    source = source or {}
    source_type = str(source.get("source_type") or "").strip()
    filename = str(source.get("filename") or "").strip()

    # A day-named source is the appliance's own journal, whatever else
    # it may look like. Checked before the filename test, because a chat
    # journal is a file too.
    if source_type == "conversation_day" or _looks_like_a_day(filename):
        return CATEGORY_UNCATEGORIZED

    # No name means bulk content. It may well be a corpus — but the
    # catalogue does not guess, so it stays uncategorized and the
    # operator can adopt it later if they recognise it.
    if not filename:
        return CATEGORY_UNCATEGORIZED

    return CATEGORY_CORPUS


def is_candidate(source: dict) -> bool:
    """Is this source one the operator should be offered?

    Only corpus-shaped sources are offered. Everything else is
    catalogued and left alone — the appliance's own memory is not the
    operator's to adopt, and bulk content is not identifiable enough to
    offer honestly.
    """
    return classify(source) == CATEGORY_CORPUS


def catalog_record(source: dict, box_id: str, corpus: str = "",
                   subject: str = "") -> dict:
    """Build the registry record for one discovered source.

    The record is always ``by="observed"`` and never managed. A
    catalogue describes; it does not take custody.
    """
    source = source or {}
    category = classify(source)
    filename = str(source.get("filename") or "").strip()
    return {
        "subject": subject or "",
        "corpus": corpus or "",
        "box_id": box_id or "",
        "source_id": str(source.get("source_id") or ""),
        "filename": filename,
        "title": "",
        "publisher": "",
        "source_url": "",
        "published_at": "",
        "captured_at": str(source.get("created_at") or ""),
        "sha256": "",
        "bytes": int(source.get("size_bytes") or 0),
        "chunk_count": int(source.get("chunk_count") or 0),
        "ingested_at": "",
        # Provenance: the mesh did not write this.
        "by": "observed",
        "state": "indexed",
        "expires_at": "",
        "last_checked_at": "",
        # Custody: nobody has claimed it.
        "managed": "",
        "claimed_by": "",
        "claimed_at": "",
        "category": category,
    }


def fetch_sources(base_url: str, auth_key: str, timeout: int = 60,
                  limit: int = 500) -> list[dict]:
    """Read every source on an appliance.

    ``base_url`` is the appliance's reachable HTTP root (port 80 in
    practice — the KB service itself is loopback-only, and the bridge
    exposes it). ``auth_key`` is that appliance's own bearer; each box
    carries its own, and the caller reads it at call time.

    The endpoint pages, and the total is authoritative, so this walks
    the pages rather than reading one and calling it the inventory.
    """
    if not base_url:
        raise CatalogError("no base URL was given for the appliance")
    root = base_url.rstrip("/")
    items: list[dict] = []
    offset = 0
    total = None
    while True:
        url = f"{root}/kb/sources?limit={int(limit)}&offset={int(offset)}"
        payload = _get_json(url, auth_key, timeout)
        page = payload.get("items") or []
        if total is None:
            total = payload.get("total")
        if not page:
            break
        items.extend(page)
        offset += len(page)
        if total is not None and offset >= int(total):
            break
        if len(page) < limit:
            break
    return items


def source_id_index(base_url: str, auth_key: str, timeout: int = 60,
                    limit: int = 500) -> dict:
    """Every source id on an appliance, keyed by id.

    ``/kb/add-batch`` appends and never answers 409 for a source that is
    already there, so a repeated load duplicates every chunk instead of
    being refused. The refusal has to come from somewhere else, and this
    is it: the ids already on the appliance, read once before a load
    starts.

    The reading is a full paginated walk of ``GET /kb/sources`` - the
    general source list, not ``/kb/sources/files``. The file list does
    not contain memories, and a source written through ``/kb/add-batch``
    is a memory.

    Returns a dict of source_id -> source record. Records without an id
    are skipped: there is nothing to look them up by.
    """
    index: dict = {}
    for source in fetch_sources(base_url, auth_key, timeout=timeout,
                                limit=limit):
        source_id = str(source.get("source_id") or "")
        if source_id:
            index[source_id] = source
    return index


def _get_json(url: str, auth_key: str, timeout: int) -> dict:
    headers = {"Accept": "application/json"}
    if auth_key:
        headers["Authorization"] = "Bearer " + auth_key
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise CatalogError(
            f"the appliance answered HTTP {exc.code} for {url}: "
            f"{exc.read().decode('utf-8', 'replace')[:200]}") from exc
    except OSError as exc:
        raise CatalogError(
            f"could not reach the appliance at {url}: {exc}") from exc
    try:
        payload = json.loads(body or "{}")
    except ValueError as exc:
        raise CatalogError(
            f"the appliance returned something that is not JSON for "
            f"{url}") from exc
    return payload if isinstance(payload, dict) else {}


def fetch_health(base_url: str, auth_key: str, timeout: int = 30) -> dict:
    """Read an appliance's ``/kb/health`` payload.

    This is where the appliance reports its own storage budget, and it
    is the only honest source for "how much room is left" — the mesh
    cannot measure the appliance's disk without root, and a solution
    that needed root would not be installable by the people who are
    meant to use it.
    """
    if not base_url:
        raise CatalogError("no base URL was given for the appliance")
    url = base_url.rstrip("/") + "/kb/health"
    return _get_json(url, auth_key, timeout)


def discover(sources: list[dict], box_id: str, corpus: str = "",
             subject: str = "") -> dict:
    """Turn an appliance's inventory into a catalogue plan.

    Nothing is written. The plan is a description of what would be
    catalogued and what would be offered, and the caller decides
    whether to apply it. That separation is what lets the operator see
    what the mesh found before the mesh records anything.

    The returned plan has:

    ``records``
        the registry records that would be written — one per source
        the registry does not already know.
    ``candidates``
        the corpus-shaped sources, with what they are, for the offer.
    ``known``
        the source ids the registry already had. These are left alone.
    """
    records = []
    candidates = []
    for source in sources or []:
        record = catalog_record(source, box_id, corpus=corpus, subject=subject)
        if not record["source_id"]:
            continue
        records.append(record)
        if is_candidate(source):
            candidates.append({
                "source_id": record["source_id"],
                "filename": record["filename"],
                "bytes": record["bytes"],
                "chunk_count": record["chunk_count"],
                "category": record["category"],
            })
    return {
        "box": box_id,
        "corpus": corpus,
        "subject": subject,
        "discovered": len(records),
        "candidates": candidates,
        "records": records,
        "known": [],
    }


def partition(plan: dict, known_ids: set) -> dict:
    """Split a plan into the sources to write and the ones already known.

    The registry is the authority on what the mesh holds. A source the
    registry already knows is left exactly as it is — the catalogue
    never overwrites a record the mesh wrote, and never downgrades one
    it claimed.
    """
    known = set(known_ids or ())
    fresh = []
    already = []
    for record in (plan or {}).get("records") or []:
        if record.get("source_id") in known:
            already.append(record)
        else:
            fresh.append(record)
    plan = dict(plan or {})
    plan["records"] = fresh
    plan["known"] = [r.get("source_id") for r in already]
    # The candidates are NOT narrowed to the fresh ones.
    #
    # A candidate is something that looks like corpus data, and it stays
    # a candidate until somebody adopts it. Filtering the list down to
    # the sources the registry has never seen would make every candidate
    # vanish the moment it was recorded - and recording is not adopting.
    # The operator would have a catalogue full of corpus-shaped data and
    # nothing left to click on.
    #
    # Each candidate is marked instead, so the caller can show the ones
    # already recorded as awaiting adoption.
    plan["candidates"] = [dict(c, recorded=c.get("source_id") in known)
                          for c in (plan.get("candidates") or [])]
    plan["discovered"] = len(fresh)
    return plan


def capacity(health: dict | None) -> dict:
    """Read the appliance's storage budget out of its ``/kb/health`` payload.

    The budget is the appliance's own: how much it will keep, how much
    a peak may reach, and how much free space it insists on before it
    writes anything more. The mesh does not measure the disk — it cannot,
    without root — so it reports what the appliance says about itself.
    """
    health = health or {}
    snapshots = health.get("local_snapshots") or {}
    values = snapshots.get("values") or {}
    return {
        "max_retention_bytes": int(values.get("max_retention_bytes") or 0),
        "peak_cap_bytes": int(values.get("peak_cap_bytes") or 0),
        "min_free_bytes": int(values.get("min_free_bytes") or 0),
        "snapshot_enabled": bool(snapshots.get("enabled")),
        "budget_source": snapshots.get("values_source") or "default",
        "degraded": bool(health.get("degraded")),
    }
