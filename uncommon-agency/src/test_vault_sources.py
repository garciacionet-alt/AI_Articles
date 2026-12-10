#!/usr/bin/env python3
"""Tests for the Tiiny Vault source registry.

These run without a Tiiny box: the registry owns its file through an
environment variable, so the suite reads and writes a manifest under
tmp_path and never touches the live one.

A rule that cannot be shown to fail against a wrong answer is not a
rule. Every test here asserts something concrete about the default-deny
behaviour, because that behaviour is the reason this module exists.
"""

from __future__ import annotations

import json
import os
import sys

import pytest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import vault_sources  # noqa: E402


# ----------------------------------------------------------------- fixture


def _manifest(tmp_path: Path, payload: dict) -> Path:
    """Write a manifest and point the registry at it."""
    path = tmp_path / "vault_manifest.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    os.environ["TIINY_VAULT_MANIFEST"] = str(path)
    return path


def _bridge_record(**overrides) -> dict:
    fields = {
        "subject": "coding",
        "corpus": "owasp",
        "box_id": "box-a",
        "source_id": "file-bridge01",
        "filename": "sheet.md",
        "sha256": "abc123",
        "chunk_count": 3,
        "by": "bridge",
        "state": "indexed",
    }
    fields.update(overrides)
    return fields


# ------------------------------------------------------------------- tests


def test_a_source_the_registry_has_never_seen_is_never_deleted(tmp_path):
    _manifest(tmp_path, {"sources": []})
    allowed, reason = vault_sources.may_delete("file-neverseen")
    assert allowed is False
    assert reason
    assert "file-neverseen" in reason


def test_an_observed_source_is_never_deleted(tmp_path):
    _manifest(tmp_path, {"sources": [
        vault_sources.source_record(source_id="file-observed1", by="observed"),
    ]})
    allowed, reason = vault_sources.may_delete("file-observed1")
    assert allowed is False
    assert reason
    assert "file-observed1" in reason


def test_a_bridge_source_may_be_deleted(tmp_path):
    _manifest(tmp_path, {"sources": [
        vault_sources.source_record(source_id="file-bridge01", by="bridge"),
    ]})
    allowed, reason = vault_sources.may_delete("file-bridge01")
    assert allowed is True
    assert reason == ""


def test_a_legacy_files_entry_is_read_as_a_source(tmp_path):
    _manifest(tmp_path, {"files": {"box-a/owasp": {"sheet.md": {
        "sha256": "abc123", "source_id": "file-legacy01",
        "chunks": 7, "ingested_at": "2026-12-01T00:00:00+0000",
        "by": "bridge",
    }}}})
    sources = vault_sources.list_sources()
    assert len(sources) == 1
    record = sources[0]
    assert record["box_id"] == "box-a"
    assert record["corpus"] == "owasp"
    assert record["filename"] == "sheet.md"
    assert record["sha256"] == "abc123"
    assert record["chunk_count"] == 7
    assert record["by"] == "bridge"


def test_a_source_in_both_sections_is_one_source(tmp_path):
    _manifest(tmp_path, {
        "files": {"box-a/owasp": {"sheet.md": {
            "sha256": "from-legacy", "source_id": "file-both01",
            "chunks": 4, "by": "bridge",
        }}},
        "sources": [
            vault_sources.source_record(
                box_id="box-a", corpus="owasp", filename="sheet.md",
                source_id="file-both01", sha256="from-new", by="bridge"),
        ],
    })
    sources = vault_sources.list_sources()
    assert len(sources) == 1
    # The newer entry's non-empty field wins.
    assert sources[0]["sha256"] == "from-new"
    # ...and the legacy entry still fills in what the newer one omits.
    assert sources[0]["chunk_count"] == 4


def test_a_missing_manifest_is_an_empty_registry(tmp_path):
    os.environ["TIINY_VAULT_MANIFEST"] = str(tmp_path / "does-not-exist.json")
    assert vault_sources.read_registry() == {}
    assert vault_sources.list_sources() == []


