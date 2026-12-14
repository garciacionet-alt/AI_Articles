#!/usr/bin/env python3
"""uncommon-agency doctor - what this machine can actually reach.

The first question a newcomer has is "is this working?", and the honest
answer needs three things the config alone cannot tell you:

  * which targets are installed and answering
  * which ones the config lists but has switched off
  * what each capability would resolve to, given what is actually running

That last one is the useful one. A capability can be configured to a
target that is not installed, and the mesh will only find out when a
request for it fails. The doctor answers it before the request does.

    uncommon-agency doctor               check the config
    uncommon-agency doctor --add ollama  find Ollama and offer to add it
    uncommon-agency doctor --enable ollama  switch a configured target on
    uncommon-agency doctor --disable ollama  switch one off
    uncommon-agency doctor --write       save the changes to the config

The known local servers are probed at their standard ports. OffGrid AI
Desktop, Ollama and LM Studio all speak the OpenAI API, so each one is
just a base URL.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mesh as M  # noqa: E402

#: The local servers worth looking for, and why each one is worth having.
#:
#: OffGrid AI Desktop runs an OpenAI-compatible server on 7878. Ollama
#: serves on 11434. LM Studio serves on 1234. All three are optional and
#: all three are on localhost - the mesh finds them by asking, not by
#: assuming, so a machine with none of them is a normal machine.
KNOWN_LOCAL = (
    {
        "id": "ogad",
        "name": "OffGrid AI Desktop",
        "base_url": "http://127.0.0.1:7878/v1",
        "kind": "openai",
        "priority": 20,
        "capabilities": ["chat", "embedding", "tts", "asr", "image_gen", "vision"],
        "note": "OffGrid AI Desktop on this machine.",
        "why": "Adds local chat, image and speech models on this machine.",
    },
    {
        "id": "ollama",
        "name": "Ollama",
        "base_url": "http://127.0.0.1:11434/v1",
        "kind": "openai",
        "priority": 30,
        "capabilities": ["chat", "embedding"],
        "note": "Ollama - the embeddings tier. bge-m3 is the local embedding model.",
        "why": ("The local embedding model. Even a modest machine can embed "
                "with bge-m3, and services like Engraphis that augment agent "
                "memory need nothing more."),
    },
    {
        "id": "lmstudio",
        "name": "LM Studio",
        "base_url": "http://127.0.0.1:1234/v1",
        "kind": "openai",
        "priority": 40,
        "capabilities": ["chat", "embedding", "vision"],
        "note": "LM Studio - the specialist tier: the models nothing else has.",
        "note_enabled": True,
        "why": "Adds whatever models you have loaded, when the other targets do not have them.",
    },
)


#: The RFC 5737 documentation ranges. An address in one of these is a
#: placeholder from the shipped example config, not a real target. A
#: doctor that reports "not answering" for one is telling a newcomer
#: their config is broken when the truth is that they have not filled it
#: in yet - which is a different problem with a different fix.
_DOC_RANGES = ("192.0.2.", "198.51.100.", "203.0.113.")


def _is_example_address(url: str) -> bool:
    """Is this the placeholder address from the shipped example config?"""
    text = url or ""
    return any(prefix in text for prefix in _DOC_RANGES)


def _probe(base_url: str, timeout: float = 2.0,
           key: str = "") -> tuple[bool, int, int]:
    """Is something answering at this OpenAI-compatible URL?

    Returns (up, http_status, model_count). A refused connection means
    "not installed", which is the normal case and is not an error.

    The key matters: a cloud endpoint without its bearer answers 401, which
    would otherwise be reported as "down" for a target that is perfectly
    configured. So the credential is sent when the target has one.
    """
    # The caller may pass either a base URL (".../v1") or the already
    # built models URL (".../v1/models"). Appending "/models" blindly to
    # the second form asks for ".../v1/models/models", which answers 404
    # and looks exactly like a target that is not installed.
    url = base_url.rstrip("/")
    if not url.endswith("/models"):
        url += "/models"

    # The mesh's own request path, not a bare urlopen. It carries the SSL
    # context that macOS needs for an HTTPS endpoint - without it a
    # perfectly good cloud target is reported as "down" because the local
    # certificate store cannot verify it.
    status, payload, _headers = M._request(url, key, timeout=int(timeout))
    if status is None:
        # No response at all: the connection was refused or the host did
        # not answer. That is "not installed", the normal case.
        return False, 0, 0
    if status in (401, 403):
        # The endpoint is there and wants a credential. That is "up, needs
        # a key", which is a different thing from "not installed".
        return True, status, 0
    if status != 200:
        return True, status, 0
    if isinstance(payload, dict):
        items = payload.get("data") or payload.get("models") or []
    elif isinstance(payload, list):
        items = payload
    else:
        items = []
    return True, status, len(items)


def _find_local_servers() -> list[dict]:
    """Which of the known local servers are running right now."""
    found = []
    for spec in KNOWN_LOCAL:
        up, status, models = _probe(spec["base_url"])
        found.append({
            **spec,
            "running": up,
            "http": status,
            "models": models,
        })
    return found


def _capability_report(mesh: "M.Mesh") -> list[dict]:
    """What each capability resolves to, and whether that actually works.

    A capability whose default target is switched off, or is installed but
    not answering, is a hole: the request will fail when it is made, and
    the failure message will not say why.
    """
    report = []
    caps = sorted(set(list(mesh.defaults.keys()) + list(mesh.policy.keys())))
    for cap in caps:
        entry = (mesh.policy.get(cap) or {}).get("primary") or mesh.defaults.get(cap)
        row = {
            "capability": cap,
            "configured": entry or "",
            "target": None,
            "resolves": False,
            "how": "",
            "problem": "",
            "kind": "",
        }
        if not entry:
            row["kind"] = "not-configured"
            row["problem"] = "no default configured"
            report.append(row)
            continue
        target_id = entry.split("/", 1)[0] if "/" in entry else entry
        if target_id in mesh.disabled_targets:
            row["kind"] = "not-configured"
            row["problem"] = (f"default is {target_id}, which is configured but "
                              f"switched off (enabled: false)")
            report.append(row)
            continue
        if target_id not in mesh.by_id:
            row["kind"] = "not-configured"
            row["problem"] = f"default is {target_id}, which is not in the config"
            report.append(row)
            continue
        target = mesh.by_id[target_id]
        row["target"] = target_id
        # An address from the shipped example is not a broken target; it
        # is an unfilled one. Saying "not answering" for it reads as a
        # fault in the config when the fix is to edit the address.
        if _is_example_address(target.base_url):
            row["kind"] = "not-configured"
            row["problem"] = (f"default is {target_id}, which still has the "
                              f"example address - point it at your own Tiiny")
            report.append(row)
            continue
        # Is it answering?
        up, _status, _models = _probe(target.models_url(), timeout=2.0, key=target.key())
        if not up:
            row["kind"] = "broken"
            row["problem"] = f"default is {target_id}, which is not answering"
            report.append(row)
            continue
        try:
            resolved, _upstream, how = mesh.resolve_capability(cap)
            row["resolves"] = resolved is not None
            row["how"] = how
            row["kind"] = "ok" if resolved is not None else "broken"
            if resolved is not None:
                row["target"] = resolved.id
            else:
                row["problem"] = (f"default is {target_id} but no model on it "
                                  f"serves {cap}")
        except Exception as exc:
            row["problem"] = f"could not resolve: {exc}"
        report.append(row)
    return report


def _print_target_table(mesh: "M.Mesh", local: list[dict]) -> None:
    print("CONFIGURED TARGETS")
    print("-" * 78)
    # The restore switch is a SETTING, and the operator has to be able to
    # see it and read what it does without opening the config file.
    _state = mesh.auto_restore_state()
    print("  auto_restore: %s" % ("ON " if _state["enabled"] else "off"))
    # The DESCRIPTION, not a second wording of it. Pax's point (15:08):
    # the doctor is where an operator deciding about this switch will
    # actually read it, so it has to be the same string the panel and the
    # API serve - not a paraphrase that can drift away from them.
    print("      %s" % _state["description"])
    print("      right now: %s" % _state["effect"])
    _kr = mesh.keep_resident_state()
    print("      targets with a keep_resident model: %s"
          % (", ".join(_state["targets"]) if _state["targets"] else "none"))
    for _tid, _row in sorted((_kr.get("targets") or {}).items()):
        _models = _row.get("models") or []
        _mode = _row.get("mode") or "convenience"
        print("        %-12s [%s] %s" % (_tid, _mode, ", ".join(_models) or "(none)"))
        # Every model named, with what the appliance actually says about
        # it. A keep-resident list that cannot restore is a setting that
        # only ever fails, and the doctor is where that has to be
        # visible - not at 3am when the restore does not come back.
        for _mid in _models:
            # The REASON, from the mesh's own vocabulary. The doctor is
            # where an operator decides what to do about a keep-resident
            # model, so "the appliance said no" and "this box does not
            # have it" have to be told apart - they need different
            # remedies, and one of them is a 48 GB download.
            _why = ""
            try:
                _tg = mesh.by_id.get(_tid)
                if _tg is None:
                    _why = "no such target"
                else:
                    _rows = M.catalogue(_tg).get("models") or []
                    _r = next((x for x in _rows if x.get("model_id") == _mid), None)
                    if _r is None:
                        _why = "not in the store's catalogue (a download)"
                    else:
                        _reason = mesh._runnable_reason(_tg, _r)
                        _why = {
                            "running": "running now",
                            "never_started": "on the box, not yet proven",
                            "not_downloaded": "NOT ON THIS BOX (the store lists it; "
                                              "the restore would have to download it)",
                            "unsupported_os": "CANNOT RUN HERE (the appliance's OS "
                                              "does not support it)",
                            "refused_start": "refused when last tried (one attempt, "
                                             "not a verdict)",
                            "unknown_status": "unknown status: %s" % _r.get("status"),
                        }.get(_reason, _reason)
            except Exception as e:
                _why = "could not be checked (%s)" % str(e)[:60]
            print("          %-40s %s" % (_mid[:40], _why))
    print("      default is %s; change it in the panel under Routing policy,"
          % ("on" if _state["default"] else "off"))
    print("      or set \"auto_restore\" in the config file.")
    print()
    if not mesh.targets and not mesh.disabled_targets:
        print("  (no targets configured)")
    for t in mesh.targets:
        up, status, models = _probe(t.models_url(), timeout=2.0, key=t.key())
        if not up:
            mark = "DOWN"
        elif status in (401, 403):
            mark = "KEY?"
        else:
            mark = "up"
        print(f"  {t.id:14s} {mark:5s} {str(models) + ' model(s)':14s} {t.base_url}")
    if mesh.disabled_targets:
        print()
        print("SWITCHED OFF (configured, but not part of the mesh)")
        for tid in mesh.disabled_targets:
            spec = (mesh.raw.get("targets") or {}).get(tid) or {}
            print(f"  {tid:14s} off    {' '.join([]):14s} {spec.get('base_url', '')}")
    print()
    print("LOCAL SERVERS ON THIS MACHINE")
    print("-" * 78)
    for entry in local:
        if entry["running"]:
            print(f"  {entry['id']:14s} found  {str(entry['models']) + ' model(s)':14s} {entry['base_url']}")
    for entry in local:
        if not entry["running"]:
            print(f"  {entry['id']:14s} -     {'(not running)':14s} {entry['base_url']}")


def _print_capabilities(report: list[dict]) -> bool:
    """Print the capability table. Returns True when nothing is actually broken.

    Two kinds of not-working are reported differently, because they have
    different fixes. A capability pointing at the shipped example address
    is UNFILLED: the reader has not pointed the mesh at their own box yet.
    A capability pointing at a real box that is not answering is BROKEN:
    the reader has something to start or fix.

    Reporting both as "PROBLEM" makes a newcomer's first run look like a
    fault in the config, when the config is exactly right for someone who
    has not filled it in yet.
    """
    print()
    print("CAPABILITIES")
    print("-" * 78)
    unfilled = []
    broken = []
    for row in report:
        if row["resolves"]:
            print(f"  {row['capability']:12s} -> {row['target']:12s} ({row['how']})")
        elif row.get("kind") == "not-configured":
            unfilled.append(row)
            print(f"  {row['capability']:12s} -> {'-':12s} NOT SET UP: {row['problem']}")
        else:
            broken.append(row)
            print(f"  {row['capability']:12s} -> {'-':12s} BROKEN: {row['problem']}")
    return not broken


def _row_runnable(mesh, target, row):
    """The catalogue's tri-state for a row, derived only if it is absent.

    The catalogue publishes ``runnable`` on every row; the doctor prints
    that answer rather than keeping a second opinion. The fallback is
    for a catalogue that predates the field, and it uses the mesh's own
    rule where one is available.
    """
    if "runnable" in row:
        return row["runnable"]
    rule = getattr(mesh, "_runnable", None)
    if rule is not None:
        try:
            return rule(target, row)
        except Exception:
            pass
    status = (row.get("status") or "").lower()
    if status == "running":
        return True
    if row.get("model_id") in (getattr(target, "unsupported_models", None) or []):
        return False
    return None if status in ("downloaded", "pending", "loading", "available") else False


def _runnable_report(mesh) -> list[dict]:
    """What each appliance can actually RUN, and where the config and the
    appliance disagree.

    A catalogue says what can be DOWNLOADED. It does not say what will
    RUN. The appliance's own vocabulary already carries the difference -
    a model is ``running`` here, or merely ``downloaded`` here - and the
    mesh uses it, but only in one direction: a downloaded model is
    treated as a candidate to serve with.

    That is the hole this checks. On 2026-12-12 Tiiny gained models
    (Qwen4-35B-A3B, Inkling-2-Mini) that need an operating system
    upgrade to RUN. The catalogue lists them on both appliances,
    identically, and so a mesh that trusts "downloaded" will pull ~48 GB
    to a box that cannot start it - and can push a working model out of
    the NPU pool on the way.

    So the rule the doctor enforces is:

        **A model is a capability on a box only once that box has run
        it. Downloaded means the bytes are on disk and says nothing
        about whether they will start.**

    Three states, and the third is the one that needs a human:

    * ``running``    - this box has started it. Proven.
    * ``downloaded`` - the bytes are here; it has never started here.
      UNKNOWN, not a capability. Do not route to it, do not assume.
    * absent        - not on this box at all.

    The mesh argument is untyped on purpose: the tests state the three
    states with a fake, and a fake is the only way to be exact about what
    "running" and "downloaded" mean.

    A target can DECLARE the models it cannot run (``unsupported_models``),
    which is what stops the 48 GB download. The doctor then checks that
    declaration against the appliance, because a hand-written list goes
    stale the moment the appliance is upgraded - and a stale declaration
    is worse than none: it refuses a model the box can now run.
    """
    rows: list[dict] = []
    try:
        catalogue = mesh.catalogue(full=False)
    except Exception as exc:                      # a mesh that cannot be read
        return [{"target": "", "kind": "unknown",
                 "problem": "could not read the catalogue: %s" % exc}]

    by_target: dict[str, list[dict]] = {}
    for row in catalogue:
        by_target.setdefault(row.get("target") or "", []).append(row)

    for target in mesh.targets:
        if target.kind != "tiiny":
            continue
        declared = list(getattr(target, "unsupported_models", None) or [])
        keep = list(target.keep_resident or [])
        entries = by_target.get(target.id) or []
        if not entries:
            continue

        running, downloaded, absent = [], [], []
        for row in entries:
            mid = row.get("model_id") or ""
            status = (row.get("status") or "").lower()
            if status == "running":
                running.append(mid)
            elif status in ("downloaded", "pending", "loading"):
                downloaded.append(mid)
            else:
                absent.append(mid)

        # How the resident models SHARE the pool. A Tiiny's NPU memory
        # holds, for each resident model, the weights AND the prompt cache
        # AND the KV session cache; the appliance evicts the session cache
        # first and the prompt cache second when memory runs short. So a
        # pool whose weights nearly fill it is a box that is slow for
        # reasons no error message explains.
        #
        # The operator's own guidance, which is the shape of the truth:
        # two SMALL models with 40% free trade turns nicely; one 35B
        # lives comfortably with a 4B embedding model; a 35B does NOT
        # live nicely with a 20B or 30B; and two 35Bs is the case that
        # latched a PCIe transfer timeout on tiiny-a on 2026-12-12.
        weights_pct = 0.0
        big_models = 0
        for row in entries:
            mid = row.get("model_id") or ""
            if (row.get("status") or "").lower() != "running":
                continue
            share = row.get("npu_usage")
            if isinstance(share, (int, float)):
                weights_pct += float(share)
                if float(share) >= 25.0:
                    big_models += 1
        free_pct = max(0.0, 100.0 - weights_pct)
        headroom_pct = float(getattr(target, "cache_headroom_pct", 20.0) or 0.0)
        # ONE rule decides this, and it is the same rule the restore
        # enforces: the free memory has to hold the prompt cache and the KV
        # session cache of everything resident. There is no second rule
        # about how many models are resident - "two small models with 40%
        # free" is good and "a 35B with a 30B" is not, and the free memory
        # is what tells them apart.
        if free_pct < headroom_pct:
            pairing = "bad"
        elif free_pct < headroom_pct + 10.0:
            pairing = "tight"
        else:
            pairing = "good"

        entry = {
            "target": target.id,
            "kind": "ok",
            "problem": "",
            "proven": sorted(running),
            "unknown": sorted(downloaded),
            "declared_unsupported": sorted(declared),
            # Every model, with the tri-state the catalogue published.
            # The summary counts above are not a substitute: an operator
            # deciding about one model needs that model's answer.
            "models": [
                {"model_id": row.get("model_id") or "",
                 "status": (row.get("status") or "").lower(),
                 "runnable": _row_runnable(mesh, target, row)}
                for row in sorted(entries, key=lambda r: r.get("model_id") or "")
            ],
            "keep_resident": sorted(keep),
            "weights_pct": round(weights_pct, 1),
            "free_pct": round(free_pct, 1),
            "headroom_pct": headroom_pct,
            "pairing": pairing,
            "problems": [],
        }

        if pairing == "bad":
            entry["problems"].append({
                "kind": "co-residency-bad",
                "model": "",
                "problem": ("%s%% of the NPU is in model weights with only %s%% "
                            "free, and the floor for the prompt and KV caches "
                            "is %s%% - the appliance would evict the session "
                            "cache and then the prompt cache, and the machine "
                            "would be slow without ever raising an error; "
                            "uncommon-agency automates loading and unloading "
                            "so resident models take turns instead"
                            % (round(weights_pct), round(free_pct),
                               round(headroom_pct))),
            })
        elif pairing == "tight":
            entry["problems"].append({
                "kind": "co-residency-tight",
                "model": "",
                "problem": ("only %s%% of the NPU is free, against a %s%% floor "
                            "- the caches fit, but there is little room for a "
                            "long prompt"
                            % (round(free_pct), round(headroom_pct))),
            })

        for mid in declared:
            if mid in running:
                entry["problems"].append({
                    "kind": "stale-declaration",
                    "model": mid,
                    "problem": ("%s is declared as unable to run here, but this "
                                "appliance has it RUNNING - the declaration is "
                                "stale; remove it" % mid),
                })
            elif mid in downloaded:
                npu = next((r.get("npu_usage") for r in entries
                            if r.get("model_id") == mid), None)
                entry["problems"].append({
                    "kind": "wasted-disk",
                    "model": mid,
                    "problem": ("%s is declared as unable to run here and is "
                                "downloaded anyway - it is occupying the disk and "
                                "cannot be used%s"
                                % (mid, (" (%s%% of the NPU)" % npu) if npu else "")),
                })
        for mid in keep:
            if mid in declared:
                entry["problems"].append({
                    "kind": "keep-resident-cannot-run",
                    "model": mid,
                    "problem": ("keep_resident names %s, which this appliance is "
                                "declared unable to run - the restore will fail "
                                "every time" % mid),
                })
            elif mid in downloaded:
                entry["problems"].append({
                    "kind": "keep-resident-unproven",
                    "model": mid,
                    "problem": ("keep_resident names %s, which is on disk but has "
                                "never been started on this appliance - the "
                                "restore will try to load it, and a box with no "
                                "headroom will not manage a second model"
                                % mid),
                })
        if entry["problems"]:
            entry["kind"] = "problem"
            entry["problem"] = entry["problems"][0]["problem"]
        rows.append(entry)
    return rows


def _print_refusals(mesh) -> None:
    """Print the refusals the mesh is still remembering.

    **A refusal is one attempt, not a verdict.** The appliance said no
    once; it expires on its own, and the doctor says when. The operator
    can forget one early with `--clear-refusal`.
    """
    try:
        rows = mesh.failed_starts_view()
    except Exception:
        return
    if not rows:
        return
    print()
    print("REFUSALS STILL REMEMBERED")
    print()
    for row in rows:
        print("  %s/%s" % (row.get("target"), row.get("model")))
        print("      %s" % (row.get("refusal") or "")[:110])
        print("      %s seconds ago; expires in %s seconds"
              % (row.get("seconds_ago"), row.get("expires_in_s")))
    print()
    print("  Forget one with:  uncommon-agency doctor --clear-refusal TARGET/MODEL")


def _manifest_report(mesh) -> dict:
    """The manifest, resolved against the live estate, and what drifted.

    Three things an operator needs and cannot otherwise get:

    - **the manifest version**, so they know what curation they have;
    - **live models no class claims**, so they can categorise them or
      leave them alone knowingly;
    - **manifest models missing from all targets**, so a curated model
      that is not here does not look like a mistake in the manifest
      rather than a gap in the estate.
    """
    try:
        import manifest_resolver as MR
        import manifest_overrides as MO
    except Exception as exc:
        return {"error": "the manifest modules are not available: %s" % exc}
    try:
        rows = mesh.catalogue()
    except Exception as exc:
        return {"error": "the catalogue could not be read: %s" % exc}
    by_target = {}
    for row in rows or ():
        by_target.setdefault(row.get("target"), []).append(row)
    try:
        overrides = MO.load()
    except Exception:
        overrides = {}
    try:
        resolved = MR.resolve(by_target, overrides)
    except Exception as exc:
        return {"error": "the manifest could not be resolved: %s" % exc}
    report = MR.doctor_report(resolved, by_target)
    report["categories"] = sorted(resolved.get("categories") or {})
    return report


def _print_manifest(report: dict) -> bool:
    """Print the manifest's version and what has drifted from it."""
    if report.get("error"):
        print()
        print("THE MANIFEST")
        print()
        print("  %s" % report["error"])
        return False
    print()
    print("THE CURATED MODEL MANIFEST")
    print()
    print("  version:     %s" % report.get("version"))
    print("  source date: %s" % report.get("source_date"))
    if report.get("overrides_applied"):
        print("  your own curation is applied (manifest_overrides.json)")
    print("  classes:     %s" % ", ".join(report.get("categories") or []))
    unknown = report.get("unknown_live_models") or []
    if unknown:
        print()
        print("  LIVE MODELS NO CLASS CLAIMS (%d):" % len(unknown))
        print("    These are on a device but belong to no job class. They are")
        print("    still served - the catalogue is the authority on what a")
        print("    device can serve - but nothing guessed them into a class.")
        for model in unknown:
            print("    - %s" % model)
    missing = report.get("manifest_models_missing_from_all_targets") or []
    if missing:
        print()
        print("  CURATED BUT ON NO TARGET (%d):" % len(missing))
        for item in missing:
            print("    - %s (%s): %s"
                  % (item.get("model"), item.get("category"),
                     item.get("reason")))
    return True


