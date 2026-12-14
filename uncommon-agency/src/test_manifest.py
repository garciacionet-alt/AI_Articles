"""The manifest is our curation; the catalogue is the truth.

**What these tests pin.** The manifest says which models serve which
kind of work. The live catalogue says whether this particular
appliance can serve it right now. The candidate is offered only where
both agree.

**Why that matters.** A manifest is a snapshot. A device's catalogue is
live: it changes when the Model Store updates, when a model is loaded
or unloaded, and when a TiinyOS upgrade changes what a box can run.
Baking the intersection into the manifest would make it wrong within
minutes.

**The specific claims.**

1. A candidate is offered only with its target's ACTUAL state - the
   runnable tri-state and its reason, residency, context, NPU.
2. A manifest model that is on NO target is reported as unavailable,
   not silently dropped: the operator curated it, so they should be
   told it is not here.
3. A live model that no class claims is `uncategorized` - offered,
   because the catalogue is the authority on what a device can serve,
   but never sorted into a class on the device's behalf.
4. **Two targets with different models get different candidate sets.**
   That is the whole point of intersecting at read time.
5. The candidate set is in the exact shape the intent contract wants,
   so a harness does not have to translate it.
6. User overrides win over the shipped defaults in every direction.
7. Category membership authorises NOTHING: no cloud fallback, no
   churn, no substitution outside an intent's candidate set.
"""
import json

import pytest

import manifest as MANIFEST
import manifest_resolver as MR
import manifest_overrides as MO


Q4 = "Qwen/Qwen4-35B-A3B"
Q36 = "Qwen/Qwen3.6-35B-A3B"
SAGE = "InternScience/Sage-A1.5-Turbo"
BIGBANG = "endless-frontier/BigBang-v1-Turbo"
CLOUD = "google/gemini-3.8-flash"


def _row(target, model, status="running", ctx=262144, npu=48):
    return {"target": target, "model_id": model, "target_model_id": model,
            "status": status, "context_window": ctx, "npu_usage": npu}


def test_the_manifest_is_versioned_and_dated():
    """A reader can tell what curation they were given."""
    assert MANIFEST.MANIFEST_VERSION, "the manifest must carry a version"
    assert MANIFEST.MANIFEST_SOURCE_DATE, "the manifest must carry a date"
    assert "curated" in MANIFEST.MANIFEST_PROVENANCE.lower(), (
        "the provenance must say it is OUR curation: %s"
        % MANIFEST.MANIFEST_PROVENANCE)
    assert "not an official" in MANIFEST.MANIFEST_PROVENANCE.lower(), (
        "the provenance must say it is not an official Tiiny feed: %s"
        % MANIFEST.MANIFEST_PROVENANCE)
    assert "stale" in MANIFEST.MANIFEST_PROVENANCE.lower(), (
        "the provenance must say the figures can go stale: %s"
        % MANIFEST.MANIFEST_PROVENANCE)


def test_the_manifest_carries_no_estate_shaped_facts():
    """No box names, no addresses, no device keys, no residency policy.

    The manifest is portable: it says what a model is FOR, and never
    what should be LOADED. Which model an operator keeps resident is
    their choice, expressed per target in `keep_resident`.
    """
    text = open(MANIFEST.__file__, encoding="utf-8").read()
    for needle in ("192.168.", "tiiny-"+"a", "tiiny-"+"b", "TIINY_API_KEY",
                   "openrouter"):
        assert needle not in text, (
            "the manifest must not carry %r - it is portable curation, "
            "not estate state" % needle)
    # The residency POLICY is the operator's, and the manifest says so
    # in prose - but it must not SET it. A policy named in a comment is
    # a different thing from a policy in the data.
    assert "keep_resident" not in MANIFEST.CHAT_CATEGORIES.__str__(), (
        "the manifest data must not carry a residency policy")


def test_a_candidate_carries_the_targets_actual_state():
    """The state is the TARGET's, read now - not the manifest's snapshot."""
    rows = {"box-a": [_row("box-a", Q4, "running", 262144, 48),
                          _row("box-a", Q36, "downloaded", 131072, 47)],
            "box-b": [_row("box-b", Q4, "not_downloaded", 262144, 48)]}
    resolved = MR.resolve(rows)
    cands = {(c["target"], c["model"]): c
             for c in resolved["categories"]["code"]["candidates"]}

    ant_q4 = cands[("box-a", Q4)]
    assert ant_q4["runnable"] is True, ant_q4
    assert ant_q4["resident"] is True, ant_q4
    assert ant_q4["context_window"] == 262144, ant_q4
    assert ant_q4["npu_usage"] == 48, ant_q4

    ant_q36 = cands[("box-a", Q36)]
    assert ant_q36["runnable"] is None, (
        "on disk and never started is null, not false: %s" % ant_q36)
    assert ant_q36["resident"] is False, ant_q36
    assert ant_q36["context_window"] == 131072, ant_q36

    # Qwen4 on box B is NOT downloadable there. The row is still
    # REPORTED - with the reason - because silence reads as "nobody
    # said no", and a row that says "not available" is a fact an
    # operator can act on. What matters is that it is not in the
    # candidate SET, so it is never sent.
    octo_q4 = cands[("box-b", Q4)]
    assert octo_q4["runnable"] is False, octo_q4
    assert octo_q4["reason"], (
        "a model that cannot run must say why: %s" % octo_q4)
    assert not MR.candidate_set(resolved, "code") == [], (
        "the set must not be empty")
    assert all(c["target"] != "box-b" for c in
               MR.candidate_set(resolved, "code")), (
        "a model the device cannot run must not be in the set")


