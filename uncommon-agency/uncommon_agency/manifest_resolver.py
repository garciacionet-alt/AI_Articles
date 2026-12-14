"""The manifest, resolved against the live estate.

**The rule.** A manifest entry says a model is a CANDIDATE for a class
of work. The live catalogue says whether this particular appliance can
serve it right now. The candidate is offered only where both agree,
and each candidate carries the TARGET's actual state - present or
downloaded, resident or not, the runnable tri-state and its reason,
the context window, and the NPU share.

**Why the intersection happens at read time.** A manifest is a snapshot.
A device's catalogue is live: it changes when the Model Store updates,
when a model is loaded or unloaded, and when a TiinyOS upgrade changes
what a box can run. Baking the intersection into the manifest would
make it wrong within minutes. So the manifest is data, and this module
is the reading of it against the estate as it is NOW.

**What the resolver never does.**

- It never guesses. A live model that no class claims is reported as
  `uncategorized` - offered, because the live catalogue is the
  authority on what a device can serve, but never sorted into a class
  on the device's behalf.
- It never overrides a device. If the catalogue says a model cannot
  run, it is not a candidate, whatever the manifest says.
- It never authorises anything. Membership in a class is not consent
  to a cloud fallback, to model churn, or to a substitution outside an
  authorised intent candidate set. The resolver produces a SET; what a
  caller does with it is the caller's business, and the mesh enforces
  the rest.
"""

from __future__ import annotations

from . import manifest as MANIFEST


def _runnable_state(row):
    """The catalogue's runnable tri-state for one row.

    **The catalogue's own answer is the authority.** The mesh computes
    `runnable` and `runnable_reason` with full knowledge of the
    target - its `unsupported_models` list, its failed starts, the
    model's own status. So this reads those rather than re-deriving
    them from the status string, because a re-derivation would lose
    exactly the two reasons that need a decision rather than a
    download: `unsupported_os` and `refused_start`.

    `true` is proven running, `null` is on disk and never started (the
    mesh can load it, and the capacity floor decides whether it fits),
    and `false` is refused before, unsupported, or absent. The reason
    travels with the answer, because "cannot run" without a reason is
    not something an operator can act on.
    """
    if row is None:
        return False, "not in this target's catalogue"
    # The mesh's own answer, when it is there.
    if "runnable" in row:
        value = row.get("runnable")
        reason = row.get("runnable_reason") or ""
        if not reason:
            reason = {True: "running", None: "on disk, not started",
                      False: "cannot run here"}.get(value, "unknown")
        return value, reason
    # A row from somewhere else - a fixture, or a catalogue that does
    # not compute the tri-state. Fall back to the status.
    status = str(row.get("status") or "")
    if status == "running":
        return True, "running"
    if status == "downloaded":
        return None, "on disk, not started"
    if status == "available":
        return True, "available"
    return False, "not available (%s)" % (status or "unknown status")


