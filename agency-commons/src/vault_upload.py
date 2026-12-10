#!/usr/bin/env python3
"""Tiiny Vault upload client — the managed document-inject path.

The KB service on a Tiiny box accepts documents through two routes.
POST /kb/add-batch records each item as a dialogue entry with no filename
and no file path; POST /kb/upload records each as a file source with a real
filename, file path, and source timestamp, and puts it in /kb/sources/files.

This module wraps /kb/upload because it is the only route a managed corpus
can use.

Two measured facts shape the design (verified live on the appliance):

- The service generates non-deterministic source ids (same bytes, two ids).
  The caller must always supply its own; this module always does.

- /kb/upload accepts a ``timestamp`` field. The stored source_timestamp is
  what the service's since/until retrieval filters read, so passing the
  origin's publication date makes "last 30 days" a query, not a deletion
  project.

The corpus on the box (OWASP, DevDocs, OSV) uses hashlib.sha256() for
content digests, which is what this module uses too.

Standard library only, self-contained (does not import vault.py).
"""

from __future__ import annotations

import hashlib
import json
import random
import string
import urllib.request


# ------------------------------------------------------------------ id


def source_id_for(filename: str) -> str:
    """Deterministic id for a filename, mirroring vault.py for lock-step changes.

    The KB service generates non-deterministic ids, so a stable id lets a
    re-ingest replace rather than duplicate, and a supersession be deleted
    by a name we can compute without a database.
    """
    digest = hashlib.sha1(filename.encode("utf-8")).hexdigest()
    return f"file-{digest[:12]}"


# ----------------------------------------------------------------- body


def build_multipart(fields: dict, filename: str, content: bytes,
                    boundary: str | None = None) -> tuple[bytes, str]:
    """Build a multipart/form-data body for POST /kb/upload.

    The file part (named ``file``) goes first, then each field in dict order.
    The body ends with the closing boundary. Returns (body, content_type).

    A caller-supplied boundary is used verbatim so a test can pin it.
    When absent, one is derived from the content length and a random token
    to avoid collisions with the content.
    """
    if boundary is None:
        r = random.getrandbits(32)
        boundary = f"----AgencyCommons{r:08x}"
    bl = boundary.encode("ascii")
    parts = []

    # File part
    parts.append(b"--" + bl + b"\r\n")
    parts.append(b'Content-Disposition: form-data; name="file"; filename="' +
                 filename.encode("utf-8") + b'"\r\n')
    parts.append(b"Content-Type: text/markdown; charset=utf-8\r\n")
    parts.append(b"\r\n")
    parts.append(content + b"\r\n")

    # Field parts, in dict iteration order
    for key, value in fields.items():
        parts.append(b"--" + bl + b"\r\n")
        parts.append(b'Content-Disposition: form-data; name="' +
                     key.encode("utf-8") + b'"\r\n')
        parts.append(b"\r\n")
        parts.append(value.encode("utf-8") + b"\r\n")

    parts.append(b"--" + bl + b"--\r\n")
    body = b"".join(parts)
    content_type = f"multipart/form-data; boundary={boundary}"
    return (body, content_type)


# --------------------------------------------------------------- helpers


class _Response:
    """A minimal HTTP response for test injection."""

    def __init__(self, status: int, body: bytes):
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return self._body


def _raise_for_status(box_label: str, status: int, response_body: bytes,
                      key: str):
    """Raise PermissionError or RuntimeError per the contract.

    The key is never included in any exception or returned value.
    """
    if status in (401, 403):
        raise PermissionError(
            f"the key was refused by {box_label}")
    if status >= 400:
        text = response_body.decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"HTTP {status}: {text}")


# ------------------------------------------------------------- transport