def test_an_unreadable_manifest_is_an_empty_registry(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{not json at all", encoding="utf-8")
    os.environ["TIINY_VAULT_MANIFEST"] = str(path)
    assert vault_sources.read_registry() == {}


def test_the_registry_round_trips_through_a_write(tmp_path):
    path = tmp_path / "vault_manifest.json"
    os.environ["TIINY_VAULT_MANIFEST"] = str(path)
    stored = vault_sources.upsert_source(
        vault_sources.source_record(**_bridge_record()), path=path)
    assert stored["source_id"] == "file-bridge01"
    back = vault_sources.read_registry(path)
    records = vault_sources.list_sources(back)
    assert len(records) == 1
    assert records[0]["source_id"] == "file-bridge01"
    assert records[0]["filename"] == "sheet.md"
    assert records[0]["by"] == "bridge"


def test_the_registry_write_is_atomic_and_private(tmp_path):
    path = tmp_path / "vault_manifest.json"
    os.environ["TIINY_VAULT_MANIFEST"] = str(path)
    vault_sources.write_registry({"sources": []}, path)
    assert path.exists()
    assert oct(path.stat().st_mode & 0o777) == oct(0o600)
    # No temporary file is left behind.
    leftovers = [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_find_by_filename_attributes_a_passage(tmp_path):
    _manifest(tmp_path, {"sources": [
        vault_sources.source_record(**_bridge_record()),
    ]})
    found = vault_sources.find_by_filename("box-a", "sheet.md")
    assert found is not None
    assert found["source_id"] == "file-bridge01"
    assert vault_sources.attribute("sheet.md", "box-a")["source_id"] == "file-bridge01"


def test_an_unknown_filename_is_unattributed_not_guessed(tmp_path):
    _manifest(tmp_path, {"sources": [
        vault_sources.source_record(**_bridge_record()),
    ]})
    assert vault_sources.attribute("never-seen.md", "box-a") is None
    assert vault_sources.find_by_filename("box-a", "never-seen.md") is None


def test_a_removed_source_is_kept_as_a_record(tmp_path):
    path = tmp_path / "vault_manifest.json"
    os.environ["TIINY_VAULT_MANIFEST"] = str(path)
    vault_sources.upsert_source(
        vault_sources.source_record(**_bridge_record()), path=path)
    updated = vault_sources.mark_state("file-bridge01", "removed", path=path)
    assert updated is not None
    assert updated["state"] == "removed"
    # The record survives the removal.
    records = vault_sources.list_sources(vault_sources.read_registry(path))
    assert len(records) == 1
    assert records[0]["state"] == "removed"


def test_mark_state_rejects_an_unknown_state(tmp_path):
    _manifest(tmp_path, {"sources": [
        vault_sources.source_record(**_bridge_record()),
    ]})
    try:
        vault_sources.mark_state("file-bridge01", "banana")
    except ValueError:
        pass
    else:
        raise AssertionError("an unknown state must raise ValueError")


def test_forget_source_removes_the_record(tmp_path):
    path = tmp_path / "vault_manifest.json"
    os.environ["TIINY_VAULT_MANIFEST"] = str(path)
    vault_sources.upsert_source(
        vault_sources.source_record(**_bridge_record()), path=path)
    assert vault_sources.forget_source("file-bridge01", path=path) is True
    records = vault_sources.list_sources(vault_sources.read_registry(path))
    assert records == []
    # Forgetting something that is not there says so.
    assert vault_sources.forget_source("file-bridge01", path=path) is False


# ------------------------------------------------------- ownership default


def test_an_unrecognised_owner_is_normalised_to_observed(tmp_path):
    record = vault_sources.source_record(source_id="file-x", by="somebody-else")
    assert record["by"] == "observed"


def test_a_record_with_no_owner_is_observed_not_bridge(tmp_path):
    record = vault_sources.source_record(source_id="file-x")
    assert record["by"] == "observed"


def test_every_record_carries_every_key(tmp_path):
    record = vault_sources.source_record(source_id="file-x")
    for key in ("subject", "corpus", "box_id", "source_id", "filename", "title",
                "publisher", "source_url", "published_at", "captured_at",
                "sha256", "bytes", "chunk_count", "ingested_at", "by",
                "state", "expires_at", "last_checked_at"):
        assert key in record


def test_ownership_is_none_for_an_unknown_id(tmp_path):
    _manifest(tmp_path, {"sources": []})
    assert vault_sources.ownership("file-neverseen") is None


def test_a_legacy_entry_is_never_deletable_when_observed(tmp_path):
    _manifest(tmp_path, {"files": {"box-a/owasp": {"old.md": {
        "sha256": "x", "source_id": "file-old01", "chunks": 1,
        "by": "observed",
    }}}})
    allowed, reason = vault_sources.may_delete("file-old01")
    assert allowed is False
    assert reason


def test_sources_for_box_and_corpus_filter(tmp_path):
    _manifest(tmp_path, {"sources": [
        vault_sources.source_record(source_id="file-a", box_id="box-a",
                                    corpus="owasp", filename="a.md"),
        vault_sources.source_record(source_id="file-b", box_id="box-a",
                                    corpus="osv", filename="b.md"),
        vault_sources.source_record(source_id="file-c", box_id="box-b",
                                    corpus="owasp", filename="c.md"),
    ]})
    assert len(vault_sources.sources_for_box("box-a")) == 2
    assert len(vault_sources.sources_for_corpus("box-a", "owasp")) == 1
    assert len(vault_sources.sources_for_corpus("box-b", "owasp")) == 1


def test_the_subject_comes_from_the_subjects_map_when_the_record_has_none(tmp_path):
    _manifest(tmp_path, {"files": {"box-a/owasp": {"sheet.md": {
        "sha256": "x", "source_id": "file-sub01", "chunks": 1, "by": "bridge",
    }}}})
    records = vault_sources.list_sources(subjects={"box-a": "coding"})
    assert records[0]["subject"] == "coding"
    # With no subjects map, the subject stays empty rather than guessed.
    records = vault_sources.list_sources()
    assert records[0]["subject"] == ""


def test_get_source_finds_by_box_corpus_and_filename(tmp_path):
    _manifest(tmp_path, {"sources": [
        vault_sources.source_record(**_bridge_record()),
    ]})
    found = vault_sources.get_source("box-a", "owasp", "sheet.md")
    assert found is not None
    assert found["source_id"] == "file-bridge01"
    assert vault_sources.get_source("box-a", "owasp", "other.md") is None

# --------------------------- the live-registry write guard


def test_writing_the_live_registry_needs_explicit_permission(tmp_path, monkeypatch):
    """A write to the live registry must be asked for, not assumed.

    The registry and the freshness record are one file, so a write aimed
    at the live one rewrites every source record the mesh holds. On
    2026-12-04 a probe did exactly that and replaced 600 records with an
    empty stub.
    """
    live = tmp_path / "live" / "vault_manifest.json"
    live.parent.mkdir(parents=True)
    live.write_text(json.dumps({"sources": [
        vault_sources.source_record(**_bridge_record()),
    ]}))
    monkeypatch.setattr(vault_sources, "DEFAULT_REGISTRY_PATH", live)
    monkeypatch.setenv("TIINY_VAULT_MANIFEST", str(live))

    with pytest.raises(ValueError) as excinfo:
        vault_sources.write_registry({"sources": []}, live)
    assert "allow_live" in str(excinfo.value)
    # The file is untouched.
    assert json.loads(live.read_text())["sources"]


def test_an_explicit_path_is_not_the_live_registry(tmp_path, monkeypatch):
    """A scratch path writes freely, even one that does not exist yet."""
    monkeypatch.setattr(vault_sources, "DEFAULT_REGISTRY_PATH",
                        tmp_path / "live" / "vault_manifest.json")
    scratch = tmp_path / "scratch.json"
    vault_sources.write_registry({"sources": []}, scratch)
    assert scratch.exists()


def test_the_live_registry_refuses_to_drop_source_records(tmp_path, monkeypatch):
    """Deleting records is not a side effect of an ordinary write.

    A removed source keeps its record with the state set to "removed", so
    a payload carrying fewer records than the file holds is a write that
    lost data.
    """
    live = tmp_path / "live" / "vault_manifest.json"
    live.parent.mkdir(parents=True)
    live.write_text(json.dumps({"sources": [
        vault_sources.source_record(**_bridge_record()),
        vault_sources.source_record(**_bridge_record()),
    ]}))
    monkeypatch.setattr(vault_sources, "DEFAULT_REGISTRY_PATH", live)
    monkeypatch.setenv("TIINY_VAULT_MANIFEST", str(live))

    with pytest.raises(ValueError) as excinfo:
        vault_sources.write_registry({"sources": []}, live, allow_live=True)
    assert "would drop 2 source record(s)" in str(excinfo.value)
    assert len(json.loads(live.read_text())["sources"]) == 2


def test_a_write_that_keeps_the_records_is_allowed(tmp_path, monkeypatch):
    """The guard stops data loss, not deliberate work."""
    live = tmp_path / "live" / "vault_manifest.json"
    live.parent.mkdir(parents=True)
    records = [vault_sources.source_record(**_bridge_record()),
               vault_sources.source_record(**_bridge_record())]
    live.write_text(json.dumps({"sources": records}))
    monkeypatch.setattr(vault_sources, "DEFAULT_REGISTRY_PATH", live)
    monkeypatch.setenv("TIINY_VAULT_MANIFEST", str(live))

    vault_sources.write_registry({"sources": records + [
        vault_sources.source_record(**_bridge_record())]}, live, allow_live=True)
    assert len(json.loads(live.read_text())["sources"]) == 3


def test_erasing_a_record_is_the_one_write_that_may_drop_one(tmp_path, monkeypatch):
    """forget_source() is deliberate erasure, so it is allowed to drop."""
    live = tmp_path / "live" / "vault_manifest.json"
    live.parent.mkdir(parents=True)
    live.write_text(json.dumps({"sources": [
        vault_sources.source_record(**_bridge_record()),
    ]}))
    monkeypatch.setattr(vault_sources, "DEFAULT_REGISTRY_PATH", live)
    monkeypatch.setenv("TIINY_VAULT_MANIFEST", str(live))

    assert vault_sources.forget_source("file-bridge01", path=live,
                                       allow_live=True) is True
    assert json.loads(live.read_text())["sources"] == []


def test_a_removed_source_keeps_its_record(tmp_path, monkeypatch):
    """The lifecycle answer to removal is a state, not a deletion."""
    live = tmp_path / "live" / "vault_manifest.json"
    live.parent.mkdir(parents=True)
    live.write_text(json.dumps({"sources": [
        vault_sources.source_record(**_bridge_record()),
    ]}))
    monkeypatch.setattr(vault_sources, "DEFAULT_REGISTRY_PATH", live)
    monkeypatch.setenv("TIINY_VAULT_MANIFEST", str(live))

    updated = vault_sources.mark_state("file-bridge01", "removed", path=live,
                                        allow_live=True)
    assert updated is not None
    assert updated["state"] == "removed"
    assert len(json.loads(live.read_text())["sources"]) == 1


# ---------------------------------------------------------------- custody
# Custody is a separate axis from provenance (D6). Provenance says the
# mesh wrote it or found it; custody says a person has claimed it. The
# case that matters is the one the old model could not express: a source
# the mesh FOUND in a vault that was already full, which a person then
# claims. It stays observed forever, and it becomes removable.


def test_a_source_the_mesh_wrote_is_managed_by_default():
    record = vault_sources.source_record(source_id="file-a", by="bridge")
    assert record["managed"] == "managed"


def test_a_source_the_mesh_found_is_not_managed_by_default():
    record = vault_sources.source_record(source_id="file-b", by="observed")
    assert record["managed"] == ""


def test_an_explicit_managed_overrides_the_default():
    record = vault_sources.source_record(source_id="file-c", by="bridge",
                                         managed="")
    assert record["managed"] == ""


def test_claiming_records_who_and_when():
    reg = {"sources": [vault_sources.source_record(
        source_id="file-d", by="observed", filename="d.md")]}
    ok, reason = vault_sources.claim_source(
        "file-d", who="operator", when="2026-12-05T00:00:00Z",
        category="corpus", registry=reg)
    assert ok, reason
    rec = reg["sources"][0]
    assert rec["managed"] == "managed"
    assert rec["claimed_by"] == "operator"
    assert rec["claimed_at"] == "2026-12-05T00:00:00Z"
    assert rec["category"] == "corpus"


def test_claiming_does_not_rewrite_provenance(tmp_path):
    """A claimed source the mesh found is still observed."""
    path = _manifest(tmp_path, {"sources": [vault_sources.source_record(
        source_id="file-e", by="observed")]})
    ok, reason = vault_sources.claim_source("file-e", who="operator", path=path)
    assert ok, reason
    reg = json.loads(path.read_text())
    assert reg["sources"][0]["by"] == "observed"
    assert reg["sources"][0]["managed"] == "managed"


def test_claiming_makes_an_observed_source_deletable():
    """This is the case the old model could not express."""
    reg = {"sources": [vault_sources.source_record(
        source_id="file-f", by="observed")]}
    allowed, reason = vault_sources.may_delete("file-f", registry=reg)
    assert allowed is False
    vault_sources.claim_source("file-f", who="operator", registry=reg)
    allowed, reason = vault_sources.may_delete("file-f", registry=reg)
    assert allowed is True, reason


def test_releasing_removes_the_deletability():
    reg = {"sources": [vault_sources.source_record(
        source_id="file-g", by="bridge")]}
    assert vault_sources.may_delete("file-g", registry=reg)[0] is True
    vault_sources.release_source("file-g", registry=reg)
    allowed, reason = vault_sources.may_delete("file-g", registry=reg)
    assert allowed is False
    assert "claimed" in reason


def test_an_unknown_id_is_still_never_deletable(tmp_path):
    _manifest(tmp_path, {"sources": []})
    allowed, reason = vault_sources.may_delete("file-never-seen")
    assert allowed is False
    assert "no record" in reason


def test_claiming_an_unknown_id_is_refused(tmp_path):
    _manifest(tmp_path, {"sources": []})
    ok, reason = vault_sources.claim_source("file-never-seen")
    assert ok is False
    assert "no record" in reason


# ------------------------------------------------------- eviction by custody


def test_a_claimed_observed_source_is_evictable():
    reg = {"sources": [
        vault_sources.source_record(source_id="file-x", by="observed",
                                    box_id="box", corpus="c", filename="x.md"),
    ]}
    ok, reason = vault_sources.claim_source("file-x", who="operator",
                                            registry=reg)
    assert ok, reason
    plan = vault_sources.evict_plan("box", "c", registry=reg)
    assert plan["owned"]["count"] == 1
    assert plan["observed"]["count"] == 0


def test_an_unclaimed_source_is_not_evictable():
    reg = {"sources": [
        vault_sources.source_record(source_id="file-y", by="observed",
                                    box_id="box", corpus="c", filename="y.md"),
    ]}
    plan = vault_sources.evict_plan("box", "c", registry=reg)
    assert plan["owned"]["count"] == 0
    assert plan["observed"]["count"] == 1
    assert plan["blocked"]


def test_include_observed_claims_before_deleting():
    reg = {"sources": [
        vault_sources.source_record(source_id="file-z", by="observed",
                                    box_id="box", corpus="c", filename="z.md"),
    ]}
    plan = vault_sources.evict_plan("box", "c", registry=reg)
    deleted = []
    result = vault_sources.evict_apply(
        "box", "c", plan["token"], include_observed=True,
        claim_by="operator", registry=reg,
        deleter=lambda sid: deleted.append(sid))
    assert deleted == ["file-z"]
    assert result["evicted"] == ["file-z"]
    # the claim was recorded before the deletion
    assert reg["sources"][0]["managed"] == "managed"
    assert reg["sources"][0]["claimed_by"] == "operator"


# ------------------------------------------------------- catalogue writes


def test_a_catalogued_source_is_observed_and_unmanaged(tmp_path):
    """The catalogue describes; it never takes custody."""
    reg = {"sources": []}
    stored = vault_sources.catalog_source(
        {"source_id": "file-x", "filename": "x.md", "bytes": 10,
         "chunk_count": 2, "category": "corpus"},
        registry=reg)
    assert stored["by"] == "observed"
    assert stored["managed"] == ""
    assert stored["category"] == "corpus"
    assert len(reg["sources"]) == 1


def test_a_catalogued_source_is_written_to_the_registry(tmp_path):
    path = _manifest(tmp_path, {"sources": []})
    vault_sources.catalog_source(
        {"source_id": "file-y", "filename": "y.md"}, path=path)
    reg = json.loads(path.read_text())
    assert len(reg["sources"]) == 1
    assert reg["sources"][0]["source_id"] == "file-y"


def test_cataloguing_twice_does_not_duplicate(tmp_path):
    reg = {"sources": []}
    vault_sources.catalog_source({"source_id": "file-z"}, registry=reg)
    vault_sources.catalog_source({"source_id": "file-z"}, registry=reg)
    assert len(reg["sources"]) == 1


def test_cataloguing_keeps_a_bridge_source_bridge(tmp_path):
    """The mesh wrote it; the catalogue must not downgrade that."""
    reg = {"sources": [vault_sources.source_record(
        source_id="file-b", by="bridge", filename="b.md")]}
    vault_sources.catalog_source({"source_id": "file-b"}, registry=reg)
    assert reg["sources"][0]["by"] == "bridge"


def test_cataloguing_does_not_unclaim_a_claimed_source(tmp_path):
    """Re-running the catalogue must not silently undo an adoption."""
    reg = {"sources": [vault_sources.source_record(
        source_id="file-c", by="observed", filename="c.md")]}
    vault_sources.claim_source("file-c", who="operator", registry=reg)
    vault_sources.catalog_source({"source_id": "file-c"}, registry=reg)
    assert reg["sources"][0]["managed"] == "managed"
    assert reg["sources"][0]["claimed_by"] == "operator"


def test_cataloguing_cannot_grant_management(tmp_path):
    """A caller cannot smuggle custody in through the catalogue."""
    reg = {"sources": []}
    stored = vault_sources.catalog_source(
        {"source_id": "file-d", "managed": "managed",
         "claimed_by": "someone", "by": "bridge"},
        registry=reg)
    assert stored["managed"] == ""
    assert stored["claimed_by"] == ""
    assert stored["by"] == "observed"


# ------------------------------------------------------------ adoption


def test_adopting_names_the_corpus_and_claims_the_source(tmp_path):
    reg = {"sources": [vault_sources.source_record(
        source_id="file-ad1", by="observed", filename="a.md")]}
    ok, reason = vault_sources.adopt_source(
        "file-ad1", corpus="sheets", who="operator", registry=reg)
    assert ok, reason
    rec = reg["sources"][0]
    assert rec["corpus"] == "sheets"
    assert rec["category"] == "corpus"
    assert rec["managed"] == "managed"
    assert rec["claimed_by"] == "operator"


def test_adopting_does_not_duplicate_the_record(tmp_path):
    """Naming a corpus changes the record's identity. It must not
    append a second row for the same document."""
    reg = {"sources": [vault_sources.source_record(
        source_id="file-ad2", by="observed", filename="b.md")]}
    vault_sources.adopt_source("file-ad2", corpus="sheets", registry=reg)
    assert len(reg["sources"]) == 1
    assert reg["sources"][0]["corpus"] == "sheets"


def test_adopting_leaves_provenance_alone(tmp_path):
    reg = {"sources": [vault_sources.source_record(
        source_id="file-ad3", by="observed", filename="c.md")]}
    vault_sources.adopt_source("file-ad3", corpus="sheets", registry=reg)
    assert reg["sources"][0]["by"] == "observed"


def test_adopting_an_unknown_source_is_refused(tmp_path):
    _manifest(tmp_path, {"sources": []})
    ok, reason = vault_sources.adopt_source("file-nope", corpus="sheets")
    assert ok is False
    assert "no record" in reason


def test_claiming_a_source_does_not_duplicate_it(tmp_path):
    """A claim is an update, not an insert."""
    reg = {"sources": [vault_sources.source_record(
        source_id="file-ad4", by="observed", filename="d.md")]}
    vault_sources.claim_source("file-ad4", who="operator", registry=reg)
    assert len(reg["sources"]) == 1
    assert reg["sources"][0]["managed"] == "managed"


def test_releasing_a_source_does_not_duplicate_it(tmp_path):
    reg = {"sources": [vault_sources.source_record(
        source_id="file-ad5", by="bridge", filename="e.md")]}
    vault_sources.release_source("file-ad5", registry=reg)
    assert len(reg["sources"]) == 1
    assert reg["sources"][0]["managed"] == ""


def test_adopting_a_source_twice_keeps_one_record(tmp_path):
    reg = {"sources": [vault_sources.source_record(
        source_id="file-ad6", by="observed", filename="f.md")]}
    vault_sources.adopt_source("file-ad6", corpus="one", registry=reg)
    vault_sources.adopt_source("file-ad6", corpus="two", registry=reg)
    assert len(reg["sources"]) == 1
    assert reg["sources"][0]["corpus"] == "two"


# ------------------------------------------- removed sources are not present


def test_a_removed_source_is_not_a_source_of_its_corpus(tmp_path):
    """A source that was removed is no longer in the corpus it belonged to.

    It is not on the appliance any more, so a count that includes it
    cannot be corroborated by the box.
    """
    reg = {"sources": [
        vault_sources.source_record(source_id="file-here01", by="bridge",
                                    corpus="owasp", box_id="box-a",
                                    filename="here.md"),
        vault_sources.source_record(source_id="file-gone01", by="bridge",
                                    corpus="owasp", box_id="box-a",
                                    filename="gone.md", state="removed"),
    ]}
    live = vault_sources.sources_for_corpus("box-a", "owasp", registry=reg)
    assert [r["source_id"] for r in live] == ["file-here01"]


def test_a_removed_source_is_still_kept_as_a_record(tmp_path):
    """Excluding it from the corpus listing must not erase the record.

    The removal stays on the record, so the audit trail still shows
    what happened.
    """
    reg = {"sources": [
        vault_sources.source_record(source_id="file-gone02", by="bridge",
                                    corpus="owasp", box_id="box-a",
                                    filename="gone.md", state="removed"),
    ]}
    vault_sources.sources_for_corpus("box-a", "owasp", registry=reg)
    assert len(reg["sources"]) == 1
    assert reg["sources"][0]["source_id"] == "file-gone02"
    assert reg["sources"][0]["state"] == "removed"


def test_the_whole_registry_still_lists_removed_sources(tmp_path):
    """list_sources is the audit view: it keeps the removed records."""
    reg = {"sources": [
        vault_sources.source_record(source_id="file-gone03", by="bridge",
                                    corpus="owasp", box_id="box-a",
                                    filename="gone.md", state="removed"),
    ]}
    every = vault_sources.list_sources(reg)
    assert [r["source_id"] for r in every] == ["file-gone03"]
