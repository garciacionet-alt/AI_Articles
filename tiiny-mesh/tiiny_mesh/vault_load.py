#!/usr/bin/env python3
"""Tiiny Vault corpus load job — asynchronous, background ingestion.

The Vaults tab needs to load a corpus from a bundle of files into a Tiiny
appliance. A 600-file corpus takes about 46 minutes; a browser request
cannot hold that open. So loading is a job: start() returns immediately
with state "running", and the actual ingest runs on a background thread.

Validation happens before any upload begins. If the bundle is broken — a
missing file, a wrong hash, a filename collision — the job fails and
uploads nothing. A corpus that is silently wrong is worse than one that
refuses to load.

409 Conflict from the service means the file is already there. That is
correct behaviour and is counted as a conflict, not a failure. The job
distinguishes them with two separate counters.

Each file that lands gets a registry record written immediately, so a
crash mid-load leaves an accurate picture of what is on the box.

There are two ways a file reaches an appliance, and which one a load
takes is the whole of D7. The legacy route hands the whole file over
and lets the appliance choose the chunk boundaries. The typed route
chunks the text on the mesh - with the rule the corpus's declared
content type asks for - and posts the passages, so a corpus holds the
same passages whether it arrived through a bundle or through a refresh
on the box.

The typed route needs its own refusal. /kb/upload answers 409 for a
file that is already there; /kb/add-batch appends and never does, so a
repeated load would duplicate every chunk. The refusal is a source-id
index, read once at job start, and a file whose id is already in it is
counted as a conflict and left alone.

Standard library only, no new dependencies.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import vault
from . import vault_ingest
from . import vault_sources


# ------------------------------------------------------------------ routes


#: The two ways a file reaches an appliance.
#:
#: "legacy" hands the whole file over and lets the appliance split it.
#: "typed" splits the text on the mesh, with the rule the corpus's
#: declared content type asks for, and posts the passages.
ROUTE_TYPED = "typed"
ROUTE_LEGACY = "legacy"

#: The routes a load may take.
ROUTES = (ROUTE_TYPED, ROUTE_LEGACY)


def assert_routes_match(gateway_routes) -> None:
    """Check the gateway's route list against this one.

    The gateway names the routes in its own copy, because it imports
    the loader lazily: a mesh without the loader still starts, and the
    route answers with a clear error instead of the gateway refusing to
    boot. Two lists are two chances to disagree, and a gateway that
    accepts a route the loader refuses would answer 202 and then fail
    the job - which looks like the appliance refusing a load the mesh
    asked for.
    """
    if tuple(gateway_routes) != tuple(ROUTES):
        raise RuntimeError(
            "the gateway and the loader disagree about the load routes: "
            f"gateway {tuple(gateway_routes)}, loader {tuple(ROUTES)}"
        )


# ------------------------------------------------------------------ paths


def _job_path(registry_path: Path | None) -> Path:
    """Where job records live, beside the registry.

    The path is derived from the registry so a test pointing the
    registry at a temp directory also gets its jobs in that same
    directory, and a real install keeps them beside the manifest.
    """
    target = registry_path or vault_sources.registry_path()
    return target.parent / "load_jobs.json"


def _persist_jobs(jobs: list[dict], job_file: Path) -> None:
    """Persist the job list to disk, atomically via rename.

    The write goes to a temporary sibling file and is then renamed
    into place, so an interrupted write cannot leave a corrupted job
    file that a gateway restart would try to parse.
    """
    target = Path(job_file)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    payload = json.dumps(jobs, indent=2, sort_keys=True)
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, target)


def _load_jobs(job_file: Path) -> list[dict]:
    """Load job records from disk. Never raises — returns [] on error."""
    target = Path(job_file)
    try:
        raw = target.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return []
    try:
        data = json.loads(raw)
    except (ValueError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


# ------------------------------------------------------------------ path safety


def _safe_file_path(bundle_dir: Path, filename: str) -> Path:
    """Resolve a bundle-relative path, rejecting traversal attacks.

    The filename comes from the bundle manifest, which an operator
    could tamper with. This function ensures the resolved path stays
    inside the bundle directory, raising ValueError when it tries to
    escape.

    Path.resolve() first canonicalises the string (resolves .. and
    symlinks), then a guard checks that the result is a child of the
    bundle directory. This is the standard defence against path
    traversal attacks in Python.
    """
    resolved = (bundle_dir / filename).resolve()
    try:
        resolved.relative_to(bundle_dir.resolve())
    except ValueError:
        raise ValueError(
            f"path traversal detected: {filename!r} escapes the "
            f"bundle directory {bundle_dir}"
        )
    return resolved


# ------------------------------------------------------------------ hashing


def _file_sha256(path: Path) -> str:
    """Compute the SHA-256 hex digest of a file's contents.

    Uses a buffered read that works on all Python 3 versions. A 65KB
    buffer keeps memory bounded for large files.
    """
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


# ------------------------------------------------------------------ validation


def _validate_bundle(bundle_path: str) -> list[dict] | None:
    """Validate a bundle manifest, returning errors or None when clean.

    Checks:
    - the bundle file exists and is parseable JSON
    - it has a "sources" key that is a list
    - every file referenced actually exists at the expected path
    - every file's SHA-256 matches what the bundle claims
    - no two entries collide on filename

    Returns a list of error dicts {"filename": ..., "error": ...} or
    None if everything passes. A bundle that fails validation is
    refused entirely — no files are uploaded when validation fails.
    """
    bundle_dir = Path(bundle_path).resolve().parent
    errors: list[dict] = []

    try:
        raw = Path(bundle_path).read_text(encoding="utf-8")
    except OSError as exc:
        return [{"filename": "", "error": f"cannot read bundle: {exc}"}]

    try:
        manifest = json.loads(raw)
    except (ValueError, json.JSONDecodeError) as exc:
        return [{"filename": "", "error": f"invalid JSON in bundle: {exc}"}]

    if not isinstance(manifest, dict):
        return [{"filename": "", "error": "bundle root must be a JSON object"}]

    sources = manifest.get("sources")
    if not isinstance(sources, list):
        return [{"filename": "", "error": "bundle missing 'sources' list"}]

    seen_filenames: dict[str, int] = {}

    for idx, entry in enumerate(sources):
        if not isinstance(entry, dict):
            errors.append(
                {"filename": f"entry {idx}", "error": "not a JSON object"}
            )
            continue

        filename = entry.get("filename") or ""
        if not filename:
            errors.append(
                {"filename": f"entry {idx}", "error": "missing filename"}
            )
            continue

        # Collision check
        if filename in seen_filenames:
            errors.append({
                "filename": filename,
                "error": (
                    f"duplicate filename (first at entry {seen_filenames[filename]}, "
                    f"duplicate at entry {idx})"
                ),
            })
        else:
            seen_filenames[filename] = idx

        # Path safety
        try:
            resolved = _safe_file_path(bundle_dir, filename)
        except ValueError as exc:
            errors.append({"filename": filename, "error": str(exc)})
            continue

        # File existence
        if not resolved.is_file():
            errors.append({
                "filename": filename,
                "error": f"file not found at {resolved}",
            })
            continue

        # Hash check
        expected = (entry.get("sha256") or "").strip().lower()
        if expected:
            actual = _file_sha256(resolved)
            if actual != expected:
                errors.append({
                    "filename": filename,
                    "error": (
                        f"hash mismatch: expected {expected}, got {actual}"
                    ),
                })

    return errors if errors else None


# ------------------------------------------------------------------ record helpers


def _make_record(entry: dict, result: dict | None, job=None,
                 source_id: str = "", chunk_count: int = 0) -> dict:
    """Build a normalised source record from a bundle entry and ingest result.

    The record includes all the fields the registry expects: box_id,
    corpus, subject, source_id, filename, sha256, bytes, published_at,
    source_url, publisher, by (always "bridge"), state ("indexed"),
    and expires_at when the bundle supplies it.

    The corpus, subject and box come from the JOB, not from the file
    entry. A bundle names its corpus once, at the top level, and its
    entries only describe files. Reading them from the entry instead
    writes records with an empty corpus, and a source with no corpus
    belongs to no corpus - so the tab cannot list it and eviction
    cannot find it.

    The box is the job's RESOLVED box id. A record that says which
    appliance holds it is what makes attribution work; a record that
    says what the caller typed is not, because the caller may have
    typed a corpus name where a box id belonged.
    """
    job = job
    return vault_sources.source_record(
        box_id=(job.box if job else "") or entry.get("box_id") or "",
        corpus=(job.corpus if job else "") or entry.get("corpus") or "",
        subject=(job.subject if job else "") or entry.get("subject") or "",
        source_id=(source_id or entry.get("source_id")
                   or (result.get("source_id") if result else "") or ""),
        filename=entry.get("filename") or "",
        sha256=(result.get("sha256") if result and result.get("sha256")
                else (entry.get("sha256") or "")),
        bytes=entry.get("bytes") or 0,
        chunk_count=chunk_count,
        published_at=entry.get("published_at") or "",
        source_url=entry.get("source_url") or "",
        publisher=entry.get("publisher") or "",
        by="bridge",
        state="indexed",
        expires_at=entry.get("expires_at") or "",
        title=entry.get("title") or "",
        data_type=(getattr(job, "data_type", "") if job else "")
        or entry.get("data_type") or "",
        corpus_key=(getattr(job, "corpus_key", "") if job else "")
        or entry.get("corpus_key") or "",
    )


# ------------------------------------------------------------------ the job


class LoadJob:
    """State for one corpus load job.

    A job is identified by a string beginning with "load-". Its state
    moves from "running" to "done" or "failed" (or "cancelled") and
    carries a record of what was attempted, succeeded, conflicted, or
    failed.

    The job carries three things about the corpus it is building, and
    they are three different things:

    * ``corpus`` - the label the operator gave it. It is what the
      operator sees and what every record is attributed to.
    * ``corpus_key`` - the mesh's own name for that corpus, used in
      paths and in the registry's identity. It is derived from the
      label, so two labels never collide on disk.
    * ``data_type`` - the content type the operator picked, which
      decides how the passages are shaped.

    The box is the RESOLVED box id - the appliance that was actually
    chosen - not the text the caller typed. A caller that asks for
    "tiiny-b" gets that box; a caller that asks for a corpus gets
    the box that holds it.
    """

    def __init__(self, job_id: str, subject: str, corpus: str,
                 box: str, bundle: str,
                 corpus_key: str = "", data_type: str = "",
                 route: str = "") -> None:
        self.job_id = job_id
        self.subject = subject
        self.corpus = corpus
        self.corpus_key = corpus_key or vault_sources.corpus_key(corpus)
        self.data_type = data_type or vault_sources.DEFAULT_DATA_TYPE
        # The chunking rule this corpus's passages will have. It is
        # derived from the declared type here, once, so the load path
        # and the refresh path cannot pick different rules for the same
        # corpus.
        self.chunker = vault.chunker_for_type(self.data_type)
        # The route the load takes. Empty means "the runner decides",
        # and the runner decides by which seam was injected.
        self.route = route or ""
        # The route the load ACTUALLY took. A caller that asked for
        # nothing gets the typed route, and a job record that said
        # only what was asked for would leave the operator guessing
        # which path wrote their corpus.
        self.effective_route: str = ""
        # How many sources the appliance already held when the job
        # started. That is the size of the refusal, and it is what
        # makes a repeated load a no-op instead of a duplicate.
        self.known_sources = 0
        self.box = box
        self.bundle = bundle
        self.state: str = "running"
        self.attempted: int = 0
        self.succeeded: int = 0
        self.conflicts: int = 0
        self.failed: int = 0
        self.total: int = 0
        self.started_at: str = ""
        self.finished_at: str = ""
        self.elapsed_s: float = 0.0
        self.errors: list[dict] = []
        self._start_time: float = 0.0

    def to_dict(self) -> dict:
        """Return the serialisable record for this job."""
        return {
            "job_id": self.job_id,
            "state": self.state,
            "subject": self.subject,
            "corpus": self.corpus,
            "corpus_key": self.corpus_key,
            "data_type": self.data_type,
            "chunker": self.chunker,
            "route": self.route,
            "effective_route": self.effective_route,
            "known_sources": self.known_sources,
            "box": self.box,
            "bundle": self.bundle,
            "attempted": self.attempted,
            "succeeded": self.succeeded,
            "conflicts": self.conflicts,
            "failed": self.failed,
            "total": self.total,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "elapsed_s": round(self.elapsed_s, 3),
            "errors": self.errors,
        }


# ------------------------------------------------------------------ the runner


class LoadRunner:
    """Coordinate a corpus load job across the mesh.

    ``start()`` returns immediately with a "running" job. The actual
    ingestion runs on a background thread. An injectable ``ingest``
    callable lets tests avoid contacting a real appliance.

    The job record is written to disk after every file so a gateway
    restart does not lose the audit trail. The registry is updated
    via ``vault_sources.upsert_source()`` with ``allow_live=True``.

    :param base_url: The appliance URL (e.g. "http://<appliance-host>:5003").
    :param auth_key: The bearer token for the appliance.
    :param registry_path: Where to write the registry. When None the
        default registry path is used.
    :param clock: A zero-argument callable returning the current time
        as a float, for deterministic testing.
    :param ingest: An injectable ingest callable for the legacy route.
        When None, the real ``vault_upload.ingest_source`` is used. The
        injectable should accept (base_url, key, filename, content,
        source_id, timestamp) and return a result dict, raising a
        RuntimeError with an HTTP status prefix on failure.
    :param ingest_chunks: An injectable ingest callable for the typed
        route. It accepts (base_url, key, filename, chunks, source_id)
        and returns (result, status) the way the legacy injectable
        does. When None, the real ``vault_upload.ingest_chunks`` is
        used. It takes no timestamp because the appliance's add-batch
        item shape has no timestamp field: the publication date is kept
        in the mesh's registry record instead.
    :param source_index: An injectable reader for the source ids an
        appliance already holds. It accepts (base_url, key) and returns
        a dict of source_id -> source. When None, the real
        ``vault_catalog.source_id_index`` is used.
    :param allow_live: Whether to permit writes to the live registry
        path. The live-write guard in write_registry() refuses writes
        to the live path unless this is True.
    """

    def __init__(self, base_url: str = "", auth_key: str = "",
                 registry_path: str | None = None,
                 clock: Callable | None = None,
                 ingest: Callable | None = None,
                 ingest_chunks: Callable | None = None,
                 source_index: Callable | None = None,
                 allow_live: bool = False) -> None:
        self._base_url = base_url
        self._auth_key = auth_key
        self._registry_path = (
            Path(registry_path).expanduser() if registry_path else None
        )
        self._clock = clock or (lambda: time.time())
        self._ingest = ingest
        self._ingest_chunks = ingest_chunks
        self._source_index = source_index
        self._allow_live = allow_live
        self._jobs: dict[str, LoadJob] = {}
        self._lock = threading.Lock()
        self._persist_lock = threading.Lock()

    # -- public API --------------------------------------------------

    def start(self, subject: str, corpus: str, bundle_path: str,
              box_id: str = "", token: str = "",
              data_type: str = "", corpus_key: str = "",
              route: str = "") -> dict:
        """Start an asynchronous corpus load job.

        Validates the bundle before uploading anything. If validation
        fails the job goes to "failed" with descriptive errors and
        uploads nothing. Returns the job record immediately.

        ``box_id`` is the RESOLVED box - the appliance that was chosen,
        not the text the caller typed. The caller resolves it, because
        the resolution needs the mesh's own config and the job runs
        without it.

        ``corpus`` is the operator's label for the corpus. It is kept
        verbatim: it is what the operator sees and what every record
        this job writes is attributed to.

        ``data_type`` is the content type the operator picked. It
        decides the shape of the passages, so it travels with the job
        rather than being looked up again later.

        ``route`` is "typed" or "legacy". Empty means the runner picks:
        a job with an injected seam takes that seam's route, and a job
        with no seam takes the typed route, because the mesh owns the
        chunk shape.
        """
        if route and route not in ROUTES:
            raise ValueError(
                f"unknown load route: {route!r} "
                f"(expected one of {', '.join(ROUTES)})"
            )
        now_ts = self._clock()
        _sha_input = f"{subject}:{corpus}:{bundle_path}:{now_ts}".encode()
        job_id = f"load-{hashlib.sha1(_sha_input).hexdigest()[:12]}"

        job = LoadJob(job_id, subject, corpus, box_id, bundle_path,
                      corpus_key=corpus_key, data_type=data_type,
                      route=route)
        # The route the job will take, recorded on the job so the
        # operator can see which path wrote the corpus.
        job.effective_route = self.resolve_route(route)
        with self._lock:
            self._jobs[job_id] = job

        job.started_at = datetime.now(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%S%z"
        )
        job._start_time = now_ts

        # Validate before doing anything — no uploads on validation failure
        validation_errors = _validate_bundle(bundle_path)
        if validation_errors is not None:
            job.state = "failed"
            job.finished_at = datetime.now(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S%z"
            )
            job.errors = list(validation_errors)
            self._persist()
            return job.to_dict()

        # Read manifest for the file count
        manifest_raw = Path(bundle_path).read_text(encoding="utf-8")
        manifest = json.loads(manifest_raw)
        sources_list = manifest.get("sources", [])
        job.total = len(sources_list)

        # The refusal for the typed route, read once. A repeated load
        # must not duplicate every chunk, and /kb/add-batch never
        # answers 409, so the mesh has to know what is already indexed
        # before it writes anything.
        known_ids: dict = {}
        if self._route_for(job) == ROUTE_TYPED:
            try:
                known_ids = self._read_source_index()
            except Exception as exc:  # noqa: BLE001
                job.state = "failed"
                job.finished_at = datetime.now(timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%S%z"
                )
                job.errors = [{
                    "filename": "",
                    "error": (
                        "could not read the appliance's source list, so "
                        "the load cannot tell what is already indexed: "
                        f"{exc}"
                    ),
                }]
                self._persist()
                return job.to_dict()
            job.known_sources = len(known_ids)
        self._persist()

        # Kick off the background thread — start() returns immediately.
        # The target is the GUARDED wrapper, so an unexpected error
        # ends the job as "failed" instead of leaving it stuck at
        # "running" with no way to tell whether it is still working.
        thread = threading.Thread(
            target=self._run_ingest_guarded,
            args=(job, sources_list, known_ids),
            daemon=False,
        )
        thread.start()

        return job.to_dict()

    def job(self, job_id: str) -> dict | None:
        """Return the current record for one job, or None when unknown."""
        with self._lock:
            job = self._jobs.get(job_id)
            return job.to_dict() if job else None

    def jobs(self) -> list[dict]:
        """All job records, most recent first."""
        with self._lock:
            return [
                job.to_dict()
                for job in reversed(self._jobs.values())
            ]

    def wait(self, job_id: str, timeout: float = 60.0) -> dict | None:
        """Wait for a job to finish, then return its record.

        Returns None if the job_id is not found. When the timeout
        expires the last known state is returned.
        """
        deadline = self._clock() + timeout
        while True:
            record = self.job(job_id)
            if record is None:
                return None
            if record["state"] in ("done", "failed", "cancelled"):
                return record
            if self._clock() >= deadline:
                return record
            time.sleep(0.05)

    # -- internal ----------------------------------------------------

    def _persist(self) -> None:
        """Write the in-memory job list to disk, protected by lock.

        Uses a dedicated persist lock so concurrent background threads
        (multiple jobs) don't race on the same job file, and so the
        registry write in upsert_source doesn't deadlock against the
        jobs lock.
        """
        with self._persist_lock:
            with self._lock:
                records = [job.to_dict() for job in self._jobs.values()]
            job_file = _job_path(self._registry_path)
            _persist_jobs(records, job_file)

    def resolve_route(self, route: str = "") -> str:
        """Which route a load takes.

        An injected seam decides the route when there is one, because
        that is how a test asks for a route: the legacy seam means the
        legacy route, the typed seam means the typed route, and the
        typed seam wins when both are injected. A load with no seam
        takes the route it asked for, and a load that asked for
        nothing takes the typed route - the mesh owns the chunk shape,
        and a corpus loaded one way and refreshed another holds two
        shapes of passage for the same question.

        A route that is not one of the two is refused, not quietly
        turned into the typed route. A caller who asked for a route
        that does not exist and got one anyway has no way to tell, and
        the corpus would be chunked by a rule nobody chose.

        The answer is a pure function of the runner and the request,
        so it can be asked without starting a job.
        """
        if self._ingest_chunks is not None:
            return ROUTE_TYPED
        if self._ingest is not None:
            return ROUTE_LEGACY
        if not route:
            return ROUTE_TYPED
        if route not in ROUTES:
            raise ValueError(
                f"unknown load route: {route!r} "
                f"(expected one of {', '.join(ROUTES)})"
            )
        return route

    def _route_for(self, job: LoadJob) -> str:
        """Which route this job takes."""
        return self.resolve_route(job.route)

    def _read_source_index(self) -> dict:
        """The source ids an appliance already holds.

        One paginated walk of the general source list, read once per
        job. The general list and not the file list: a source written
        through /kb/add-batch is a memory, and memories never appear
        in /kb/sources/files.
        """
        if self._source_index is not None:
            return self._source_index(self._base_url, self._auth_key)
        from . import vault_catalog
        return vault_catalog.source_id_index(self._base_url, self._auth_key)

    def _run_ingest_guarded(self, job: LoadJob, sources_list: list[dict],
                            known_ids: dict | None = None) -> None:
        """Run the ingest, and make sure the job always ends.

        A job that dies in the background without a terminal state looks
        exactly like a job that is still running. The operator has no
        way to tell the difference, so an unexpected error is recorded
        and the job is marked failed.
        """
        try:
            self._run_ingest(job, sources_list, known_ids)
        except BaseException as exc:  # noqa: BLE001
            job.state = "failed"
            job.finished_at = datetime.now(timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S%z"
            )
            job.errors.append({
                "filename": "",
                "error": f"the load stopped: {type(exc).__name__}: {exc}",
            })
            try:
                self._persist()
            except OSError:
                pass

    def _run_ingest(self, job: LoadJob, sources_list: list[dict],
                    known_ids: dict | None = None) -> None:
        """Background thread: ingest each file, record it, persist.

        Each file is ingested through the route this job takes. A file
        that is already there counts as "conflicts", not "failed" -
        whether the appliance says so with a 409 or the mesh says so
        with the source-id index. Any other error increments "failed"
        and is recorded but does not stop the rest of the job.

        After each file, the registry and the job record are written
        to disk so a crash mid-load leaves an accurate picture.
        """
        from . import vault_upload

        bundle_dir = Path(job.bundle).resolve().parent
        route = self._route_for(job)
        known_ids = known_ids if known_ids is not None else {}

        for entry in sources_list:
            if not isinstance(entry, dict):
                continue

            filename = entry.get("filename") or ""
            if not filename:
                job.attempted += 1
                job.failed += 1
                job.errors.append({
                    "filename": "", "error": "missing filename"
                })
                self._persist()
                continue

            job.attempted += 1

            source_id = entry.get("source_id") or ""
            timestamp = entry.get("published_at")
            result: dict | None = None
            status_code: int = 200
            ingest_error: Exception | None = None
            chunk_count = 0
            skipped = False

            try:
                # The read is inside the try on purpose. A bundle file
                # that has gone missing is a failed FILE, not a failed
                # JOB: the rest of the corpus must still load. Reading it
                # outside would kill the whole background thread and leave
                # the job stuck at "running" with nothing to show for it.
                resolved = _safe_file_path(bundle_dir, filename)
                content = resolved.read_bytes()
                if route == ROUTE_TYPED:
                    # The source id is the mesh's own: the same file
                    # always has the same id, on every appliance, so a
                    # re-load recognises what it wrote last time.
                    #
                    # It is derived from the BASENAME, the same string
                    # that goes to the appliance as the speaker. A
                    # bundle may carry "reports/2026/q1.md"; the
                    # appliance stores that passage as a memory with
                    # no filename at all, and a refresh of the same
                    # corpus on the box derives its id from the flat
                    # name in the staging directory. Deriving it from
                    # the bundle-relative path would give one file two
                    # ids - one here, one there - and a corpus loaded
                    # from a bundle and later refreshed would hold
                    # every passage twice.
                    source_id = (source_id
                                 or vault_upload.source_id_for(
                                     os.path.basename(filename)))
                    if source_id in known_ids:
                        # Already indexed. /kb/add-batch appends and
                        # never answers 409, so this check IS the
                        # refusal. The record still gets written, the
                        # way a 409 on the legacy route writes one:
                        # the corpus is attributed to the mesh either
                        # way, and a source with no record cannot be
                        # refreshed or evicted.
                        skipped = True
                        # The appliance knows how many passages it
                        # holds, and says so in the source list. A
                        # record that said zero would be a lie about a
                        # source that is there with a hundred passages
                        # in it, so the appliance's own count is kept.
                        known = known_ids.get(source_id) or {}
                        chunk_count = int(known.get("chunk_count") or 0)
                        result = {
                            "source_id": source_id,
                            "filename": filename,
                            "sha256": entry.get("sha256") or "",
                            "bytes": entry.get("bytes") or 0,
                        }
                    else:
                        chunks = vault_ingest.chunk_text(
                            content.decode("utf-8", errors="replace"),
                            job.chunker,
                            os.path.basename(filename),
                        )
                        chunk_count = len(chunks)
                        if not chunks:
                            # Nothing to write. A file whose content
                            # yields no passages - an empty file, or a
                            # file the declared rule finds nothing in
                            # - is not an error, and it is not a reason
                            # to send the appliance a batch with
                            # nothing in it and then finalize a source
                            # that holds no passages. The record is
                            # still written, with a count of zero, so
                            # the corpus's inventory stays honest.
                            result = {
                                "source_id": source_id,
                                "filename": filename,
                                "sha256": entry.get("sha256") or "",
                                "bytes": entry.get("bytes") or 0,
                            }
                        elif self._ingest_chunks is not None:
                            result, status_code = self._ingest_chunks(
                                self._base_url, self._auth_key,
                                os.path.basename(filename), chunks,
                                source_id=source_id,
                            )
                        else:
                            result = vault_upload.ingest_chunks(
                                self._base_url, self._auth_key,
                                os.path.basename(filename), chunks,
                                source_id=source_id,
                            )
                            status_code = 200
                        known_ids[source_id] = {"source_id": source_id}
                elif route == ROUTE_LEGACY and not content.strip():
                    # A file with no content in it has no passages to
                    # store. The legacy route hands the whole file to
                    # the appliance, and the appliance answers an empty
                    # document with HTTP 400 - which the loader counts
                    # as a FAILED file.
                    #
                    # So a bundle holding one empty file could never
                    # finish cleanly: every attempt fails the same way,
                    # and the job can never be "done with nothing left
                    # over". A retry could never clear it either,
                    # because the file stays empty.
                    #
                    # The typed route decides this for itself - it
                    # chunks the file on the mesh, and an empty markdown
                    # file still has its title - so the legacy route
                    # must not touch the typed route's behaviour. It
                    # only stops itself sending a document with nothing
                    # in it.
                    #
                    # The file is recorded, with a count of zero, so the
                    # corpus's inventory stays honest - and it is not
                    # counted as a failure, because nothing went wrong.
                    result = {
                        "source_id": (source_id
                                      or vault_upload.source_id_for(
                                          os.path.basename(filename))),
                        "filename": filename,
                        "sha256": entry.get("sha256") or "",
                        "bytes": entry.get("bytes") or 0,
                    }
                    chunk_count = 0
                    status_code = 200
                elif self._ingest is not None:
                    result, status_code = self._ingest(
                        self._base_url, self._auth_key,
                        filename, content,
                        source_id=source_id or None,
                        timestamp=timestamp,
                    )
                else:
                    result = vault_upload.ingest_source(
                        self._base_url, self._auth_key,
                        filename, content,
                        source_id=source_id or None,
                        timestamp=timestamp,
                    )
                    status_code = 200
            except Exception as exc:
                ingest_error = exc
                _maybe_status = self._status_from_exception(exc)
                status_code = _maybe_status if _maybe_status else 500

            # Classify the result
            is_409 = (status_code == 409)
            is_error = (
                not is_409
                and (ingest_error is not None or status_code >= 400)
            )

            if skipped:
                # Already there, and the mesh knew it before it wrote
                # anything. The appliance's own 409 carries the same
                # meaning on the legacy route, so both count the same.
                job.conflicts += 1
            elif is_409:
                # Conflict means "already there" — correct behaviour
                job.conflicts += 1
                result = {
                    "source_id": (source_id
                                  or vault_upload.source_id_for(filename)),
                    "filename": filename,
                    "sha256": entry.get("sha256") or "",
                    "bytes": entry.get("bytes") or 0,
                }
            elif is_error:
                job.failed += 1
                job.errors.append({
                    "filename": filename,
                    "error": (
                        f"{type(ingest_error).__name__}: {ingest_error}"
                    ),
                })
            else:
                job.succeeded += 1

            # Write the registry record for this file.
            # upsert_source reads the target file via read_registry()
            # when no registry dict is given, but read_registry()
            # defaults to the live registry. So we read the target
            # file explicitly and pass it as the registry, so each
            # upsert starts from the right base state.
            if result is not None:
                record = _make_record(entry, result, job,
                                      source_id=source_id,
                                      chunk_count=chunk_count)
                reg_path = (
                    self._registry_path
                    or vault_sources.registry_path()
                )
                try:
                    existing = vault_sources.read_registry(path=reg_path)
                    vault_sources.upsert_source(
                        record, registry=existing,
                        path=reg_path,
                        allow_live=self._allow_live,
                    )
                except (OSError, ValueError) as exc:
                    # The upload landed but the registry write did not.
                    # That is a real problem - a source with no record is
                    # unattributable and undeletable - so it is reported
                    # rather than swallowed, and the job continues.
                    job.errors.append({
                        "filename": filename,
                        "error": f"the source landed but was not recorded: {exc}",
                    })

            # Persist job progress after every file. A persist failure
            # is recorded, not fatal: the job's real record is the
            # registry, and a job that dies on a missing directory
            # leaves the operator with no progress at all.
            try:
                self._persist()
            except OSError as exc:
                job.errors.append({
                    "filename": filename,
                    "error": f"could not persist job progress: {exc}",
                })

        # Job complete
        end = self._clock()
        job.state = "done"
        job.finished_at = datetime.now(timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%S%z"
        )
        job.elapsed_s = round(end - job._start_time, 3)
        try:
            self._persist()
        except OSError:
            pass

    def _status_from_exception(self, exc: Exception) -> int | None:
        """Extract an HTTP status code from an exception, if present."""
        if isinstance(exc, RuntimeError):
            msg = str(exc)
            if msg.startswith("HTTP "):
                rest = msg.split(":", 1)[0].replace("HTTP ", "").strip()
                try:
                    return int(rest)
                except ValueError:
                    pass
        return None