def resolve(rows_by_target, overrides=None):
    """Resolve the manifest against the live catalogue.

    ``rows_by_target`` maps a target id to that target's catalogue
    rows - the same shape ``mesh.catalogue()`` reports.

    ``overrides`` is the operator's own curation: what
    ``manifest_overrides`` reads. It wins over the shipped manifest in
    every direction - a class it drops is gone, a model it adds is
    present, an order it gives is the order.

    Returns a dict shaped for a harness to consume:

    ``version``
        The manifest version, so a reader can tell what it was given.
    ``provenance``
        The label, including that the figures can go stale and the
        live catalogue wins.
    ``source_date``
        The date the curation was made.
    ``categories``
        Per class: the ordered candidates, each with its target's
        actual state, plus the models that class names but no target
        can currently serve.
    ``uncategorized``
        Live models that no class claims, per target, with their state.
    """
    overrides = overrides or {}
    cats = MANIFEST.categories()

    # The operator's curation is applied FIRST, so the manifest the
    # resolver works from is the one the operator asked for.
    for name in overrides.get("drop_categories") or ():
        cats.pop(name, None)
    for name, models in (overrides.get("categories") or {}).items():
        if models is None:
            continue
        cats[name] = tuple(models)
    disabled = set(overrides.get("disable") or ())

    # Which target can serve which model, and how it stands right now.
    per_target = {}
    for target_id, rows in (rows_by_target or {}).items():
        by_model = {}
        for row in rows or ():
            model = row.get("target_model_id") or row.get("model_id")
            if not model:
                continue
            by_model[model] = row
        per_target[target_id] = by_model

    live_models = []
    for by_model in per_target.values():
        for model in by_model:
            if model not in live_models:
                live_models.append(model)

    out_categories = {}
    for name, models in cats.items():
        candidates = []
        missing = []
        for model in models:
            if model in disabled:
                continue
            # A candidate that NO target has is named as missing rather
            # than dropped: the operator curated it, so they should be
            # told it is not here.
            holders = [t for t, by_model in per_target.items()
                       if model in by_model]
            if not holders:
                missing.append({"model": model, "reason": "not on any target"})
                continue
            for target_id in sorted(holders):
                row = per_target[target_id][model]
                runnable, reason = _runnable_state(row)
                candidates.append({
                    "target": target_id,
                    "model": model,
                    "runnable": runnable,
                    "reason": reason,
                    "resident": str(row.get("status") or "") == "running",
                    "status": row.get("status") or "",
                    "context_window": row.get("context_window"),
                    "npu_usage": row.get("npu_usage"),
                })
        out_categories[name] = {
            "candidates": candidates,
            "unavailable": missing,
        }

    # The live models that no class claims. Offered, because the live
    # catalogue is the authority on what a device can serve - but never
    # sorted into a class.
    uncat = []
    for model in MANIFEST.uncategorized(live_models):
        for target_id in sorted(per_target):
            if model not in per_target[target_id]:
                continue
            row = per_target[target_id][model]
            runnable, reason = _runnable_state(row)
            uncat.append({
                "target": target_id,
                "model": model,
                "runnable": runnable,
                "reason": reason,
                "resident": str(row.get("status") or "") == "running",
                "status": row.get("status") or "",
                "context_window": row.get("context_window"),
                "npu_usage": row.get("npu_usage"),
            })

    return {
        "version": MANIFEST.MANIFEST_VERSION,
        "source_date": MANIFEST.MANIFEST_SOURCE_DATE,
        "provenance": MANIFEST.MANIFEST_PROVENANCE,
        "categories": out_categories,
        "uncategorized": uncat,
        "overrides_applied": bool(overrides),
    }


def candidate_set(resolved, category):
    """The ordered candidate list for one class, as intent candidates.

    **The shape the intent contract wants:** a list of
    ``{"target": ..., "model": ...}`` pairs. So a harness that reads
    this does not have to translate anything - it names the class it
    wants and sends the set, and the mesh walks it.

    Only candidates the catalogue says are runnable are offered. A
    `null` (on disk, never started) IS offered - the mesh can load it,
    and the capacity floor decides whether it fits - because refusing
    it here would hide a model the device could serve.

    The order is the manifest's order, which is a preference. The mesh
    may reorder within it (a resident model beats a load), and says so
    in the route when it does.
    """
    if category in MANIFEST.SPECIAL_CATEGORIES:
        return []
    entry = (resolved.get("categories") or {}).get(category) or {}
    out = []
    for cand in entry.get("candidates") or ():
        if cand.get("runnable") is False:
            continue
        out.append({"target": cand["target"], "model": cand["model"]})
    return out


def doctor_report(resolved, rows_by_target):
    """What the doctor reports about the manifest.

    Three things an operator needs and cannot otherwise get:

    - **the manifest version**, so they know what curation they have;
    - **live models no class claims**, so they can categorise them or
      leave them alone knowingly;
    - **manifest models on no target**, so a curated model that is not
      here does not look like a mistake in the manifest rather than a
      gap in the estate.
    """
    live_models = []
    for rows in (rows_by_target or {}).values():
        for row in rows or ():
            model = row.get("target_model_id") or row.get("model_id")
            if model and model not in live_models:
                live_models.append(model)

    unknown = list(MANIFEST.uncategorized(live_models))

    missing = []
    for name, entry in (resolved.get("categories") or {}).items():
        for item in entry.get("unavailable") or ():
            missing.append({"category": name, "model": item["model"],
                            "reason": item.get("reason")})

    return {
        "version": resolved.get("version"),
        "source_date": resolved.get("source_date"),
        "provenance": resolved.get("provenance"),
        "unknown_live_models": unknown,
        "manifest_models_missing_from_all_targets": missing,
        "overrides_applied": bool(resolved.get("overrides_applied")),
    }