def test_two_targets_with_different_models_get_different_candidate_sets():
    """The point of intersecting at read time.

    Box A has Qwen4; Box B does not. So the two boxes offer different
    candidate sets for the same class, and the manifest is the same
    for both.
    """
    rows = {"box-a": [_row("box-a", Q4, "running"),
                          _row("box-a", Q36, "downloaded")],
            "box-b": [_row("box-b", Q36, "running")]}
    resolved = MR.resolve(rows)
    cands = resolved["categories"]["code"]["candidates"]
    by_target = {}
    for c in cands:
        by_target.setdefault(c["target"], set()).add(c["model"])

    assert by_target["box-a"] == {Q4, Q36}, by_target
    assert by_target["box-b"] == {Q36}, (
        "box B cannot serve Qwen4, so its set differs: %s" % by_target)
    # And the manifest is identical for both - the difference is the
    # devices', not the curation's.
    assert MANIFEST.models_for("code")[0] == Q4


def test_a_manifest_model_on_no_target_is_reported_not_dropped():
    """The operator curated it, so they should be told it is not here."""
    rows = {"box-a": [_row("box-a", Q4, "running")]}
    resolved = MR.resolve(rows)
    unavailable = resolved["categories"]["code"]["unavailable"]
    names = [u["model"] for u in unavailable]
    assert Q36 in names, (
        "a manifest model that is on no target must be reported: %s" % names)
    entry = [u for u in unavailable if u["model"] == Q36][0]
    assert "not on any target" in entry["reason"], entry


def test_a_live_model_no_class_claims_is_uncategorized_never_guessed():
    """Offered, but never sorted into a class."""
    rows = {"box-a": [_row("box-a", Q4, "running"),
                          _row("box-a", "some-org/Unknown-Model", "running")]}
    resolved = MR.resolve(rows)
    uncat = [u["model"] for u in resolved["uncategorized"]]
    assert "some-org/Unknown-Model" in uncat, resolved["uncategorized"]
    # And it is in NO category.
    for name, entry in resolved["categories"].items():
        models = [c["model"] for c in entry["candidates"]]
        assert "some-org/Unknown-Model" not in models, (
            "an uncategorized model must not be guessed into %s" % name)


def test_the_candidate_set_is_in_the_intent_shapes_shape():
    """A harness does not have to translate it."""
    rows = {"box-a": [_row("box-a", Q4, "running"),
                          _row("box-a", Q36, "downloaded")]}
    resolved = MR.resolve(rows)
    cands = MR.candidate_set(resolved, "code")
    assert cands, "the code class must have candidates"
    for entry in cands:
        assert set(entry) == {"target", "model"}, entry
        assert isinstance(entry["target"], str) and entry["target"]
        assert isinstance(entry["model"], str) and entry["model"]


def test_a_model_that_cannot_run_is_not_in_the_candidate_set():
    """The set is what may be sent, so it holds only what can run."""
    rows = {"box-a": [_row("box-a", Q4, "not_downloaded")]}
    resolved = MR.resolve(rows)
    cands = MR.candidate_set(resolved, "code")
    assert all(c["model"] != Q4 for c in cands), (
        "a model that cannot run must not be in the set: %s" % cands)


def test_user_overrides_win_in_every_direction():
    """Recategorise, reorder, disable, drop a class."""
    rows = {"box-a": [_row("box-a", Q4, "running"),
                          _row("box-a", Q36, "running"),
                          _row("box-a", SAGE, "running")]}
    base = MR.resolve(rows)
    assert [c["model"] for c in base["categories"]["code"]["candidates"]
            if c["target"] == "box-a"][0] == Q4

    # Reorder: the operator puts Qwen3.6 first.
    reordered = MR.resolve(rows, {"categories": {"code": [Q36, Q4]}})
    assert [c["model"] for c in
            reordered["categories"]["code"]["candidates"]
            if c["target"] == "box-a"][0] == Q36

    # Recategorise: Qwen4 moves to the research class.
    recategorised = MR.resolve(rows, {"categories": {"research": [Q4]}})
    research_models = [c["model"] for c in
                       recategorised["categories"]["research"]["candidates"]]
    assert Q4 in research_models, recategorised["categories"]["research"]

    # Disable a model everywhere.
    disabled = MR.resolve(rows, {"disable": [Q4]})
    for entry in disabled["categories"].values():
        for c in entry["candidates"]:
            assert c["model"] != Q4, c

    # Drop a class entirely.
    dropped = MR.resolve(rows, {"drop_categories": ["browser"]})
    assert "browser" not in dropped["categories"], dropped["categories"]


