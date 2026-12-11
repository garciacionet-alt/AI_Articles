#!/usr/bin/env python3
"""Uninstall: the operator-facing counterpart to what the mesh installs.

The mesh puts three kinds of thing on an appliance and keeps a note of
them: **corpora** it loaded into a box's knowledge base, **models** it
downloaded into a box's store, and **its own registry records** of both.
An uninstall removes them. This module is the mechanism; the policy
about which metadata survives is a parameter, documented below, and its
default is KEEP.

**Why this is a separate module and not a flag on the unload engine.**
``vault_unload`` is the engine that removes a corpus: it re-derives the
plan, re-checks the reservation, deletes with bounded concurrency,
records a job, and reports honestly about space. That engine removes one
corpus on one box. An uninstall is the operator's verb over the whole
estate, and its job is to make the *scope* explicit and the *refusals*
loud. So this module owns scope, refusal, backup and reporting, and
**delegates every removal to the engine** rather than growing a second
set of deletion rules. Where the two overlap, the engine's rules win.

**Seven properties, each of which is a way this tool could destroy
something it should not have.** They are enforced in code, not in
prose, and :func:`plan` reports which one refused what:

1. **Nothing is removed without an explicit scope.** A box alone is not
   a scope, and a corpus alone is not a scope - a corpus only means
   something on a box. There is deliberately **no "remove everything"
   flag**: an operator who cannot name what goes has not decided what
   goes.
2. **A source nobody has seen is never removable.** This is the
   registry's own rule (:func:`vault_sources.may_delete`), not one
   invented here. The plan asks it about every id it intends to remove
   and refuses the whole corpus if any id is refused - a silent skip
   would be an uninstall that quietly removed less than it said.
3. **Records are marked, never deleted.** A removed source keeps its
   record with ``state: "removed"``. Those rows are the audit trail of
   what the mesh once owned, and an uninstall that erased its own
   history could not be audited afterwards. This module never calls
   :func:`vault_sources.forget_source`; the engine's own marking is the
   only way a record changes state here.
4. **The ledger and the audit survive.** They are the record of what the
   mesh did, so removing the mesh's artefacts must not remove the
   evidence. This module only ever *appends* to the ledger, and the
   registry backup it takes is kept, not rotated away.
5. **A box somebody holds must not be touched.** The refusal comes from
   :func:`vault_unload.reservation_refusal`, which reads the
   reservations module through its public surface. This module does not
   invent a second reservation rule, and it checks at plan **and** at
   apply - a reservation taken between the two is exactly the case the
   second check exists for.
6. **Dry run by default; --apply is explicit.** :func:`plan` writes
   nothing, deletes nothing and calls no appliance. :func:`apply`
   copies the registry to a timestamped sibling **before** the first
   write and reports the path, so a restore is a copy back rather than
   a reconstruction.
7. **The space figure is honest.** Deleting catalogue entries does not
   reclaim disk: the bytes live in the appliance store's chunks and
   vectors, and only a compaction of that store gives them back - one
   the mesh cannot drive and that usually needs root the operator does
   not have. So the plan reports what the mesh *can* measure (sources,
   chunks, document bytes) and says plainly that the reclaim is not
   promised. ``reclaimed_bytes`` is ``None``, never a zero dressed up
   as a measurement.

**The metadata policy.** ``metadata_policy`` decides what metadata
survives alongside a removal, and **the default is "keep"**. It is a
parameter rather than a constant because it is deliberately last in the
product's own development order: the policy has to know what metadata
the other features define, and those are still landing. Until they do,
:data:`METADATA_POLICIES` holds exactly one value, and a caller asking
for anything else gets an error naming what is supported. Under "keep"
every removed record keeps its fields, the ledger is untouched, and the
backup is retained.

Standard library only. Deletion itself is delegated to the engine and to
the vault client's own guarded delete path.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import shutil
import sys
import time
from pathlib import Path

from . import vault_sources
from . import vault_unload

#: The metadata policies this build implements. One value, on purpose -
#: see the module docstring. Adding a second one is a decision about
#: metadata the other features have not finished defining.
METADATA_POLICIES = ("keep",)

#: What an uninstall does when the caller says nothing about metadata.
#: Keeping is the safe default: metadata is how a removal is audited
#: afterwards, and a policy that dropped it would be unrecoverable.
DEFAULT_METADATA_POLICY = "keep"

#: The models an uninstall may be asked about. The mesh's model
#: lifecycle is download | start | stop; it exposes no action that
#: removes a downloaded model from an appliance store.
#:
#: So a model is not removable FROM HERE. But it is not a dead end
#: either: the operator asked to have it gone, and the useful thing
#: the mesh can do is say what to remove, on which appliance, and be
#: honest about what it does not know. That is a PICK LIST, which the
#: operator carries out on the appliance, where the weights are.
#:
#: The mesh can remove a file from ITS OWN control surface - the
#: registry rows, the ledger, the audit - and it does. What it cannot
#: do is reach into an appliance's model store. So the split is:
#: the mesh removes what it owns, and hands the operator a pick list
#: for what it does not.
MODEL_REMOVAL_SUPPORTED = False

#: The instruction the pick list gives. It names the appliance and says
#: what is known about the weights, because "remove the model" is not
#: an instruction - it is a wish.
_MODEL_REASON = (
    "the mesh's model lifecycle is download | start | stop, so it "
    "exposes no action that removes a downloaded model from an "
    "appliance store. The mesh cannot reach the weights, so it will "
    "not pretend it removed them: it produces a pick list naming the "
    "model, the appliance, and Tiiny's own documented command for "
    "removing it."
)

#: Whether this codebase records a filesystem path for a downloaded
#: model's weights. **It does not**, and that is the finding, not an
#: omission:
#:
#: * ``Mesh.lifecycle`` asks the appliance to download over its own
#:   HTTP API - ``POST /api/v1/models/{model}/download`` - and the
#:   appliance decides where the bytes land. The mesh gets back a
#:   status, a target and a model id. No path crosses the wire.
#: * The catalogue the mesh reads back - ``GET
#:   /api/v1/models/online_models`` - carries a status, a progress
#:   figure, an NPU cost and a context window. No path.
#: * The gateway's lifecycle route answers download | start | stop and
#:   returns what the appliance said. Nothing records a landing path.
#:
#: So a path printed here would be invented, and an invented path in an
#: instruction sheet is worse than no path: it sends an operator to
#: delete something that may not be there. An appliance-internal path is
#: also not a supported surface - it can change under the appliance's
#: own upgrades, and it may be material the vendor does not publish. So
#: the pick list names no path at all, and the removal goes through the
#: vendor's own documented CLI instead.
MODEL_PATH_RECORDED = False

#: The two appliance endpoints this module's claims rest on. Both are
#: called by the mesh already (``mesh.py``: the lifecycle, and the store
#: catalogue), so naming them is traceable rather than guessed.
_MODEL_DOWNLOAD_ENDPOINT = "/api/v1/models/{model}/download"
_MODEL_STORE_ENDPOINT = "/api/v1/models/online_models"

#: The supported way to remove a downloaded model, and where that claim
#: comes from. Tiiny's own public CLI reference documents ``tiiny rm
#: <model_id>``, alongside ``tiiny ls``, ``tiiny scan``, ``tiiny connect
#: <ip_address>``, ``tiiny status`` and ``tiiny unload <model_id>``. The
#: copy this rests on is saved in the AMC at
#: ``_agent-pax/tiiny-cli-reference-2026-10-18.md``, taken from
#: https://dev.tiiny.ai/#/api-reference on 2026-10-18.
#:
#: **Documented, not mesh-verified.** Uncommon Agency never executes this
#: command - it is an instruction, never an action - and nobody has run
#: it against a disposable model to watch it work. The row says so
#: rather than implying a check that did not happen.
#:
#: **The CLI acts on its connected device**, not on the appliance a row
#: names, so every row requires the connection to be checked before the
#: removal is run. That guard is the difference between an instruction
#: and an accident on a two-box estate.
MODEL_REMOVE_COMMAND = "tiiny rm {model}"

#: Where the command comes from, carried on every row so an operator can
#: see what kind of claim it is.
MODEL_COMMAND_SOURCE = (
    "Tiiny public CLI reference (dev.tiiny.ai, saved 2026-10-18); "
    "not executed by Uncommon Agency"
)


def model_pick_list(models, boxes=None) -> list:
    """A pick list for the models an operator asked to have removed.

    **One row per model per appliance.** What a row says is what the
    model is, which single box holds it, and the supported action that
    removes it from that box. The mesh runs nothing - the weights are on
    the appliance, and the appliance is where they are removed.

    **No path, on purpose.** The mesh records none, and an
    appliance-internal path is not a supported surface. The row names
    the model, the appliance and the vendor's own documented command
    instead.

    **The command is documented, not verified**: it comes from Tiiny's
    public CLI reference, Uncommon Agency never executes it, and it has
    not been exercised against a disposable model. Every row carries
    that provenance, and the model id is shell-quoted so an id is never
    reinterpreted by a shell.

    The list is empty when no models were asked for, and it is a list
    of instructions rather than a list of actions, so nothing here can
    be mistaken for something that has already happened.
    """
    rows = []
    appliances = [str(b).strip() for b in (boxes or ()) if str(b).strip()]
    for model in models or ():
        quoted = shlex.quote(str(model))
        command = MODEL_REMOVE_COMMAND.format(model=quoted)
        download = _MODEL_DOWNLOAD_ENDPOINT.format(model=model)
        confirm = (
            "confirm with `tiiny ls` or the appliance's own store "
            f"catalogue ({_MODEL_STORE_ENDPOINT}): the model should no "
            "longer be downloaded (`not_downloaded`)"
        )
        # One row per box, because the appliance CLI acts on ONE
        # connected device. A row naming two appliances would tell an
        # operator to be connected to both at once, which cannot be
        # done - and an instruction that cannot be followed is exactly
        # how the multi-box guard gets defeated. With no appliance in
        # scope there is one row, saying the operator must identify the
        # box first.
        for box in (appliances or [None]):
            connect = (
                f"first make sure the CLI is connected to {box} "
                "(`tiiny scan`, then `tiiny connect <that appliance address>` "
                "if needed; check `tiiny status`)"
                if box else
                "this uninstall named no appliance, so first identify the box "
                "you mean and make sure the CLI is connected to it (`tiiny "
                "scan`, then `tiiny connect <that appliance address>`; check "
                "`tiiny status`)"
            )
            rows.append({
                "model": model,
                "removable": MODEL_REMOVAL_SUPPORTED,
                "state": "not removed - on the pick list",
                "reason": _MODEL_REASON,
                "where": {
                    "appliances": [box] if box else [],
                    "path_recorded": MODEL_PATH_RECORDED,
                    "store_path": None,
                    "path_note": (
                        "no path is printed: the mesh records none (the "
                        f"appliance downloads the weights itself, {download}, "
                        "and the catalogue it answers with carries a status, "
                        "not a location), and an appliance-internal path is "
                        "not a supported surface."),
                },
                "command": command,
                "command_source": MODEL_COMMAND_SOURCE,
                "confirm_with": confirm,
                "instructions": (
                    f"Model `{model}` on "
                    f"{box or '(the appliance you identify)'}: "
                    "Uncommon Agency does not remove appliance model weights. "
                    f"Use Tiiny's supported CLI: {connect}, then run "
                    f"`{command}`. If Tiiny refuses because the model is "
                    f"running, unload it first with `tiiny unload {quoted}` "
                    f"and retry. Then {confirm}."),
            })
    return rows


class UninstallRefused(Exception):
    """The uninstall was refused before anything was removed."""


# ------------------------------------------------------------------ scope


def require_scope(boxes, corpora, models) -> dict:
    """Refuse an uninstall that does not say what goes.

    The three arguments are the whole scope. A box with no corpus names
    a place, not a removal; a corpus with no box names something that
    only exists on a box. Either alone is a request to guess, and
    guessing is how a tool removes the wrong thing.

    There is no "all" form of any argument, and adding one would make
    the first property unenforceable: an operator who cannot name what
    goes has not decided what goes.
    """
    boxes = [str(b).strip() for b in (boxes or []) if str(b).strip()]
    corpora = [str(c).strip() for c in (corpora or []) if str(c).strip()]
    models = [str(m).strip() for m in (models or []) if str(m).strip()]

    if corpora and not boxes:
        raise UninstallRefused(
            f"corpus {', '.join(corpora)} was named but no box was: a "
            "corpus only means something on a box, and the uninstall "
            "will not choose one.")
    if boxes and not corpora:
        raise UninstallRefused(
            f"box {', '.join(boxes)} was named but no corpus was: a box "
            "is where a removal happens, not what is removed. Name the "
            "--corpus to remove on it.")
    if not boxes and not models:
        raise UninstallRefused(
            "an uninstall needs an explicit scope: name at least one "
            "--box (with the --corpus to remove on it) or one --model. "
            "There is no 'remove everything' option.")
    return {"boxes": boxes, "corpora": corpora, "models": models}


def check_policy(policy: str) -> str:
    """Validate the metadata policy, naming what is supported."""
    value = str(policy or DEFAULT_METADATA_POLICY).strip().lower()
    if value not in METADATA_POLICIES:
        raise UninstallRefused(
            f"{policy!r} is not a metadata policy this build implements; "
            f"supported: {', '.join(METADATA_POLICIES)}. The policy is "
            "deliberately narrow until the other features finish "
            "defining the metadata it would govern.")
    return value


# ------------------------------------------------------------------- plan


def _corpus_plan(box: str, corpus: str, registry: dict, subjects,
                 requester: str, reservations_fn) -> dict:
    """One box-and-corpus row of the plan, from the engine's own preview.

    The engine already partitions a corpus into owned / observed /
    unknown and refuses a box somebody else holds. This adds the second,
    independent gate: ask :func:`vault_sources.may_delete` about every
    id the engine would remove. The two should always agree - that is
    the point of asking twice - and a disagreement is a refusal rather
    than a silent skip, because an uninstall that removed less than it
    reported is worse than one that refused.
    """
    preview = vault_unload.preview(box, corpus, requester=requester,
                                   registry=registry, subjects=subjects,
                                   reservations_fn=reservations_fn)
    owned_ids = list(preview["owned"]["source_ids"])
    guarded = []
    for sid in owned_ids:
        allowed, reason = vault_sources.may_delete(sid, registry, subjects)
        if not allowed:
            guarded.append({"source_id": sid, "reason": reason})

    refusals = []
    if preview.get("refusal"):
        refusals.append(preview["refusal"])
    if preview["unknown"]["count"]:
        refusals.append(
            f"{preview['unknown']['count']} source(s) in this corpus are "
            "unknown to the registry, so they are not removable")
    if guarded:
        refusals.append(
            "the registry's own delete gate refused "
            f"{len(guarded)} id(s): "
            + "; ".join(f"{g['source_id']} ({g['reason']})"
                        for g in guarded[:5]))

    return {
        "box": box,
        "corpus": corpus,
        "owned": preview["owned"],
        "observed": preview["observed"],
        "unknown": preview["unknown"],
        "blocked": list(preview.get("blocked") or []),
        "guard_failures": guarded,
        "refusals": refusals,
        "token": preview["token"],
    }


def plan(boxes=None, corpora=None, models=(), *, requester: str = "",
         registry: dict | None = None, subjects: dict | None = None,
         reservations_fn=None,
         metadata_policy: str = DEFAULT_METADATA_POLICY) -> dict:
    """Compute what an uninstall would do. Writes nothing, deletes nothing.

    Every refusal is named in the returned plan rather than raised, so
    an operator sees the whole picture in one dry run. The one thing
    this does raise is an unscoped request - that is not a preview of
    anything, it is a request to guess. ``boxes`` and ``corpora``
    default to nothing rather than being required positionally, so
    calling this with no scope reaches that refusal instead of a
    TypeError the operator would have to decode.
    """
    scope = require_scope(boxes, corpora, models)
    policy = check_policy(metadata_policy)
    reg = registry if registry is not None else vault_sources.read_registry()

    rows = []
    for box in scope["boxes"]:
        for corpus in scope["corpora"]:
            rows.append(_corpus_plan(box, corpus, reg, subjects,
                                     requester, reservations_fn))

    model_rows = model_pick_list(scope["models"], scope["boxes"])

    removing = [r for r in rows if not r["refusals"]]
    # The figures are per corpus, so recount them as a flat total the
    # operator can read without adding rows up. The engine's summary
    # calls document bytes "bytes"; the plan calls them what they are.
    space = {
        "sources": sum(r["owned"]["count"] for r in removing),
        "chunks": sum(r["owned"]["chunks"] for r in removing),
        "document_bytes": sum(r["owned"]["bytes"] for r in removing),
        "reclaimed_bytes": None,
        "reclaim_note": (
            "these are the sources, chunks and document bytes the mesh "
            "loaded - not disk that will come back. The bytes live in "
            "the appliance store's chunks and vectors, and only a "
            "compaction of that store returns them; the mesh cannot "
            "drive one and it usually needs root the operator does not "
            "have."),
        "corpus_store_bytes": None,
        "corpus_store_note": (
            "the appliance does not report the corpus store size, so "
            "this stays unknown rather than being estimated"),
    }

    result = {
        "scope": scope,
        "metadata_policy": policy,
        "requester": requester,
        "corpora": rows,
        "models": model_rows,
        "space": space,
        "would_remove": space["sources"],
        "refused": [r for r in rows if r["refusals"]],
        "backup": None,
        "applied": False,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    result["token"] = plan_token(result)
    return result


def plan_token(result: dict) -> str:
    """A digest of what the operator was shown.

    Apply re-derives the plan and compares this, so a corpus that grew
    between the dry run and the ``--apply`` refuses rather than deleting
    sources nobody saw in the preview. It is change detection, not
    authentication: the token is shown to the operator to hand back.
    """
    payload = {
        "scope": result.get("scope"),
        "policy": result.get("metadata_policy"),
        "corpora": [
            {"box": r["box"], "corpus": r["corpus"],
             "token": r["token"],
             "owned": r["owned"]["count"],
             "observed": r["observed"]["count"],
             "unknown": r["unknown"]["count"]}
            for r in result.get("corpora") or []],
        "models": [m["model"] for m in result.get("models") or []],
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(
        f"uncommon-agency-uninstall-2026-12-11:{canonical}".encode("utf-8")
    ).hexdigest()


# ------------------------------------------------------------------ apply


def backup_registry(target: Path) -> Path | None:
    """Copy the registry to a timestamped sibling before any write.

    The backup sits beside the original and carries the time it was
    taken, so a restore is "copy this file back" rather than a
    reconstruction from memory. A missing registry is not an error: an
    uninstall that has nothing to write needs nothing to restore.
    """
    target = Path(target)
    if not target.exists():
        return None
    stamp = time.strftime("%Y%m%dT%H%M%S")
    backup = target.with_suffix(f".bak-{stamp}")
    shutil.copy2(str(target), str(backup))
    return backup


def _default_deleter(box_id: str):
    """The engine's own delete path, resolved for one box.

    This does not re-implement deletion. It builds a
    :class:`vault.VaultClient` and calls
    :meth:`~vault.VaultClient.delete_source`, which consults the
    registry's delete gate itself - so an id the registry would refuse
    is refused again here, by the same code.
    """
    from .vault import BoxSpec, VaultClient, load_vault_config

    config = load_vault_config()
    boxes = config.get("boxes") or {}
    spec = None
    for bid, data in (boxes or {}).items():
        if isinstance(data, dict) and (data.get("id") == box_id or bid == box_id):
            spec = BoxSpec.from_dict(bid, data)
            break
    if spec is None:
        raise UninstallRefused(
            f"cannot find box {box_id!r} in the mesh config, so there is "
            "no guarded delete path for it. Pass a deleter, or configure "
            "the box.")

    client = VaultClient(config=config)

    def _delete(source_id: str) -> None:
        client.delete_source(spec, source_id)

    return _delete


def _ledger(entry: dict) -> bool:
    """Append to the agency ledger. Never raises.

    The ledger is evidence, and evidence that can take an uninstall
    down is worse than evidence that misses a line - which is exactly
    why :func:`ledger.record` swallows its own failures.
    """
    try:
        from . import ledger as _ledger_module
    except Exception:
        return False
    return bool(_ledger_module.record(entry))


def apply(result: dict, *, registry_path: Path | None = None,
          allow_live: bool = False, deleter=None, requester: str = "",
          reservations_fn=None, state_path: Path | None = None,
          subjects: dict | None = None, ledger_fn=None) -> dict:
    """Carry out a plan the operator has already seen.

    Refusals here delete nothing, and the run is **all-or-nothing at
    the gate**: one refused corpus stops the whole apply before the
    first write, because a half-applied uninstall is the state nobody
    can reason about afterwards. The order is deliberate: re-derive,
    compare, back up, then delegate - so a plan that drifted between
    the dry run and the apply stops before the first write, and a plan
    that did not drift has a restore point before it.

    ``registry_path`` defaults to the live registry, and writing the
    live file needs ``allow_live=True`` - the registry's own guard, not
    one invented here. Without a path the engine would delete from the
    appliance and never mark the records, which would leave the audit
    trail lying about what the mesh still owns.
    """
    if not isinstance(result, dict) or "scope" not in result:
        raise UninstallRefused(
            "apply needs the plan dict that plan() produced; nothing was "
            "removed.")

    scope = result["scope"]
    policy = check_policy(result.get("metadata_policy"))

    if registry_path is None:
        registry_path = vault_sources.registry_path()
    if vault_sources.is_live_registry(registry_path) and not allow_live:
        raise UninstallRefused(
            f"{registry_path} is the live vault registry: it holds every "
            "source record the mesh keeps, and an uninstall rewrites it. "
            "Pass allow_live=True (--allow-live) to write it deliberately, "
            "or point --registry at a scratch file. Nothing was removed.")
    reg = vault_sources.read_registry(registry_path)

    # Re-derive: the operator confirmed a specific set of counts.
    fresh = plan(scope["boxes"], scope["corpora"], scope["models"],
                 requester=requester or result.get("requester", ""),
                 registry=reg, subjects=subjects,
                 reservations_fn=reservations_fn, metadata_policy=policy)
    if fresh["token"] != result.get("token"):
        raise UninstallRefused(
            "the estate changed since the dry run: what would be removed "
            "is no longer what was shown. Nothing was removed. Run the "
            "dry run again and confirm the new scope.")

    # A reservation taken after the preview is exactly what the second
    # check exists for; the engine checks again inside start().
    for row in fresh["corpora"]:
        if row["refusals"]:
            raise UninstallRefused(
                f"{row['box']}/{row['corpus']} is refused: "
                + "; ".join(row["refusals"])
                + ". Nothing was removed.")

    backup = backup_registry(registry_path) if registry_path else None

    report = {
        "scope": scope,
        "metadata_policy": policy,
        "backup": str(backup) if backup else None,
        "corpora": [],
        "models": fresh["models"],
        "removed_sources": 0,
        "removed_chunks": 0,
        "removed_document_bytes": 0,
        "reclaimed_bytes": None,
        "reclaim_note": fresh["space"]["reclaim_note"],
        "applied": True,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }

    for row in fresh["corpora"]:
        box, corpus = row["box"], row["corpus"]
        runner = vault_unload.UnloadRunner(
            deleter=deleter or _default_deleter(box),
            registry=reg,
            subjects=subjects,
            registry_path=registry_path,
            allow_live=allow_live,
            reservations_fn=reservations_fn,
            state_path=state_path,
        )
        job = runner.start(box, corpus, row["token"],
                           requester=requester or result.get("requester", ""),
                           synchronous=True)
        report["corpora"].append({
            "box": box,
            "corpus": corpus,
            "job_id": job.get("job_id"),
            "state": job.get("state"),
            "requested": job.get("requested"),
            "deleted": job.get("deleted"),
            "queued_or_done": job.get("queued_or_done"),
            "failed": job.get("failed"),
            "skipped": job.get("skipped"),
            "reclaimed_bytes": job.get("reclaimed_bytes"),
            "reclaim_note": job.get("reclaim_note"),
            "deleted_ids": list(job.get("deleted_ids") or []),
            "error": job.get("error"),
        })
        report["removed_sources"] += int(job.get("deleted") or 0)
        (ledger_fn or _ledger)({
            "kind": "uninstall",
            "box": box,
            "corpus": corpus,
            "requested": job.get("requested"),
            "deleted": job.get("deleted"),
            "skipped": job.get("skipped"),
            "failed": job.get("failed"),
            "job_id": job.get("job_id"),
            "requester": requester or result.get("requester", ""),
            "metadata_policy": policy,
            "backup": str(backup) if backup else "",
        })

    # The chunk and byte figures are recomputed from the ids the jobs
    # actually deleted, never from the plan: a source that failed to
    # delete must not be counted as removed, and a number that says a
    # removal happened when it did not is the one lie this tool must
    # not tell.
    deleted_ids = set()
    for row in report["corpora"]:
        deleted_ids.update(row.get("deleted_ids") or [])
    chunks = 0
    document_bytes = 0
    for sid in deleted_ids:
        record = vault_sources.find_by_source_id(sid, reg, subjects)
        if record:
            chunks += int(record.get("chunk_count") or 0)
            document_bytes += int(record.get("bytes") or 0)
    report["removed_chunks"] = chunks
    report["removed_document_bytes"] = document_bytes
    return report


# -------------------------------------------------------------------- cli


def _print_plan(result: dict) -> None:
    """Print a dry run a human can act on."""
    scope = result["scope"]
    print(f"uninstall — dry run, nothing was changed")
    print(f"  boxes   : {', '.join(scope['boxes']) or '(none)'}")
    print(f"  corpora : {', '.join(scope['corpora']) or '(none)'}")
    print(f"  models  : {', '.join(scope['models']) or '(none)'}")
    print(f"  metadata policy: {result['metadata_policy']}")
    print()
    for row in result["corpora"]:
        head = f"{row['box']}/{row['corpus']}"
        if row["refusals"]:
            print(f"  REFUSED {head}")
            for reason in row["refusals"]:
                print(f"      - {reason}")
            continue
        print(f"  {head}: {row['owned']['count']} source(s) would be removed "
              f"({row['owned']['chunks']} chunks, "
              f"{row['owned']['bytes']} document bytes)")
        if row["observed"]["count"]:
            print(f"      left alone: {row['observed']['count']} unclaimed "
                  "source(s) — nobody has claimed them, so the mesh will "
                  "not remove them")
    if result["models"]:
        print()
        print("  PICK LIST — these are on an appliance, so you remove them:")
        for model in result["models"]:
            print(f"    {model['model']}")
            print(f"      on      : {', '.join(model['where']['appliances']) or '(no appliance was named — identify the box first)'}")
            print(f"      weights : not recorded — {model['where']['path_note']}")
            print(f"      do this : {model['command']}")
            print(f"      source  : {model['command_source']}")
            print("      check   : the CLI acts on its CONNECTED device — "
                  "confirm with `tiiny status` before running it")
            print(f"      then    : {model['confirm_with']}")
            print(f"      why     : {model['reason']}")
    space = result["space"]
    print()
    print(f"  would remove: {space['sources']} source(s), "
          f"{space['chunks']} chunk(s), {space['document_bytes']} "
          "document byte(s)")
    print(f"  disk reclaimed: unknown — {space['reclaim_note']}")
    print()
    print("  nothing above has been changed. Re-run with --apply to act.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description=(
            "Remove what the mesh installed, by explicit scope. Dry run "
            "by default: it prints what would happen and changes "
            "nothing. --apply removes the named corpora through the "
            "unload engine, after taking a timestamped backup of the "
            "registry. Sources the registry has never seen, or that "
            "nobody has claimed, are never removed; records are marked "
            "removed, never erased; the ledger and the audit survive."),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--box", action="append", default=[],
                    help="an appliance to act on (repeatable)")
    ap.add_argument("--corpus", action="append", default=[],
                    help="a corpus to remove on the named box(es) "
                         "(repeatable)")
    ap.add_argument("--model", action="append", default=[],
                    help="a model to report on (repeatable); the mesh "
                         "cannot remove one, and says so. Each --box is a "
                         "box the model is reported for, and one row is "
                         "printed per model per box, because the appliance "
                         "CLI acts on one connected device")
    ap.add_argument("--requester", default="",
                    help="who is running this, for the reservation check "
                         "and the ledger")
    ap.add_argument("--registry", default=None,
                    help="path to the registry (default: the live one)")
    ap.add_argument("--metadata-policy", default=DEFAULT_METADATA_POLICY,
                    help=f"one of: {', '.join(METADATA_POLICIES)} "
                         f"(default: {DEFAULT_METADATA_POLICY})")
    ap.add_argument("--apply", action="store_true",
                    help="actually remove (default: dry run)")
    ap.add_argument("--allow-live", action="store_true",
                    help="permit a write to the live registry file")
    args = ap.parse_args(argv)

    registry_path = Path(args.registry).expanduser() if args.registry else None
    try:
        result = plan(args.box, args.corpus, args.model,
                      requester=args.requester,
                      metadata_policy=args.metadata_policy)
    except UninstallRefused as exc:
        print(f"REFUSED: {exc}")
        return 2

    _print_plan(result)
    if not args.apply:
        return 0

    try:
        report = apply(result, registry_path=registry_path,
                       allow_live=args.allow_live,
                       requester=args.requester)
    except UninstallRefused as exc:
        print(f"REFUSED: {exc}")
        return 2

    print()
    print(f"applied — backup: {report['backup'] or '(no registry file)'}")
    for row in report["corpora"]:
        print(f"  {row['box']}/{row['corpus']}: {row['deleted']} removed, "
              f"{row['skipped']} left alone, {row['failed']} failed "
              f"(job {row['job_id']}, {row['state']})")
    print(f"  records are marked removed, not erased; the ledger was "
          "appended to, not rewritten")
    print(f"  disk reclaimed: unknown — {report['reclaim_note']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
