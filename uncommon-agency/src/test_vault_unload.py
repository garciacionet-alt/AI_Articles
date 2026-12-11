#!/usr/bin/env python3
"""Acceptance tests for the managed unload runner (v1).

No appliance: deleter/catalog/free-space/reservations are injected.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import vault_sources  # noqa: E402
import vault_unload  # noqa: E402


def _records(count=3, corpus="scratch", box="box-a", by="bridge"):
    return [vault_sources.source_record(
        subject="s", corpus=corpus, box_id=box,
        source_id=f"file-{i:03d}", filename=f"f{i}.md",
        sha256=f"h{i}", chunk_count=2, bytes=100, by=by,
        state="indexed") for i in range(count)]


def _runner(reg, deleter, tmp_path, **kw):
    return vault_unload.UnloadRunner(
        deleter=deleter, registry=reg,
        state_path=tmp_path / "unload_jobs.json",
        reservations_fn=lambda: [], **kw)


def test_token_mismatch_aborts_zero_deletes(tmp_path):
    reg = {"sources": _records()}
    calls = []
    runner = _runner(reg, calls.append, tmp_path)
    with pytest.raises(vault_unload.UnloadRefused):
        runner.start("box-a", "scratch", "wrong-token", synchronous=True)
    assert calls == []


def test_active_reservation_refuses_named(tmp_path):
    reg = {"sources": _records()}
    plan = vault_unload.preview("box-a", "scratch", registry=reg,
                                reservations_fn=lambda: [])
    calls = []
    runner = vault_unload.UnloadRunner(
        deleter=calls.append, registry=reg,
        state_path=tmp_path / "j.json",
        reservations_fn=lambda: [{
            "devices": ["box-a"], "owner": "friendly",
            "purpose": "purge", "state": "active"}])
    with pytest.raises(vault_unload.UnloadRefused, match="reserved by friendly"):
        runner.start("box-a", "scratch", plan["token"], synchronous=True)
    assert calls == []


def test_own_reservation_does_not_refuse(tmp_path):
    reg = {"sources": _records(1)}
    plan = vault_unload.preview("box-a", "scratch", registry=reg,
                                reservations_fn=lambda: [])
    runner = vault_unload.UnloadRunner(
        deleter=lambda sid: None, registry=reg,
        state_path=tmp_path / "j.json",
        reservations_fn=lambda: [{
            "devices": ["box-a"], "owner": "pax", "state": "active"}])
    job = runner.start("box-a", "scratch", plan["token"],
                       requester="pax", synchronous=True)
    assert job["state"] == "done" and job["deleted"] == 1


def test_timeout_queued_or_done_no_retry(tmp_path):
    reg = {"sources": _records(2)}
    plan = vault_unload.preview("box-a", "scratch", registry=reg,
                                reservations_fn=lambda: [])
    calls = []

    def deleter(sid):
        calls.append(sid)
        raise vault_unload.DeleteTimeout("no answer")

    runner = _runner(reg, deleter, tmp_path)
    job = runner.start("box-a", "scratch", plan["token"], synchronous=True)
    assert sorted(calls) == ["file-000", "file-001"]  # once each
    assert job["queued_or_done"] == 2 and job["deleted"] == 0


def test_three_numbers_even_when_reclaim_zero(tmp_path):
    reg = {"sources": _records(2)}
    plan = vault_unload.preview("box-a", "scratch", registry=reg,
                                reservations_fn=lambda: [])
    runner = _runner(reg, lambda sid: None, tmp_path,
                     free_fn=lambda: 1000, catalog_fn=lambda: 5)
    job = runner.start("box-a", "scratch", plan["token"], synchronous=True)
    assert job["requested"] == 2
    assert job["deleted"] == 2
    assert job["reclaimed_bytes"] == 0
    assert "compaction" in job["reclaim_note"] or "compact" in job["reclaim_note"]


def test_inventory_store_bytes_unknown(tmp_path):
    reg = {"sources": _records(2)}
    inv = vault_unload.inventory("box-a", registry=reg,
                                 free_bytes=10, system_bytes=999)
    assert inv["corpus_store_bytes"] is None
    row = inv["corpora"][0]
    assert row["sources"] == 2 and row["document_bytes"] == 200


def test_restart_resume_no_double_submit(tmp_path):
    reg = {"sources": _records(3)}
    plan = vault_unload.preview("box-a", "scratch", registry=reg,
                                reservations_fn=lambda: [])
    state = tmp_path / "j.json"
    # Simulate a job interrupted after one delete.
    job = vault_unload.UnloadJob(
        "unload-test", "box-a", "scratch",
        ["file-000", "file-001", "file-002"])
    job.deleted_ids = ["file-000"]
    job.state = "running"
    state.write_text(json.dumps([job.to_dict()]))
    calls = []
    runner = vault_unload.UnloadRunner(
        deleter=calls.append, registry=reg, state_path=state,
        reservations_fn=lambda: [])
    assert runner.job("unload-test")["state"] == "interrupted"
    done = runner.resume("unload-test", synchronous=True)
    assert sorted(calls) == ["file-001", "file-002"]
    assert done["state"] == "done" and done["deleted"] == 3


def test_observed_skipped_by_default(tmp_path):
    reg = {"sources": _records(1) + _records(1, by="observed")}
    reg["sources"][1]["source_id"] = "file-obs"
    reg["sources"][1]["filename"] = "obs.md"
    plan = vault_unload.preview("box-a", "scratch", registry=reg,
                                reservations_fn=lambda: [])
    calls = []
    runner = _runner(reg, calls.append, tmp_path)
    job = runner.start("box-a", "scratch", plan["token"], synchronous=True)
    assert calls == ["file-000"]
    assert job["skipped"] == 1