def test_the_overrides_file_survives_an_upgrade():
    """It lives beside the config, not in the package files.

    So a package upgrade cannot overwrite it, and the operator's
    curation is still theirs afterwards.
    """
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as tmp:
        path = MO.save({"categories": {"code": [Q36]}, "disable": [Q4]}, tmp)
        assert Path(path).exists()
        # The file is JSON a person can read and edit.
        raw = json.loads(Path(path).read_text())
        assert raw["categories"]["code"] == [Q36], raw
        # And it loads back.
        loaded = MO.load(tmp)
        assert loaded["categories"]["code"] == [Q36], loaded
        assert loaded["disable"] == [Q4], loaded


def test_a_broken_overrides_file_is_reported_not_guessed():
    """A typo in the JSON cannot silently change what is offered."""
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as tmp:
        Path(MO.overrides_path(tmp)).write_text("{not json")
        loaded = MO.load(tmp)
        assert loaded == {}, (
            "a broken override file must not be guessed at: %s" % loaded)


def test_the_doctor_reports_the_three_things_an_operator_needs():
    """The version, the unknown live models, and what is missing."""
    rows = {"box-a": [_row("box-a", Q4, "running"),
                          _row("box-a", "some-org/Unknown", "running")]}
    resolved = MR.resolve(rows)
    report = MR.doctor_report(resolved, rows)
    assert report["version"] == MANIFEST.MANIFEST_VERSION, report
    assert "some-org/Unknown" in report["unknown_live_models"], report
    # A manifest model on no target is reported.
    missing = [(m["category"], m["model"])
               for m in report["manifest_models_missing_from_all_targets"]]
    assert ("code", Q36) in missing, missing


def test_category_membership_authorises_nothing():
    """The manifest produces a SET. It grants no permission.

    Membership in a class is not consent to a cloud fallback, not
    consent to model churn, and not consent to substitute outside an
    authorised intent candidate set. The resolver has no way to grant
    any of those - and it must not be able to.
    """
    text = open(MR.__file__, encoding="utf-8").read()
    for needle in ("policy.chat.secondary", "failover_to", "secondary"):
        assert needle not in text, (
            "the resolver must not reference a fallback: %s" % needle)
    # And no cloud target can be introduced by the manifest.
    manifest_text = open(MANIFEST.__file__, encoding="utf-8").read()
    for needle in ("openrouter",):  # local model ids may contain vendor names
        assert needle not in manifest_text.lower(), (
            "the manifest must not name a cloud provider: %s" % needle)


def test_the_manifest_carries_no_context_or_npu_figures():
    """They go stale, so the live catalogue supplies them.

    The manifest says what a model is FOR. The device says how big it
    is and how much context it holds.
    """
    for name, models in MANIFEST.categories().items():
        for model in models:
            assert isinstance(model, str) and "/" in model, (
                "a manifest entry is a model id: %r" % (model,))
    # The figures live in the resolver's OUTPUT, read from the device.
    rows = {"box-a": [_row("box-a", Q4, "running", 999999, 11)]}
    resolved = MR.resolve(rows)
    cands = [c for c in resolved["categories"]["code"]["candidates"]
             if c["model"] == Q4]
    assert cands and cands[0]["context_window"] == 999999, (
        "the CONTEXT must come from the device, not the manifest: %s" % cands)


def test_overrides_add_remove_reset_helpers(tmp_path):
    """Operators can add custom/ported models, remove them, or reset category."""
    tmp = str(tmp_path)
    custom = "custom-org/MyPortedModel-35B"

    # Add custom model
    data = MO.add_model_to_category("code", custom, config_dir=tmp)
    assert custom in data["categories"]["code"]

    # Reorder category
    reordered = [custom, Q4, Q36]
    data = MO.set_category_models("code", reordered, config_dir=tmp)
    assert data["categories"]["code"] == reordered

    # Remove model
    data = MO.remove_model_from_category("code", Q4, config_dir=tmp)
    assert Q4 not in data["categories"]["code"]
    assert custom in data["categories"]["code"]

    # Reset category
    data = MO.reset_category("code", config_dir=tmp)
    assert "code" not in data.get("categories", {})


def test_full_downloadable_catalogue_and_non_chat_guard():
    cats = MANIFEST.categories()
    assert all(len(v) == len(set(v)) for v in cats.values())
    assert len(set().union(*[set(v) for v in MANIFEST.SPECIAL_CATEGORIES.values()])) == 114
    for cls in ("code", "general", "vision"):
        assert Q4 in cats[cls]
        assert "thinkingmachines/Inkling-2-Mini" in cats[cls]
    rows = {"box": [_row("box", m, "running") for m in
                    set().union(*[set(v) for v in cats.values()])]}
    resolved = MR.resolve(rows)
    for cls in MANIFEST.SPECIAL_CATEGORIES:
        assert MR.candidate_set(resolved, cls) == []
    chat_models = set().union(*[set(v) for v in MANIFEST.CHAT_CATEGORIES.values()])
    for cls in MANIFEST.CHAT_CATEGORIES:
        assert {c["model"] for c in MR.candidate_set(resolved, cls)} <= chat_models