def _print_runnable(rows: list[dict]) -> bool:
    """Print what each appliance can run, and what the config gets wrong."""
    if not rows:
        return True
    print()
    print("WHAT EACH APPLIANCE CAN RUN")
    print()
    ok = True
    for row in rows:
        if row.get("kind") == "unknown":
            print("  %s" % row.get("problem"))
            ok = False
            continue
        print("  %s" % row["target"])
        proven = row.get("proven") or []
        unknown = row.get("unknown") or []
        print("    proven here (has been started): %s"
              % (", ".join(proven) if proven else "nothing"))
        print("    on disk, never started here (UNKNOWN): %d model(s)"
              % len(unknown))
        # A model the appliance will happily DOWNLOAD but cannot RUN is the
        # most confusing thing in the catalogue: the store lists it on every
        # box, and only the box's operating system knows the difference.
        unsupported = row.get("declared_unsupported") or []
        if unsupported:
            print("    CANNOT RUN HERE (this appliance's OS does not support "
                  "it): %s" % ", ".join(unsupported))
        for model in row.get("models") or []:
            runnable = model.get("runnable")
            if runnable is True:
                state = "runnable: true"
            elif runnable is False:
                state = "runnable: false"
            else:
                # No tick for null: unknown is not a promise.
                state = "runnable: null — unknown — never started"
            print("      %s — %s (%s)" % (model.get("model_id"), state,
                                          model.get("status") or "unknown"))
        print("    NPU: %s%% in weights, %s%% free (floor %s%%) - pairing: %s"
              % (row.get("weights_pct"), row.get("free_pct"),
                 row.get("headroom_pct"), row.get("pairing")))
        for p in row.get("problems") or []:
            print("    ! %s" % p["problem"])
            ok = False
    print()
    print("  A model is a capability on a box only once that box has RUN it.")
    print("  Downloaded means the bytes are on disk and says nothing about")
    print("  whether they will start.")
    return ok


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="uncommon-agency doctor")
    parser.add_argument("--config", default=None,
                        help="the mesh config to check (default: the standard one)")
    parser.add_argument("--add", default="",
                        help="add a local server by id (ollama, ogad, lmstudio)")
    parser.add_argument("--enable", default="",
                        help="switch a configured target on")
    parser.add_argument("--disable", default="",
                        help="switch a configured target off")
    parser.add_argument("--write", action="store_true",
                        help="save the changes to the config file")
    parser.add_argument("--clear-refusal", default=None, nargs="?", const="",
                        help="forget a recorded refusal, as TARGET/MODEL "
                             "(or TARGET, or no value at all for every one "
                             "of them). A refusal is one attempt, not a "
                             "verdict, and it expires on its own - this is "
                             "for when you know the answer changed.")
    parser.add_argument("--json", action="store_true",
                        help="print the report as JSON")
    args = parser.parse_args(argv)

    config_path = Path(args.config).expanduser() if args.config else M.default_config_path()
    if not config_path.exists():
        print(f"no mesh config at {config_path}")
        print("copy config.example.json to config.json and edit it")
        return 1

    # Load the credentials. Hermes keeps them in its dotenv file rather
    # than in the process environment, so without this every target that
    # needs a key is probed unauthenticated and reported as down.
    M.load_env()

    # Load without filtering, so the doctor can see the switched-off ones.
    mesh = M.Mesh.load(config_path)
    raw_targets = dict((mesh.raw.get("targets") or {}))

    # The operator's way back from a recorded refusal. The expiry handles
    # the ordinary case; this handles the case where the operator KNOWS
    # the answer changed - the appliance was upgraded, the model was
    # swapped, the OS was fixed.
    if args.clear_refusal is not None:
        spec = (args.clear_refusal or "").strip()
        target_id = model = ""
        if spec:
            if "/" in spec:
                target_id, model = spec.split("/", 1)
            else:
                target_id = spec
        cleared = mesh.clear_failed_start(target_id.strip(), model.strip())
        if cleared:
            print(f"forgot {len(cleared)} refusal(s):")
            for key in cleared:
                print(f"  {key}")
        else:
            print("no matching refusal was remembered")
        return 0

    local = _find_local_servers()
    changed = False

    if args.add:
        spec = next((e for e in KNOWN_LOCAL if e["id"] == args.add), None)
        if spec is None:
            print(f"unknown local server {args.add!r}. Known: "
                  + ", ".join(e["id"] for e in KNOWN_LOCAL))
            return 2
        entry = next((e for e in local if e["id"] == args.add), None)
        if entry and not entry["running"]:
            print(f"{spec['name']} is not answering at {spec['base_url']}.")
            print("start it, then run this again")
            return 1
        if args.add in raw_targets:
            print(f"{args.add} is already in the config")
            return 0
        new_spec = {
            "kind": spec["kind"],
            "base_url": spec["base_url"],
            "priority": spec["priority"],
            "capabilities": list(spec["capabilities"]),
            "note": spec["note"],
            "enabled": True,
        }
        if spec["id"] == "ogad":
            new_spec["key_env"] = ""
        raw_targets[args.add] = new_spec
        changed = True
        print(f"added {args.add} ({spec['name']}) at {spec['base_url']}")

    if args.enable:
        if args.enable not in raw_targets:
            print(f"{args.enable} is not in the config")
            return 1
        raw_targets[args.enable]["enabled"] = True
        changed = True
        print(f"enabled {args.enable}")

    if args.disable:
        if args.disable not in raw_targets:
            print(f"{args.disable} is not in the config")
            return 1
        raw_targets[args.disable]["enabled"] = False
        changed = True
        print(f"disabled {args.disable}")

    if changed:
        doc = dict(mesh.raw)
        doc["targets"] = raw_targets
        if args.write:
            saved = _save(config_path, doc)
            if not saved.get("ok"):
                print(f"could not save: {saved.get('error')}")
                return 1
            print(f"wrote {config_path}")
            mesh = M.Mesh.load(config_path)
        else:
            print("(not written - pass --write to save)")
            # Reload so the report shows the proposed state.
            import tempfile
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
                json.dump(doc, fh)
                tmp = fh.name
            mesh = M.Mesh.load(tmp)
            os.unlink(tmp)

    local = _find_local_servers()
    report = _capability_report(mesh)
    runnable = _runnable_report(mesh)
    unfilled = [r for r in report if r.get("kind") == "not-configured"]

    if args.json:
        print(json.dumps({
            "config": str(config_path),
            "targets": [
                {"id": t.id, "kind": t.kind, "url": t.base_url,
                 "enabled": True} for t in mesh.targets
            ],
            "disabled": mesh.disabled_targets,
            "local_servers": local,
            "capabilities": report,
            "runnable": runnable,
            "refusals": mesh.failed_starts_view(),
        }, indent=2))
        return 0

    print()
    print("=" * 78)
    print(f"  Uncommon Agency doctor - {config_path}")
    print("=" * 78)
    print()
    _print_target_table(mesh, local)
    ok = _print_capabilities(report)
    runnable_ok = _print_runnable(runnable)
    manifest_ok = _print_manifest(_manifest_report(mesh))
    _print_refusals(mesh)

    print()
    if not ok:
        print("Some capabilities will fail as configured. The messages above say why.")
    elif unfilled:
        print("Nothing is broken. Some capabilities are not set up yet - the "
              "example config still has placeholder addresses.")
        print("Edit them, or run 'uncommon-agency doctor --add <name> --write' to "
              "add a local server that is already running.")
    found = [e["id"] for e in local if e["running"]]
    if found:
        missing = [e for e in found if e not in mesh.by_id]
        if missing:
            print()
            print("Local servers running but not in the mesh: "
                  + ", ".join(missing))
            print("  add one with:  uncommon-agency doctor --add "
                  + missing[0] + " --write")
    return 0 if (ok and runnable_ok and manifest_ok) else 1


def _save(path: Path, doc: dict) -> dict:
    """Write the config atomically."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(doc, indent=2), encoding="utf-8")
        tmp.replace(path)
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


if __name__ == "__main__":
    raise SystemExit(main())
