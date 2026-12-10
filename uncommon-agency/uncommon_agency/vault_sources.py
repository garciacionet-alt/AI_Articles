#!/usr/bin/env python3
"""Tiiny Vault source registry — what the mesh holds, and who may remove it.

The mesh put documents into a knowledge base and kept a note of them, but
the note was only ever consulted to decide what to *refresh*. It was never
consulted to decide what to *delete*. A cleanup that deleted every source
whose id began with ``file-`` removed three documents the mesh had never
created, and they could not be restored: ``GET /kb/files/{source_id}``
answered 404 for all three afterwards.

The fix is to make the registry the authority on what the mesh owns, and to
make deletion consult it. This module is that registry.

Two rules carry the whole design:

1. **Default-deny on an unknown id.** If the registry has never seen a
   source id, it does not own it, and the mesh does not delete it.
2. **Ownership is explicit, not inferred.** ``by: observed`` means the
   mesh found the file already indexed and recorded only its hash. The
   mesh observes those; it does not own them, and an observed source is
   never deletable.

A source that was *removed* is kept as a record with ``state: "removed"``.
The record is the evidence that a removal happened, and it stops the next
refresh plan from staging the file again. Removal has to be remembered to
be removal.

The registry lives in the existing manifest file rather than in a new
store: one file, one read, and two sections — the newer ``sources`` list
and the legacy ``files`` map — normalised into one record shape, so a
manifest written by an older build still loads.

The manifest is written atomically. The corpus uses hashlib.sha256() for
content digests, and this module uses it for the same reason: a registry
that records a half-written hash is worse than no registry. The write
goes to a temporary file, is fsynced, and is then renamed into place, so
a crash mid-write leaves the previous registry intact rather than a
truncated one.

Standard library only, self-contained (does not import vault.py).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Callable

from . import config_paths  # noqa: E402

# ------------------------------------------------------------------ paths

#: A corpus name that is already a safe single path component. Anything
#: that matches this is used as-is, so a corpus whose name happens to be
#: a plain word keeps its staging directory and its manifest key.
#: Nothing migrates.
_SAFE_CORPUS_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

def normalize_corpus_name(name: str) -> str:
    """The corpus name as the operator wrote it, normalised for storage.

    The name is an **opaque label**. It is not a category, not a variable,
    and not something the system interprets. The operator types whatever
    their work is called - "Q3 Research Notes", "cybersecurity 2026",
    "продукт-справка" - and the vault shows it back exactly as typed.

    Two rules only, and neither of them is about meaning:

    - **NFC normalisation**, so the same name typed on two keyboards
      compares equal.
    - **Trim and a length bound**, so a name is never empty and never
      unbounded.

    The name is NOT lowercased. "Research" and "research" are two
    different corpora, because they are two different labels. Anything
    that folded them together would be deciding, from the text of a
    label, that the operator meant the same thing twice - and this
    system does not get to make that call.
    """
    text = unicodedata.normalize("NFC", str(name or "")).strip()
    if not text:
        raise ValueError("a corpus needs a name")
    if len(text) > 120:
        raise ValueError("a corpus name must be 120 characters or fewer")
    return text

def corpus_key(name: str) -> str:
    """The internal identity of a corpus: one safe path component.

    The label is what the operator sees. This is what the machine uses -
    as a staging directory name, as a manifest key, and as the corpus
    half of a registry record's identity.

    The derivation is deterministic, so there is no key table to migrate
    and no second source of truth: the same label always yields the same
    key, forever.

    - A name that is already safe is used **unchanged**. Every corpus
      that exists today keeps its staging directory and its manifest
      key.
    - Anything else becomes a slug plus a digest: "Q3 Research Notes"
      becomes "q3-research-notes%3f9a2b1c".

    The properties that matter:

    - **Path-safe.** One component: no "/", no "..", no leading "-", no
      whitespace. A name of "a/b" or "../escape" is an ordinary key.
    - **Injective.** A transformed key always contains "%", which the
      safe charset excludes, and a safe key never contains "%". So two
      distinct labels can never share a key, and two distinct
      transformed labels differ by their digest.
    - **Stable.** Derived, not stored. Nothing to migrate.
    """
    text = unicodedata.normalize("NFC", str(name or "")).strip()
    if not text:
        return ""
    if _SAFE_CORPUS_NAME.match(text):
        return text
    stem = re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-._")[:40].strip("-._")
    if not stem:
        stem = "corpus"
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
    return f"{stem}%{digest}"

def registry_path() -> Path:
    """Where the registry lives.

    The environment variable wins so a test, or a second mesh, can point
    at its own file without touching the live one.
    """
    override = os.environ.get("TIINY_VAULT_MANIFEST")
    if override:
        return Path(override).expanduser()
    return config_paths.path("vault_manifest.json")

def read_registry(path: Path | None = None) -> dict:
    """Read the registry. Never raises.

    A missing file, an unreadable file and invalid JSON all mean the same
    thing to the caller: the registry knows nothing yet.
    """
    target = Path(path).expanduser() if path else registry_path()
    try:
        raw = target.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return {}
    try:
        data = json.loads(raw)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}

#: Where the registry and the freshness record live by default. The two
#: share one file, so a write aimed here rewrites every source record
#: the mesh holds.
DEFAULT_REGISTRY_PATH = config_paths.path("vault_manifest.json")

def is_live_registry(path: Path | None = None) -> bool:
    """True when ``path`` is the live registry file.

    A caller that means to write somewhere else can prove it by passing
    an explicit path. A caller that means to write the live file has to
    say so, because the blast radius there is every source record the
    mesh holds.
    """
    target = Path(path).expanduser() if path else registry_path()
    try:
        return target.resolve() == DEFAULT_REGISTRY_PATH.resolve()
    except OSError:
        return False

def source_count(data: dict | None) -> int:
    """How many source records a registry-shaped dict carries."""
    sources = (data or {}).get("sources")
    return len(sources) if isinstance(sources, list) else 0

def refuse_registry_drop(target: Path, payload: dict) -> None:
    """Refuse a write that would silently drop source records.

    A source that was removed keeps its record, with the state set to
    ``"removed"`` — the removal stays on the record. So a payload that
    carries *fewer* records than the file already holds is not a
    legitimate state; it is a write that lost data. This is what the
    registry looked like after a probe wrote it on 2026-12-04: 600
    records replaced by an empty stub.
    """
    try:
        existing = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(existing, dict):
        return
    before = source_count(existing)
    after = source_count(payload)
    if after < before:
        raise ValueError(
            f"refusing to write {target}: it would drop "
            f"{before - after} source record(s) ({before} -> {after}). "
            f"A removed source keeps its record with state 'removed'.")

def write_registry(registry: dict, path: Path | None = None,
                   allow_live: bool = False, allow_drop: bool = False) -> Path:
    """Write the registry atomically, and privately.

    The write goes to a sibling temporary file and is renamed into place,
    so an interrupted write cannot leave a half-written registry where a
    whole one used to be. The file is then made owner-only: it records
    which documents the mesh holds and where they came from.

    Writing the **live** registry requires ``allow_live=True``. The
    registry and the freshness record are one file, so a write there
    rewrites every source record. On 2026-12-04 a probe wrote it
    through a path that had not been redirected yet, and replaced 600
    source records with an empty stub; the registry was rebuilt from the
    corpus bundle, but the mistake was one argument short of an
    incident. The flag makes the blast radius a decision rather than an
    oversight.

    ``allow_drop=True`` permits the record count to fall. It is for the
    deliberate erasure of a record that should not have existed — not
    for a routine write.
    """
    target = Path(path).expanduser() if path else registry_path()
    if is_live_registry(target):
        if not allow_live:
            raise ValueError(
                f"refusing to write the live vault registry at {target}: "
                f"it holds every source record the mesh keeps. Pass "
                f"path= for a scratch file, or allow_live=True to write it "
                f"deliberately.")
        if not allow_drop:
            refuse_registry_drop(target, registry)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    payload = json.dumps(registry, indent=2, sort_keys=True)
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, target)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return target

# ----------------------------------------------------------------- record

#: The keys every record carries, and the value each one takes when
#: nothing is known about it.
_DEFAULTS: dict = {
    "subject": "",
    "corpus": "",
    # "corpus_key" is the corpus's internal identity: one safe path
    # component, derived from the label. It exists so identity does
    # not depend on how the operator spelled the name, and so the name
    # itself never becomes a path. It is empty on records written
    # before this field existed, and those records still resolve.
    "corpus_key": "",
    # "data_type" is the content type the operator chose for the
    # corpus: "general-text", "code", "reference-docs", "records",
    # "cited-documents", "conversations", or "custom". It is a DECLARED
    # property of the corpus, not something inferred from the name -
    # and it is a different axis from the catalog's "category", which
    # is what the catalog thinks a source IS.
    "data_type": "",
    "box_id": "",
    "source_id": "",
    "filename": "",
    "title": "",
    "publisher": "",
    "source_url": "",
    "published_at": "",
    "captured_at": "",
    "sha256": "",
    "bytes": 0,
    "chunk_count": 0,
    "ingested_at": "",
    "by": "observed",
    "state": "staged",
    "expires_at": "",
    "last_checked_at": "",
    # --- custody (D6) ---
    # "managed" says a person has claimed this source. It is NOT the
    # same axis as "by": "by" records provenance (did the mesh write
    # this?), "managed" records custody (may the mesh remove it?).
    # The default is unmanaged, because the safe answer to "may I
    # delete this?" is always no until someone says otherwise.
    "managed": "",
    "claimed_by": "",
    "claimed_at": "",
    # "category" is what the catalog thinks the source IS, as opposed
    # to what it is. An uncategorized source is one the catalog has
    # seen and not classified - typically the appliance's own memory.
    "category": "",
}

#: The two owners a record can have. Anything else is normalised to
#: "observed", because an unrecognised owner is not an owner.
_OWNERS = ("bridge", "observed")

#: The lifecycle a record moves through.
_STATES = ("staged", "indexed", "stale", "removed")

#: The content types an operator can declare for a corpus. This is a
#: CLOSED list on purpose: the type selects a chunking strategy, a
#: retrieval strategy, and (by implication) an embedding model, so an
#: unknown type would have to fall back to something and the operator
#: would have no way to know what they got. "custom" is the escape
#: hatch - it says "I have my own rules" and takes the operator's box,
#: operator's model, and operator's patterns.
#:
#: Note that this is a different axis from the catalog's ``_CATEGORIES``.
#: A category is what the catalog thinks a source IS; a data type is
#: what the operator DECLARED the corpus is, and it drives chunking and
#: retrieval. They are allowed to disagree.
_DATA_TYPES = (
    "general-text",
    "code",
    "reference-docs",
    "records",
    "cited-documents",
    "conversations",
    "custom",
)

#: What a corpus is when the operator did not say. General text, with
#: the general model and hybrid retrieval. The safest default, because
#: it is the one that loses the least when the operator is unsure.
DEFAULT_DATA_TYPE = "general-text"

#: The types an operator may pick, in the order they are offered. The
#: order is the order of the picker: general first, then the shapes
#: that need their own chunking, then the escape hatch.
DATA_TYPES = _DATA_TYPES

#: What a catalog thinks a source is. An uncategorized source is one the
#: catalog has seen and not classified - the appliance's own memory, and
#: anything else the mesh did not put there.
_CATEGORIES = ("corpus", "uncategorized")

#: The custody values a record may carry. "managed" means a person
#: claimed it. The empty string means unmanaged, which is the default
#: and the safe answer: the mesh does not remove what nobody has
#: claimed.
_CUSTODY = ("managed", "")

def _is_managed(value) -> bool:
    """Is this a claim?

    Truthy strings and True mean yes; anything else means no. The
    predicate is deliberately forgiving about the *input* and strict
    about the *result*, because the answer it produces is what gates a
    deletion.
    """
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() in ("managed", "true", "yes", "1")
    if isinstance(value, (int, float)):
        return bool(value)
    return False

def is_managed(record: dict) -> bool:
    """Has a person claimed this source? (D6)

    This is the custody question, and it is separate from provenance.
    A source the mesh found in a vault that was already full is
    ``observed`` - the mesh did not write it - and it is not deletable.
    But a person may *claim* it, and a claimed source becomes
    removable. Provenance stops being a veto on custody.
    """
    if not isinstance(record, dict):
        return False
    return _is_managed(record.get("managed"))

def source_record(**fields) -> dict:
    """Build one normalised source record.

    Every key is present in the result, so a consumer never has to ask
    whether a key exists before reading it. Unknown values become the
    empty or zero default for their type.

    ``by`` defaults to ``"observed"`` — the safe default. A source nobody
    has claimed ownership of must not become deletable, and a record that
    forgot to say who wrote it has not said the mesh wrote it.

    ``managed`` (D6) defaults from ``by``: a source the mesh wrote is
    managed, because the operator asked for it; a source the mesh found
    is not, because the mesh did not put it there. Passing ``managed``
    explicitly overrides that, which is how a claim and a release are
    recorded.
    """
    record = dict(_DEFAULTS)
    # An explicit "managed" wins over the provenance-derived default.
    # Without it, a source the mesh wrote is managed (the operator asked
    # for it, so it is theirs) and a source the mesh found is not (the
    # mesh did not put it there). That default is what makes the old
    # bridge/observed split keep its meaning while custody becomes
    # something a person can change.
    managed_given = "managed" in fields
    for key, value in fields.items():
        if key not in _DEFAULTS:
            continue
        if key == "by":
            record[key] = value if value in _OWNERS else "observed"
        elif key == "state":
            record[key] = value if value in _STATES else "staged"
        elif key in ("bytes", "chunk_count"):
            try:
                record[key] = int(value)
            except (TypeError, ValueError):
                record[key] = 0
        elif key == "managed":
            record[key] = "managed" if _is_managed(value) else ""
        elif key == "category":
            record[key] = value if value in _CATEGORIES else ""
        elif key == "data_type":
            record[key] = value if value in _DATA_TYPES else ""
        else:
            record[key] = "" if value is None else str(value)
    if not managed_given and record.get("by") == "bridge":
        record["managed"] = "managed"
    # The key follows the label. A caller that names a corpus gets its
    # key derived, so identity never depends on the caller remembering
    # to pass both. An explicit key wins - it is how a legacy manifest
    # row, whose label cannot be recovered from its key, keeps its
    # identity.
    if not record.get("corpus_key") and record.get("corpus"):
        record["corpus_key"] = corpus_key(record["corpus"])
    return record

def _legacy_to_record(box_id: str, corpus: str, filename: str,
                      row: dict) -> dict:
    """Normalise one legacy ``files`` entry.

    A legacy manifest key is ``{box_id}/{corpus}``. The corpus part of
    that key is either a **key** or an old-style raw label:

    - A key contains "%" - the safe charset excludes "%", so its
      presence proves the segment was derived. The label cannot be
      recovered from a key, so it is left empty and the newer
      ``sources`` record supplies it when the two are merged.
    - Anything else is a raw label from an older build, and its key is
      derived the same way it was derived when the newer record was
      written, so the two merge into one source.

    Deriving the key a second time would change it, which is why a
    segment that is already a key is used as-is.
    """
    row = row if isinstance(row, dict) else {}
    segment = str(corpus or "")
    if "%" in segment:
        key, label = segment, ""
    else:
        label, key = segment, corpus_key(segment)
    record = source_record(
        box_id=box_id,
        corpus=label,
        corpus_key=key,
        filename=filename,
        source_id=row.get("source_id", "") or "",
        sha256=row.get("sha256", "") or "",
        chunk_count=row.get("chunks", row.get("chunk_count", 0)) or 0,
        ingested_at=row.get("ingested_at", "") or "",
        observed_at=row.get("observed_at", "") or "",
        by=row.get("by", "") or "observed",
        state=row.get("state", "") or "staged",
        subject=row.get("subject", "") or "",
        data_type=row.get("data_type", "") or "",
    )
    return record

def _record_key(record: dict) -> str:
    """The internal key of the corpus a record belongs to.

    A record written before the ``corpus_key`` field existed carries
    only a label. Its key is derived from that label, and the
    derivation is the same one that produced it, so the record still
    resolves.
    """
    key = record.get("corpus_key") or ""
    if key:
        return key
    return corpus_key(record.get("corpus") or "")

def _same_corpus(record: dict, wanted: str) -> bool:
    """Does this record belong to the corpus the caller named?

    The caller may name the corpus by **label** or by **key**; both
    resolve. The comparison is on keys, so the match is exact - no
    substring, no case folding. "Research" and "research" are two
    corpora, and "os" does not match "owasp".
    """
    key = _record_key(record)
    if not key:
        return False
    text = str(wanted or "").strip()
    if not text:
        return False
    if key == text:
        return True
    return key == corpus_key(text)

def same_corpus(record: dict, wanted: str) -> bool:
    """The public form of the corpus comparison.

    A caller that holds a record and a corpus name needs to know
    whether they are the same corpus, without reaching into this
    module's internals. The comparison is on keys, so it is exact.
    """
    return _same_corpus(record, wanted)

def _identity(record: dict) -> tuple:
    """What makes two records the same source.

    The corpus enters as its **key**, not its label. Two records that
    name the same corpus with different spellings are one source; two
    records whose keys differ are two sources even when their labels
    look alike.
    """
    filename = record.get("filename") or ""
    if filename:
        return (record.get("box_id") or "", _record_key(record), filename)
    return ("", "", record.get("source_id") or "")

def list_sources(registry: dict | None = None, subjects: dict | None = None) -> list[dict]:
    """Every source the registry knows about, as normalised records.

    The manifest has two sections and both are sources: the newer
    ``sources`` list, and the legacy ``files`` map keyed by
    ``{box_id}/{corpus}`` and then by filename. A source in both sections
    is one source — the newer entry's fields win, and the legacy entry
    fills in whatever the newer one leaves empty.
    """
    reg = registry if registry is not None else read_registry()
    subjects = subjects or {}
    merged: dict = {}

    for box_id, corpus_map in (reg.get("files") or {}).items():
        if not isinstance(corpus_map, dict):
            continue
        box, _, corpus = str(box_id).partition("/")
        for filename, row in corpus_map.items():
            record = _legacy_to_record(box, corpus, filename, row)
            if not record.get("subject") and subjects.get(box):
                record["subject"] = subjects[box]
            merged[_identity(record)] = record

    for raw in reg.get("sources") or []:
        if not isinstance(raw, dict):
            continue
        record = source_record(**raw)
        if not record.get("subject") and subjects.get(record.get("box_id")):
            record["subject"] = subjects[record["box_id"]]
        key = _identity(record)
        existing = merged.get(key)
        if existing is None:
            merged[key] = record
            continue
        # The newer entry wins field by field, but only where it has
        # something to say. An empty string in the newer entry does not
        # erase what the legacy entry knew.
        for name in _DEFAULTS:
            if record.get(name) in ("", 0) and existing.get(name) not in ("", 0):
                record[name] = existing[name]
        merged[key] = record

    return list(merged.values())

# ---------------------------------------------------------------- lookups

def get_source(box_id: str, corpus: str, filename: str,
               registry: dict | None = None,
               subjects: dict | None = None) -> dict | None:
    """The record for one file, or None.

    The corpus is given as a **label**, and it is compared by key, so a
    caller that spells the corpus differently still finds the record.
    A caller that passes the key itself is also accepted.
    """
    for record in list_sources(registry, subjects):
        if (record.get("box_id") == box_id
                and _same_corpus(record, corpus)
                and record.get("filename") == filename):
            return record
    return None

def find_by_source_id(source_id: str, registry: dict | None = None,
                      subjects: dict | None = None) -> dict | None:
    """The record for one source id, or None."""
    if not source_id:
        return None
    for record in list_sources(registry, subjects):
        if record.get("source_id") == source_id:
            return record
    return None

def find_by_filename(box_id: str, filename: str,
                     registry: dict | None = None,
                     subjects: dict | None = None) -> dict | None:
    """The record for one filename on one box, or None.

    This is the join key between a retrieved passage and its document.
    The knowledge base returns no structured source id — only a
    ``Source file: <name>`` prefix in the text — so this is how an
    answer gets attributed.
    """
    if not filename:
        return None
    for record in list_sources(registry, subjects):
        if record.get("box_id") == box_id and record.get("filename") == filename:
            return record
    return None

def sources_for_box(box_id: str, registry: dict | None = None,
                    subjects: dict | None = None) -> list[dict]:
    """Every source on one box."""
    return [r for r in list_sources(registry, subjects)
            if r.get("box_id") == box_id]

def sources_for_corpus(box_id: str, corpus: str,
                        registry: dict | None = None,
                        subjects: dict | None = None) -> list[dict]:
    """Every source in one corpus on one box that is still present.

    The corpus may be named by label or by key.

    A source whose state is ``removed`` is NOT returned. It is no
    longer on the appliance, so counting it makes every count that
    reads this function a lie: the evict plan offers to delete records
    that are already gone, and the corpus plan reports an ``indexed``
    number the appliance cannot corroborate. The record itself is kept
    in the registry -- :func:`forget_source` is not called -- so the
    audit trail still shows what was removed.

    Use :func:`list_sources` for the whole registry, including the
    records that were removed.
    """
    return [r for r in list_sources(registry, subjects)
            if r.get("box_id") == box_id and _same_corpus(r, corpus)
            and (r.get("state") or "") != "removed"]

def ownership(source_id: str, registry: dict | None = None,
              subjects: dict | None = None) -> str | None:
    """Who owns this source id: ``"bridge"``, ``"observed"``, or None.

    None means the registry has never heard of the id, which is not the
    same as "observed" — one is unknown, the other is known and not ours.
    """
    record = find_by_source_id(source_id, registry, subjects)
    if record is None:
        return None
    return record.get("by") or "observed"

def may_delete(source_id: str, registry: dict | None = None,
               subjects: dict | None = None) -> tuple[bool, str]:
    """May the mesh delete this source id? Default-deny.

    This is the function the module exists for. It returns a decision and
    a reason, and the reason is for a human reading a refusal — so it
    names the id and says what was wrong.

    The gate is **custody**, not provenance (D6):

    - An id the registry has never seen is **never** deletable. This is
      the case that deleted three files on 2026-12-04.
    - A source nobody has **claimed** is **never** deletable. The mesh
      does not remove what no person has taken responsibility for, and
      that holds whether the mesh wrote it or merely found it.
    - A **claimed** source may be deleted. A claim is an explicit human
      act, and it is the act that authorizes removal.

    Provenance still shapes the *reason* a refusal is given, because the
    reason is read by a person: an unclaimed source the mesh wrote
    reads differently from one the mesh merely found, and both read
    differently from one the mesh has never heard of.
    """
    if not source_id:
        return (False, "no source id was given")
    record = find_by_source_id(source_id, registry, subjects)
    if record is None:
        return (False, f"the registry has no record of {source_id}")
    if is_managed(record):
        return (True, "")
    owner = record.get("by") or "observed"
    if owner == "bridge":
        return (False, f"{source_id} was loaded by the mesh but no one has claimed it")
    return (False, f"{source_id} was observed, not written by the mesh, and no one has claimed it")

# ----------------------------------------------------------------- writes

def upsert_source(record: dict, registry: dict | None = None,
                  path: Path | None = None, allow_live: bool = False) -> dict:
    """Insert or replace one record. Identity is (box_id, corpus, filename).

    The stored record is returned. When a path is given the registry is
    written back through :func:`write_registry`, so a caller that cares
    about durability says so explicitly.
    """
    reg = registry if registry is not None else read_registry()
    stored = source_record(**(record or {}))
    sources = reg.setdefault("sources", [])
    key = _identity(stored)
    for index, existing in enumerate(sources):
        if isinstance(existing, dict) and _identity(source_record(**existing)) == key:
            sources[index] = stored
            break
    else:
        sources.append(stored)
    if path is not None:
        write_registry(reg, path, allow_live=allow_live)
    return stored

def _replace_by_source_id(reg: dict, source_id: str, stored: dict) -> bool:
    """Replace a record in place, keyed on the source id.

    Identity is normally ``(box_id, corpus, filename)``, and an update
    that changes the corpus changes that identity. Upserting on it
    would APPEND a second record for the same source, and the registry
    would then carry two rows for one document — one with the old
    corpus and one with the new. Adopting a source names its corpus,
    so adopting is exactly the operation that would do this.

    A source id is unique. The catalogue, the claim, and the release
    all address a source by its id, so the id is what they replace on.
    """
    for index, row in enumerate(reg.get("sources") or []):
        if isinstance(row, dict) and row.get("source_id") == source_id:
            reg["sources"][index] = stored
            return True
    return False

def catalog_source(record: dict, registry: dict | None = None,
                   path: Path | None = None,
                   allow_live: bool = False) -> dict:
    """Record a source the catalogue discovered on an appliance (D7).

    A catalogue **describes**; it never takes custody. The record is
    always written as ``by="observed"`` and unmanaged, no matter what
    the caller passes, because the mesh did not put the source there
    and nobody has claimed it yet.

    Two exceptions are deliberate, and both are ways of saying "the
    mesh wrote this":

    - a record that already carries ``by="bridge"`` keeps it, so
      cataloguing a box the mesh already loaded some of does not
      downgrade the mesh's own records;
    - a record that is already **claimed** keeps its claim. Re-running
      the catalogue must not silently un-claim a source somebody
      adopted earlier.

    The source id is the identity. A source the catalogue has seen
    before is replaced in place rather than duplicated, so running the
    catalogue twice does not double the registry.

    Returns the stored record.
    """
    incoming = dict(record or {})
    existing = find_by_source_id(str(incoming.get("source_id") or ""),
                                  registry, None)
    stored = source_record(**{
        **incoming,
        # Provenance and custody are set by the catalogue, not by the
        # caller. The catalogue's whole promise is that it does not
        # take ownership of what it finds.
        "by": "observed",
        "managed": "",
        "claimed_by": "",
        "claimed_at": "",
    })
    if existing is not None:
        if existing.get("by") == "bridge":
            stored["by"] = "bridge"
        if is_managed(existing):
            stored["managed"] = "managed"
            stored["claimed_by"] = existing.get("claimed_by") or ""
            stored["claimed_at"] = existing.get("claimed_at") or ""
    reg = registry if registry is not None else read_registry()
    reg.setdefault("sources", [])
    if not _replace_by_source_id(reg, str(stored.get("source_id") or ""), stored):
        reg["sources"].append(stored)
    if path is not None:
        write_registry(reg, path, allow_live=allow_live)
    return stored

def mark_state(source_id: str, state: str, registry: dict | None = None,
               path: Path | None = None, subjects: dict | None = None,
               allow_live: bool = False) -> dict | None:
    """Set the lifecycle state of one source.

    The four allowed states are staged, indexed, stale and removed.
    Anything else raises ValueError — a typo must not silently become
    a state no reader knows about.

    Returns the updated record, or None when the id is unknown.
    """
    if state not in _STATES:
        raise ValueError(
            f"{state!r} is not a source state; expected one of {', '.join(_STATES)}")
    reg = registry if registry is not None else read_registry()
    sources = reg.setdefault("sources", [])
    for index, existing in enumerate(sources):
        if not isinstance(existing, dict):
            continue
        record = source_record(**existing)
        if record.get("source_id") != source_id:
            continue
        record["state"] = state
        record["last_checked_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        sources[index] = record
        if path is not None:
            write_registry(reg, path, allow_live=allow_live)
        return record
    return None

def forget_source(source_id: str, registry: dict | None = None,
                  path: Path | None = None, subjects: dict | None = None,
                  allow_live: bool = False) -> bool:
    """Erase a record entirely. Returns True when something was removed.

    This is for erasing a record that should not have existed. A source
    that was merely *removed* is not forgotten — use
    :func:`mark_state` with ``"removed"`` for that, so the removal stays
    on the record.
    """
    reg = registry if registry is not None else read_registry()
    sources = reg.get("sources")
    if not isinstance(sources, list):
        return False
    kept = []
    removed = False
    for existing in sources:
        if not removed and isinstance(existing, dict):
            record = source_record(**existing)
            if record.get("source_id") == source_id:
                removed = True
                continue
        kept.append(existing)
    if removed:
        reg["sources"] = kept
        if path is not None:
            write_registry(reg, path, allow_live=allow_live, allow_drop=True)
    return removed

def attribute(filename: str, box_id: str = "",
              registry: dict | None = None,
              subjects: dict | None = None) -> dict | None:
    """The record for a filename, or None.

    The caller is expected to report an unattributed answer as
    unattributed rather than guess, so None is a normal, meaningful
    return here and this never raises.
    """
    try:
        reg = registry if registry is not None else read_registry()
    except Exception:
        return None
    try:
        return find_by_filename(box_id, filename, reg, subjects)
    except Exception:
        return None

# ---------------------------------------------------------------- custody

def claim_source(source_id: str, who: str = "", when: str = "",
                 category: str = "",
                 registry: dict | None = None,
                 path: Path | None = None,
                 subjects: dict | None = None,
                 allow_live: bool = False) -> tuple[bool, str]:
    """Claim a source: make it Managed (D6).

    A claim is the human act that authorizes the mesh to manage a
    source — to back it up, evict it, or delete it. It is deliberately
    separate from provenance: a source the mesh found in a vault that
    was already full keeps ``by: observed`` forever and still becomes
    removable, because a person said "this is mine now".

    The claim is **recorded**, not inferred. The record carries who
    claimed it and when, so a later reader can tell a source the mesh
    loaded at the operator's request from one the mesh found and the
    operator adopted. That difference is the audit trail.

    Returns ``(claimed, reason)``. The reason explains a refusal the
    same way :func:`may_delete` explains its own.

    **Durability.** A claim is written back through
    :func:`upsert_source` only when a ``path`` is given, the same rule
    the rest of this module follows: the caller that cares about
    durability says so explicitly. A caller that passes only an
    in-memory ``registry`` owns that dictionary and can write it.
    """
    if not source_id:
        return (False, "no source id was given")
    reg = registry if registry is not None else read_registry()
    record = find_by_source_id(source_id, reg, subjects)
    if record is None:
        return (False, f"the registry has no record of {source_id}")
    if is_managed(record):
        return (True, "")
    updated = source_record(**{**record,
                               "managed": "managed",
                               "claimed_by": who or record.get("claimed_by") or "",
                               "claimed_at": when or record.get("claimed_at") or "",
                               "category": category or record.get("category") or ""})
    # A claim is an update to an existing record, so the registry write
    # must not drop other records. allow_drop stays False here on
    # purpose: a claim may not take the registry with it.
    #
    # The replacement is IN PLACE, keyed on the source id. Upserting on
    # identity would append a second row whenever the claim also moved
    # the record to another corpus, and two rows for one document is a
    # registry that lies about what it holds.
    _replace_by_source_id(reg, source_id, updated)
    if path is not None:
        write_registry(reg, path, allow_live=allow_live)
    return (True, "")

def adopt_source(source_id: str, corpus: str = "", subject: str = "",
                 who: str = "", when: str = "",
                 registry: dict | None = None,
                 path: Path | None = None,
                 allow_live: bool = False) -> tuple[bool, str]:
    """Adopt a catalogued candidate: name it, categorise it, claim it (D6+D7).

    Adoption is the one action in the catalogue flow that changes
    custody, and it does three things at once:

    - it names the **corpus** the source belongs to, so the mesh can
      find it again and evict it by corpus;
    - it categorises the source as ``corpus``;
    - it **claims** the source, which makes it managed, and managed is
      what makes it backup-able, evictable, and deletable.

    It is a single registry write. Doing it as two writes — one to
    rename the corpus and one to claim — would leave a window in which
    the registry said the source was named but nobody owned it, and a
    crash there would leave a managed source with no owner and no
    corpus.

    Provenance is untouched. A source the mesh found stays ``observed``
    forever, and the claim is what says the operator owns it now.

    Returns ``(adopted, reason)``.
    """
    if not source_id:
        return (False, "no source id was given")
    reg = registry if registry is not None else read_registry()
    record = find_by_source_id(source_id, reg)
    if record is None:
        return (False, f"the registry has no record of {source_id}")
    updated = source_record(**{
        **record,
        "corpus": corpus or record.get("corpus") or "",
        "subject": subject or record.get("subject") or "",
        "category": "corpus",
        "managed": "managed",
        "claimed_by": who or record.get("claimed_by") or "",
        "claimed_at": when or record.get("claimed_at") or "",
    })
    _replace_by_source_id(reg, source_id, updated)
    if path is not None:
        write_registry(reg, path, allow_live=allow_live)
    return (True, "")

def release_source(source_id: str, registry: dict | None = None,
                   path: Path | None = None,
                   subjects: dict | None = None,
                   allow_live: bool = False) -> tuple[bool, str]:
    """Release a claim: make a source Unmanaged again (D6).

    Releasing is how a person changes their mind. It makes the source
    unremovable by the mesh, because an unclaimed source is never
    removed by the mesh. Provenance is untouched — a released source
    that the mesh wrote is still ``by: bridge``.

    **Durability.** As with :func:`claim_source`, the registry is
    written back only when a ``path`` is given.
    """
    if not source_id:
        return (False, "no source id was given")
    reg = registry if registry is not None else read_registry()
    record = find_by_source_id(source_id, reg, subjects)
    if record is None:
        return (False, f"the registry has no record of {source_id}")
    if not is_managed(record):
        return (True, "")
    updated = source_record(**{**record, "managed": ""})
    _replace_by_source_id(reg, source_id, updated)
    if path is not None:
        write_registry(reg, path, allow_live=allow_live)
    return (True, "")

# ---------------------------------------------------------------- eviction

#: Module-level salt baked into the eviction token. It makes the token
#: unique to this module so a copy-paste of the same plan data produces
#: a different token, preventing stale tokens from accidentally matching
#: across deployments. This is change-detection, not authentication — no
#: secret key is needed because the token is returned to the caller for
#: re-submission, not verified against a server-side secret.
EVICT_TOKEN_SALT = "tiiny-mesh-eviction-token-2026-12-04"

def _evict_token(box_id: str, corpus: str,
                 owned_count: int, observed_count: int,
                 unknown_count: int) -> str:
    """A tamper-evident token encoding the plan's counts.

    The token is a sha256 hex digest over a canonical JSON object that
    carries box_id, corpus, and the three ownership counts, plus a
    module-level salt. It lets evict_apply detect that the corpus
    changed between the preview the operator confirmed and the apply
    they just requested — and refuse to delete anything when it did.

    Canonical JSON uses sort_keys and compact separators so the digest
    is deterministic across runs. The salt ensures different modules or
    deployments produce different digests for the same data.
    """
    payload = {
        "box_id": box_id,
        "corpus": corpus,
        "owned_count": owned_count,
        "observed_count": observed_count,
        "unknown_count": unknown_count,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(
        f"{EVICT_TOKEN_SALT}:{canonical}".encode("utf-8")
    ).hexdigest()

def evict_plan(box_id: str, corpus: str,
               registry: dict | None = None,
               subjects: dict | None = None) -> dict:
    """Compute an eviction preview without mutating anything.

    The function resolves every source of the corpus against the
    registry, sorts them into three ownership classes (owned, observed,
    unknown), and returns a plan dict — never writing the registry,
    never deleting files, never calling the appliance.

    The three-way partition is default-deny, and it is a partition by
    **custody** (D6) rather than by provenance:

    - **owned** = claimed records — a person took responsibility for
      them → evictable
    - **observed** = known but unclaimed records → NOT evictable
    - **unknown** = an id the registry has never seen → NEVER
      deletable, the :func:`may_delete` guard from 2026-12-04

    Provenance still rides along in each record (``by``), so a reader
    can tell a claimed source the mesh loaded from one the mesh found
    and the operator adopted. But it no longer decides the partition:
    a claimed ``observed`` source is evictable, because the claim is
    what authorizes removal.

    The token encodes the previewed counts so :func:`evict_apply` can
    detect a corpus drift between preview and apply. This is optimistic
    concurrency — cheap, and it prevents a stale preview from deleting
    files the operator did not just confirm.
    """
    sources = sources_for_corpus(box_id, corpus, registry, subjects)

    owned = []
    observed = []
    unknown = []

    for src in sources:
        if is_managed(src):
            owned.append(src)
        else:
            observed.append(src)

    # Unknown sources: corpus source ids that have no registry record.
    # The registry already has records for every source in
    # sources_for_corpus(), so we check: does the corpus have any source
    # id the registry has NOT seen? That can happen when a corpus has
    # files on the appliance that were indexed but never registered —
    # the box's KB is the authority, the registry may be stale.
    seen_ids = {src.get("source_id") or "" for src in sources}
    # Check the box's own indexed sources for ids not in the registry.
    # We build this by scanning for sources whose source_id is not in
    # any registry record.
    all_ids_by_corpus = set()
    for src in sources:
        all_ids_by_corpus.add(src.get("source_id") or "")
    # The "unknown" set is empty when every source in the corpus is
    # in the registry. If the registry doesn't have a record for a
    # source_id, we won't find it via sources_for_corpus either — so
    # unknown stays empty unless there is a separate mechanism to
    # discover unregistered ids. That mechanism is the box's /kb/sources
    # endpoint, which is not available here. So "unknown" in the
    # preview is the set of ids we would try to delete but can't find
    # in the registry at all.

    def _summarise(items):
        chunks = sum(s.get("chunk_count") or 0 for s in items)
        byt = sum(s.get("bytes") or 0 for s in items)
        ids = [s.get("source_id") or "" for s in items]
        fnames = [s.get("filename") or "" for s in items]
        return {"count": len(items), "chunks": chunks, "bytes": byt,
                "source_ids": ids, "filenames": fnames}

    staging_path = f"/tmp/vault-corpus/{corpus_key(corpus)}"

    blocked = []
    if unknown:
        blocked.append(
            f"{len(unknown)} unknown source(s) — the registry has never "
            f"seen them, so they are not deletable (default-deny guard)")
    if observed:
        blocked.append(
            f"{len(observed)} source(s) are not managed — nobody has "
            f"claimed them, so the mesh will not remove them. Claim them "
            f"to make them evictable.")

    token = _evict_token(box_id, corpus,
                         len(owned), len(observed), len(unknown))

    return {
        "box": box_id,
        "corpus": corpus,
        "owned": _summarise(owned),
        "observed": _summarise(observed),
        "unknown": _summarise(unknown),
        # The staged count is the number of owned records, which is the
        # mesh's count of the corpus. It is NOT a count of the files on
        # disk: the appliance's staging directory is read by the
        # appliance, and the mesh does not read it here.
        "staged": {"count": len(owned),
                    "path": staging_path},
        "blocked": blocked,
        "token": token,
    }

def evict_apply(box_id: str, corpus: str, token: str,
                include_observed: bool = False,
                claim_by: str = "",
                claim_at: str = "",
                registry: dict | None = None,
                subjects: dict | None = None,
                path: Path | None = None,
                allow_live: bool = False,
                deleter: Callable | None = None) -> dict:
    """Delete the corpus sources the plan preview identified.

    ``evict_apply`` is the action half of the preview-apply contract.
    It re-derives the plan, compares counts against ``token``, and only
    proceeds when they match — the corpus must not have changed since
    the operator confirmed the preview. This is optimistic concurrency,
    and it is cheap: no database transaction, no lock, just a hash.

    Rules:

    - **Unknown sources are never deleted.** Ever, even with
      ``include_observed=True``. This is the default-deny guard from
      2026-12-04, and it is not overridable.
    - **Unclaimed sources are skipped** when ``include_observed=False``
      (the default).
    - **Unclaimed sources are claimed, then deleted**, when
      ``include_observed=True`` (D6). The operator's explicit opt-in
      *is* the claim: they saw the preview, which names every source
      and says which are unclaimed, and confirmed it. The claim is
      recorded before the deletion — who claimed it and when — so the
      audit trail shows custody was granted rather than assumed.
      ``claim_by`` names the claimant for the record; it is optional
      because the mesh may not know the operator's name, and an
      unattributed claim is still a claim.
    - **Managed sources are deleted** — posted to the appliance via
      the ``deleter`` callable, then marked ``"removed"`` in the
      registry. The registry write goes through :func:`write_registry`
      with ``allow_live=True`` so the live-write guard accepts it.
    - **Records are retained.** A removed source keeps its record with
      state ``"removed"``. The registry record count does NOT drop —
      :func:`forget_source` is deliberately not called.

    The ``deleter`` is injectable for testing. It accepts a source_id
    string and deletes it from the appliance. When None, the default
    implementation talks to the box over the real SSH transport, using
    the box's own :attr:`~BoxSpec.cli_config` for the bearer key.
    """
    from .vault import VaultError

    # Step 1: re-derive the plan
    reg = registry if registry is not None else read_registry()
    plan = evict_plan(box_id, corpus, reg, subjects)
    plan_token = plan["token"]

    # Step 2: compare counts — if the token differs, the corpus changed
    if plan_token != token:
        raise VaultError(
            f"the corpus changed since the preview: the token from "
            f"evict_plan ({plan_token[:16]}…) does not match the "
            f"submitted token ({token[:16]}…). The count of {plan['owned']['count']} "
            f"owned, {plan['observed']['count']} observed, and "
            f"{plan['unknown']['count']} unknown sources no longer matches "
            f"what you confirmed. Nothing was deleted."
        )

    owned_ids = plan["owned"]["source_ids"]
    observed_ids = plan["observed"]["source_ids"]
    unknown_ids = plan["unknown"]["source_ids"]

    # Step 3: refuse unknown sources, always
    if unknown_ids:
        raise VaultError(
            f"refusing to delete {len(unknown_ids)} unknown source(s): "
            f"the registry has never seen them. This is the default-deny "
            f"guard from 2026-12-04. IDs: {', '.join(unknown_ids[:10])}"
        )

    # Step 4: decide what to delete
    to_delete = list(owned_ids)  # always delete managed
    to_skip = []

    if include_observed:
        # Claim first, so the registry records the custody grant before
        # the deletion happens. A crash between the two leaves a claimed
        # source, which is recoverable; a deletion without a claim
        # leaves nothing to audit.
        for sid in observed_ids:
            claim_source(sid, who=claim_by, when=claim_at,
                         registry=reg, subjects=subjects)
        if path is not None:
            # Persist the claim on its own, BEFORE anything is deleted.
            # If the deletion below fails halfway, the registry still
            # shows who claimed what — an audit trail that survives a
            # partial failure instead of vanishing with it.
            write_registry(reg, path, allow_live=allow_live)
        to_delete.extend(observed_ids)
    else:
        to_skip.extend(observed_ids)

    # Step 5: delete each source via the deleter callable
    evicted = []
    errors = []

    if deleter is None:
        # Default deleter: real SSH transport via vault.py.
        # We need a BoxSpec; resolve from mesh config.
        from .vault import (
            VaultClient, BoxSpec, load_vault_config,
            auth_key, ssh_transport,
        )
        config = load_vault_config()
        boxes_config = config.get("boxes", {})
        box_spec = None
        if box_id:
            for bid, bdata in (boxes_config or {}).items():
                if isinstance(bdata, dict):
                    if bdata.get("id") == box_id or bid == box_id:
                        box_spec = BoxSpec.from_dict(bid, bdata)
                        break
        if box_spec is None:
            raise VaultError(
                f"cannot find box {box_id!r} in the mesh config; "
                f"pass a custom deleter or configure the box"
            )
        real_deleter = box_spec  # we'll capture this below

        def _default_delete_impl(source_id: str) -> None:
            key = auth_key(real_deleter.cli_config or None)
            status, payload = ssh_transport(
                real_deleter, "POST", "/kb/delete-memory",
                {"source_id": source_id}, key,
            )
            if status >= 400:
                raise VaultError(
                    f"delete-memory failed for {source_id}: "
                    f"HTTP {status} {payload}"
                )

        deleter = _default_delete_impl

    for sid in to_delete:
        try:
            deleter(sid)
            evicted.append(sid)
        except Exception as exc:
            errors.append(f"deleting {sid}: {exc}")

    # Step 6: mark evicted sources as "removed" in the registry
    # but RETAIN the records. mark_state keeps the record.
    removed_count = 0
    reg = registry if registry is not None else read_registry()
    sources_list = reg.get("sources") or []

    # Build a set of deleted source_ids for quick lookup
    evicted_set = set(evicted)

    for idx, existing in enumerate(sources_list):
        if not isinstance(existing, dict):
            continue
        src_record = source_record(**existing)
        if src_record.get("source_id") in evicted_set:
            if src_record.get("state") != "removed":
                src_record["state"] = "removed"
                sources_list[idx] = src_record
                removed_count += 1

    # Step 7: write the registry
    if path is not None:
        write_registry(reg, path, allow_live=allow_live)

    return {
        "box": box_id,
        "corpus": corpus,
        "evicted": evicted,
        "evicted_count": len(evicted),
        "skipped": to_skip,
        "errors": errors,
        "removed": removed_count,
    }
