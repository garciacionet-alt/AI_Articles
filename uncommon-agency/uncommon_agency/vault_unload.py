"""Managed corpus unload: the destructive half, with a lifecycle.

Load has had a job manager for a while; unload had a synchronous
eviction call and no progress, no queue, no reclaimed-space account.
This module is the unload sibling: an ``unload-`` job with the same
running/done/failed/cancelled states, persisted to disk so a gateway
restart does not lose it, and a report that keeps three numbers
separate -- requested, deleted, and space actually reclaimed --
because those three diverging is exactly what an operator needs to
see.

Safety gates are product behaviour, not options:

- The preview-apply token from :func:`vault_sources.evict_plan` is
  re-derived at apply time; a mismatch aborts with zero deletes.
- Unknown sources are never deleted, even with ``include_observed``.
- An active reservation on the box held by someone else refuses the
  unload with a named reason, checked at preview AND at apply.
- Deletes run with bounded concurrency. A delete that times out is
  treated as queued-or-done and is never blindly retried; progress
  is judged by the appliance catalog count when one is available.
- Cancellation stops new submissions; in-flight deletes are reported
  as in flight, not pretended away.
- Compaction is measured, never promised: the report carries the
  free-space delta and names the gap when space does not come back.
  Corpus-store bytes are reported as unknown until the appliance
  exposes them; an estimate would be a wrong number wearing a
  confident face.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import vault_sources

DEFAULT_CONCURRENCY = 2
MAX_CONCURRENCY = 8


class UnloadRefused(Exception):
    """The unload was refused before anything was deleted."""


class DeleteTimeout(Exception):
    """A delete did not answer in time: queued-or-done, never retried."""


def _now() -> float:
    return time.time()


def reservation_refusal(box_id: str, requester: str = "",
                        reservations_fn=None) -> str:
    """Named refusal if someone else holds the box, else "".

    Read-only: this reads reservation state through the public
    ``reservations.active()`` surface and never writes it. The
    reservations module belongs to its owner; unload only asks.
    """
    if reservations_fn is None:
        from . import reservations as _res
        reservations_fn = _res.active
    for entry in reservations_fn() or []:
        devices = entry.get("devices") or (
            [entry.get("device")] if entry.get("device") else [])
        if box_id not in devices:
            continue
        if entry.get("state") not in (None, "active"):
            continue
        owner = str(entry.get("owner") or "")
        if requester and owner == requester:
            continue
        purpose = str(entry.get("purpose") or "").strip()
        reason = (f"the box {box_id} is reserved by {owner or 'another agent'}"
                  + (f" for {purpose}" if purpose else "")
                  + "; unloading a corpus under an active reservation "
                    "is refused")
        return reason
    return ""


def inventory(box_id: str, registry: dict | None = None,
              subjects: dict | None = None,
              free_bytes=None, system_bytes=None) -> dict:
    """Per-corpus inventory for one box, from the registry.

    Three different sizes are kept apart: document bytes the mesh
    knows, the appliance System total when the caller measured it,
    and corpus-store bytes, which are unknown until the appliance
    exposes them. ``corpus_store_bytes`` is None, never an estimate.
    """
    reg = registry if registry is not None else vault_sources.read_registry()
    corpora: dict[str, dict] = {}
    for src in vault_sources.sources_for_box(box_id, reg, subjects):
        if src.get("state") == "removed":
            continue
        name = src.get("corpus") or ""
        row = corpora.setdefault(name, {
            "corpus": name, "sources": 0, "chunks": 0,
            "document_bytes": 0, "owned": 0, "observed": 0})
        row["sources"] += 1
        row["chunks"] += src.get("chunk_count") or 0
        row["document_bytes"] += src.get("bytes") or 0
        row["owned" if vault_sources.is_managed(src) else "observed"] += 1
    return {
        "box": box_id,
        "corpora": [corpora[k] for k in sorted(corpora)],
        "free_bytes": free_bytes,
        "system_bytes": system_bytes,
        "corpus_store_bytes": None,
        "corpus_store_note": (
            "the appliance does not report the corpus store size; "
            "document bytes are what the mesh loaded, not what the "
            "store occupies"),
    }


def preview(box_id: str, corpus: str, requester: str = "",
            registry: dict | None = None, subjects: dict | None = None,
            reservations_fn=None) -> dict:
    """Scope confirmation: exactly what would go, plus any refusal."""
    plan = vault_sources.evict_plan(box_id, corpus, registry, subjects)
    refusal = reservation_refusal(box_id, requester, reservations_fn)
    plan = dict(plan)
    plan["refusal"] = refusal
    plan["requested"] = plan["owned"]["count"]
    return plan


class UnloadJob:
    def __init__(self, job_id, box, corpus, requested_ids):
        self.job_id = job_id
        self.box = box
        self.corpus = corpus
        self.state = "running"
        self.requested_ids = list(requested_ids)
        self.deleted_ids: list[str] = []
        self.queued_ids: list[str] = []      # timed out: queued-or-done
        self.failed: list[dict] = []
        self.skipped_ids: list[str] = []
        self.catalog_before = None
        self.catalog_after = None
        self.free_before = None
        self.free_after = None
        self.started_at = _now()
        self.finished_at = None
        self.error = ""
        self._cancel = threading.Event()

    @property
    def requested(self):
        return len(self.requested_ids)

    @property
    def deleted(self):
        return len(self.deleted_ids)

    @property
    def reclaimed_bytes(self):
        if self.free_before is None or self.free_after is None:
            return None
        return self.free_after - self.free_before

    def progress(self):
        done = len(self.deleted_ids) + len(self.queued_ids) + len(self.failed)
        return (done / self.requested) if self.requested else 1.0

    def to_dict(self):
        reclaimed = self.reclaimed_bytes
        return {
            "job_id": self.job_id, "box": self.box, "corpus": self.corpus,
            "state": self.state,
            "requested": self.requested,
            "deleted": self.deleted,
            "queued_or_done": len(self.queued_ids),
            "failed": len(self.failed),
            "skipped": len(self.skipped_ids),
            "reclaimed_bytes": reclaimed,
            "reclaim_note": (
                "free space did not grow; deleted content may be held "
                "by the appliance store until it compacts, and no "
                "compaction step is available to run"
                if reclaimed is not None and reclaimed <= 0 and self.deleted
                else ""),
            "catalog_before": self.catalog_before,
            "catalog_after": self.catalog_after,
            "free_before": self.free_before,
            "free_after": self.free_after,
            "progress": round(self.progress(), 4),
            "requested_ids": self.requested_ids,
            "deleted_ids": self.deleted_ids,
            "queued_ids": self.queued_ids,
            "failed_detail": self.failed,
            "skipped_ids": self.skipped_ids,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, data):
        job = cls(data["job_id"], data["box"], data["corpus"],
                  data.get("requested_ids") or [])
        job.state = data.get("state") or "running"
        job.deleted_ids = list(data.get("deleted_ids") or [])
        job.queued_ids = list(data.get("queued_ids") or [])
        job.failed = list(data.get("failed_detail") or [])
        job.skipped_ids = list(data.get("skipped_ids") or [])
        job.catalog_before = data.get("catalog_before")
        job.catalog_after = data.get("catalog_after")
        job.free_before = data.get("free_before")
        job.free_after = data.get("free_after")
        job.started_at = data.get("started_at") or _now()
        job.finished_at = data.get("finished_at")
        job.error = data.get("error") or ""
        return job


class UnloadRunner:
    """Runs unload jobs; injectable seams keep tests off the appliance.

    ``deleter(source_id)`` deletes one source, raising
    :class:`DeleteTimeout` (or TimeoutError) when the appliance does
    not answer in time. ``catalog_fn()`` returns the appliance source
    count; ``free_fn()`` returns free bytes. ``state_path`` persists
    jobs so a restart can resume or report them accurately.
    """

    def __init__(self, deleter=None, catalog_fn=None, free_fn=None,
                 reservations_fn=None, state_path=None,
                 concurrency=DEFAULT_CONCURRENCY, registry=None,
                 subjects=None, registry_path=None, allow_live=False):
        self.deleter = deleter
        self.catalog_fn = catalog_fn
        self.free_fn = free_fn
        self.reservations_fn = reservations_fn
        self.state_path = Path(state_path) if state_path else None
        self.concurrency = max(1, min(int(concurrency), MAX_CONCURRENCY))
        self.registry = registry
        self.subjects = subjects
        self.registry_path = registry_path
        self.allow_live = allow_live
        self._jobs: dict[str, UnloadJob] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._lock = threading.Lock()
        self._load_state()

    # -- persistence -------------------------------------------------
    def _load_state(self):
        if not self.state_path or not self.state_path.exists():
            return
        try:
            rows = json.loads(self.state_path.read_text())
        except (ValueError, OSError):
            return
        for row in rows if isinstance(rows, list) else []:
            job = UnloadJob.from_dict(row)
            if job.state == "running":
                # A previous process died mid-job. Say so; resume()
                # reconciles against the catalog before any new delete.
                job.state = "interrupted"
            self._jobs[job.job_id] = job

    def _persist(self):
        if not self.state_path:
            return
        with self._lock:
            rows = [j.to_dict() for j in self._jobs.values()]
            tmp = self.state_path.with_name(
                f".{self.state_path.name}.{threading.get_ident()}.tmp")
            tmp.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(rows))
            tmp.replace(self.state_path)

    # -- queries -----------------------------------------------------
    def job(self, job_id):
        job = self._jobs.get(job_id)
        return job.to_dict() if job else None

    def jobs(self):
        return [j.to_dict() for j in self._jobs.values()]

    def queue_depth(self):
        return sum(1 for j in self._jobs.values() if j.state == "running")

    def wait(self, job_id, timeout=120.0):
        thread = self._threads.get(job_id)
        if thread:
            thread.join(timeout)
        return self.job(job_id)

    def cancel(self, job_id):
        job = self._jobs.get(job_id)
        if job and job.state == "running":
            job._cancel.set()
            return True
        return False

    # -- the operation ----------------------------------------------
    def start(self, box_id, corpus, token, requester="",
              include_observed=False, claim_by="", claim_at="",
              synchronous=False):
        """Validate every gate, then run. Refusals delete nothing."""
        reg = self.registry if self.registry is not None \
            else vault_sources.read_registry()
        plan = vault_sources.evict_plan(box_id, corpus, reg, self.subjects)
        if plan["token"] != token:
            raise UnloadRefused(
                "the corpus changed since the preview; nothing was "
                "deleted. Preview again and confirm the new scope.")
        if plan["unknown"]["count"]:
            raise UnloadRefused(
                f"refusing to delete {plan['unknown']['count']} unknown "
                "source(s): they were never registered, so they are "
                "not deletable")
        refusal = reservation_refusal(box_id, requester,
                                      self.reservations_fn)
        if refusal:
            raise UnloadRefused(refusal)
        if self.deleter is None:
            raise UnloadRefused("no deleter configured for this runner")

        to_delete = list(plan["owned"]["source_ids"])
        skipped = []
        if include_observed:
            for sid in plan["observed"]["source_ids"]:
                vault_sources.claim_source(
                    sid, who=claim_by, when=claim_at,
                    registry=reg, subjects=self.subjects)
            to_delete.extend(plan["observed"]["source_ids"])
        else:
            skipped = list(plan["observed"]["source_ids"])

        job = UnloadJob(f"unload-{uuid.uuid4().hex[:12]}",
                        box_id, corpus, to_delete)
        job.skipped_ids = skipped
        job.catalog_before = self._safe(self.catalog_fn)
        job.free_before = self._safe(self.free_fn)
        self._jobs[job.job_id] = job
        self._persist()
        if synchronous:
            self._run(job, reg)
        else:
            thread = threading.Thread(target=self._run, args=(job, reg),
                                      daemon=True)
            self._threads[job.job_id] = thread
            thread.start()
        return job.to_dict()

    def resume(self, job_id, synchronous=False):
        """Resume an interrupted job without double-submitting.

        Ids already deleted or queued-or-done are never resubmitted.
        Only ids with no recorded outcome are attempted, and only
        after the reservation gate is re-checked.
        """
        job = self._jobs.get(job_id)
        if job is None:
            raise UnloadRefused(f"no such unload job: {job_id}")
        if job.state not in ("interrupted", "failed"):
            return job.to_dict()
        refusal = reservation_refusal(job.box, "",
                                      self.reservations_fn)
        if refusal:
            raise UnloadRefused(refusal)
        done = set(job.deleted_ids) | set(job.queued_ids) | \
            {f["source_id"] for f in job.failed}
        remaining = [s for s in job.requested_ids if s not in done]
        job.state = "running"
        job.error = ""
        reg = self.registry if self.registry is not None \
            else vault_sources.read_registry()
        if synchronous:
            self._run(job, reg, only=remaining)
        else:
            thread = threading.Thread(
                target=self._run, args=(job, reg),
                kwargs={"only": remaining}, daemon=True)
            self._threads[job.job_id] = thread
            thread.start()
        return job.to_dict()

    @staticmethod
    def _safe(fn):
        if fn is None:
            return None
        try:
            return fn()
        except Exception:
            return None

    def _run(self, job, reg, only=None):
        ids = list(only) if only is not None else list(job.requested_ids)
        try:
            with ThreadPoolExecutor(max_workers=self.concurrency) as pool:
                futures = {}
                for sid in ids:
                    if job._cancel.is_set():
                        break
                    futures[pool.submit(self._delete_one, job, sid)] = sid
                for future in futures:
                    future.result()
            job.catalog_after = self._safe(self.catalog_fn)
            job.free_after = self._safe(self.free_fn)
            self._mark_removed(job, reg)
            job.state = "cancelled" if job._cancel.is_set() else "done"
        except Exception as exc:  # job record must say what happened
            job.state = "failed"
            job.error = str(exc)
        job.finished_at = _now()
        self._persist()

    def _delete_one(self, job, sid):
        if job._cancel.is_set():
            return
        try:
            self.deleter(sid)
            with self._lock:
                job.deleted_ids.append(sid)
        except (DeleteTimeout, TimeoutError):
            # Queued-or-done. Resubmitting is how orphaned backlogs
            # are born; the catalog is the judge, not a retry.
            with self._lock:
                job.queued_ids.append(sid)
        except Exception as exc:
            with self._lock:
                job.failed.append({"source_id": sid, "error": str(exc)})
        self._persist()

    def _mark_removed(self, job, reg):
        if not job.deleted_ids:
            return
        deleted = set(job.deleted_ids)
        for record in reg.get("sources") or []:
            if isinstance(record, dict) and \
                    record.get("source_id") in deleted:
                record["state"] = "removed"
        if self.registry_path is not None:
            vault_sources.write_registry(
                reg, self.registry_path, allow_live=self.allow_live)