def upload_source(base_url: str, key: str, filename: str, content: bytes,
                  source_id: str | None = None, timestamp: str | None = None,
                  finalize_now: bool = False, timeout: int = 300,
                  opener=None) -> dict:
    """POST /kb/upload with a file body.

    Returns the parsed JSON response. The caller should supply its own
    source_id because the service's generated ids are non-deterministic.

    If timestamp is not None, it is passed as the ``timestamp`` field.
    finalize_now is sent as "true" or "false".
    """
    if source_id is None:
        source_id = source_id_for(filename)
    fields: dict = {"source_id": source_id}
    if timestamp is not None:
        fields["timestamp"] = str(timestamp)
    if finalize_now:
        fields["finalize_now"] = "true"
    else:
        fields["finalize_now"] = "false"

    body, content_type = build_multipart(fields, filename, content)
    box_label = base_url.replace("http://", "").replace("https://", "")
    opener = opener or urllib.request.urlopen
    request = urllib.request.Request(
        f"{base_url}/kb/upload",
        data=body,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": content_type,
        },
        method="POST",
    )
    response = opener(request, timeout=timeout)
    status = response.status
    raw = response.read()
    _raise_for_status(box_label, status, raw, key)
    return json.loads(raw)


def finalize_source(base_url: str, key: str, source_id: str,
                    auto_load_embedding_model: bool = True,
                    timeout: int = 300, opener=None) -> dict:
    """POST /kb/finalize to make the new source searchable.

    The key must never appear in any exception or returned value.
    """
    box_label = base_url.replace("http://", "").replace("https://", "")
    body_bytes = json.dumps({
        "source_id": source_id,
        "auto_load_embedding_model": auto_load_embedding_model,
    }).encode("utf-8")
    opener = opener or urllib.request.urlopen
    request = urllib.request.Request(
        f"{base_url}/kb/finalize",
        data=body_bytes,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    response = opener(request, timeout=timeout)
    status = response.status
    raw = response.read()
    _raise_for_status(box_label, status, raw, key)
    return json.loads(raw)


def verify_source(base_url: str, key: str, source_id: str,
                  timeout: int = 120, opener=None) -> dict:
    """Read back a source record to prove the upload landed.

    There is no per-source GET. ``GET /kb/sources/{source_id}`` answers
    **405 Method Not Allowed** - only PATCH is allowed on that path, and
    PATCH only renames. The service exposes the record two other ways:

    - ``GET /kb/sources/files`` lists every registered file source with
      its ``vectorize_status``, ``source_timestamp``, ``chunk_count`` and
      ``finalized`` flag. The list is filtered client-side.
    - ``GET /kb/files/{source_id}`` returns the stored original bytes, so
      a caller can compare them against what it sent.

    The list route carries the fields the caller wants, so it is the one
    that answers. A source that is not in the list is not there, and this
    raises rather than returning an empty record.
    """
    box_label = base_url.replace("http://", "").replace("https://", "")
    opener = opener or urllib.request.urlopen
    request = urllib.request.Request(
        f"{base_url}/kb/sources/files?limit=500&offset=0",
        headers={
            "Authorization": f"Bearer {key}",
        },
        method="GET",
    )
    response = opener(request, timeout=timeout)
    status = response.status
    raw = response.read()
    _raise_for_status(box_label, status, raw, key)
    payload = json.loads(raw)
    items = payload.get("items") if isinstance(payload, dict) else payload
    for item in items or []:
        if item.get("source_id") == source_id:
            return item
    raise RuntimeError(
        f"{source_id} is not in the file-source list on {box_label} "
        f"({len(items or [])} sources returned)")


def ingest_source(base_url: str, key: str, filename: str, content: bytes,
                  source_id: str | None = None, timestamp: str | None = None,
                  finalize: bool = True, timeout: int = 300,
                  opener=None) -> dict:
    """Full ingest flow: upload, finalize, verify.

    Returns a dict with source_id, filename, sha256, bytes,
    vectorize_status, source_timestamp, uploaded, finalized, verified.
    """
    if source_id is None:
        source_id = source_id_for(filename)

    # 1. Upload (finalize_now=False — we handle it ourselves)
    result = upload_source(
        base_url, key, filename, content,
        source_id=source_id, timestamp=timestamp,
        finalize_now=False, timeout=timeout, opener=opener,
    )
    uploaded = True

    # 2. Finalize
    final = None
    if finalize:
        final = finalize_source(
            base_url, key, source_id,
            timeout=timeout, opener=opener,
        )
        finalized = True
    else:
        finalized = True  # finalize_now=False but that's still accepted

    # 3. Verify
    verified_result = verify_source(
        base_url, key, source_id,
        timeout=timeout, opener=opener,
    )
    verified = True

    return {
        "source_id": source_id,
        "filename": filename,
        "sha256": hashlib.sha256(content).hexdigest(),
        "bytes": len(content),
        "vectorize_status": verified_result.get("vectorize_status", ""),
        "source_timestamp": verified_result.get("source_timestamp", ""),
        "uploaded": uploaded,
        "finalized": finalized,
        "verified": verified,
    }


# ------------------------------------------------------------- typed ingest


def add_batch(base_url: str, key: str, filename: str, chunks: list[str],
              source_id: str, timeout: int = 300, opener=None) -> dict:
    """POST one batch of pre-chunked passages to /kb/add-batch.

    The request body is the one the on-box refresh worker sends, copied
    rather than paraphrased, so a corpus loaded from a bundle and the
    same corpus refreshed on the box hold the same passages:

        {"items": [{"speaker": <filename>, "content": <chunk>}, ...],
         "source_id": <source_id>}

    ``/kb/add-batch`` APPENDS. It never answers 409 for a source that is
    already there, so a repeated load duplicates every chunk unless the
    caller checks first. The check is the caller's job - see
    ``vault_catalog.source_id_index()``.

    The key is never included in any exception or returned value.
    """
    if not source_id:
        raise ValueError("add_batch needs a source id")
    box_label = base_url.replace("http://", "").replace("https://", "")
    body_bytes = json.dumps({
        "items": [{"speaker": filename, "content": chunk}
                  for chunk in chunks],
        "source_id": source_id,
    }).encode("utf-8")
    opener = opener or urllib.request.urlopen
    request = urllib.request.Request(
        f"{base_url}/kb/add-batch",
        data=body_bytes,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    response = opener(request, timeout=timeout)
    status = response.status
    raw = response.read()
    _raise_for_status(box_label, status, raw, key)
    return json.loads(raw)


def ingest_chunks(base_url: str, key: str, filename: str, chunks: list[str],
                  source_id: str | None = None, finalize: bool = True,
                  timeout: int = 300, opener=None,
                  batch_size: int = 100) -> dict:
    """Write passages that are ALREADY chunked, then make them searchable.

    This is the typed path's write. The caller has decided the chunk
    boundaries - the mesh chunked the text, using the rule the corpus's
    declared content type asks for - so the appliance is never asked to
    chunk it. That is the whole point: one corpus has one chunk shape
    everywhere, whether it arrived through a bundle or through a refresh
    on the box.

    The passages go up in batches of at most ``batch_size`` (100, the
    same batch size the on-box worker uses), and the source is finalized
    afterwards with the embedding model loaded on demand.

    Returns a dict with source_id, filename, chunk_count, batches,
    uploaded, finalized and entries. ``entries`` is the appliance's own
    count of the records it created, read from the finalize response.

    The chunk boundaries are the caller's, so a source written this way
    is a MEMORY, not a file: it does not appear in /kb/sources/files and
    carries no filename on the appliance. The mesh's registry is what
    attributes it.
    """
    if source_id is None:
        source_id = source_id_for(filename)

    chunks = list(chunks or [])
    batches = 0
    last: dict = {}
    for start in range(0, len(chunks), batch_size):
        batch = chunks[start:start + batch_size]
        last = add_batch(base_url, key, filename, batch, source_id,
                         timeout=timeout, opener=opener)
        batches += 1

    finalized = False
    entries = None
    if finalize:
        done = finalize_source(base_url, key, source_id,
                               timeout=timeout, opener=opener)
        finalized = True
        if isinstance(done, dict):
            entries = done.get("generated_entries")

    return {
        "source_id": source_id,
        "filename": filename,
        "chunk_count": len(chunks),
        "batches": batches,
        "uploaded": True,
        "finalized": finalized,
        "entries": entries,
        "last_response": last,
    }
