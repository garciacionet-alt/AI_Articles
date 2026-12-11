#!/usr/bin/env python3
"""Acceptance tests for the uninstall mechanism (v1).

No appliance: the deleter, the reservations reader and the ledger are
injected, so every test runs against a scratch registry in tmp_path and
touches nothing live.
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import uninstall  # noqa: E402
import vault_sources  # noqa: E402


def _records(count=3, corpus="scratch", box="box-a", by="bridge",
             managed="managed", state="indexed", prefix="file"):
    """Records that are distinct sources.

    Identity in the registry is (box_id, corpus, filename), so the
    filename has to differ per prefix: two records sharing a filename
    are one source, and the newer one merges over the older - which
    would quietly turn an "observed" fixture into an owned one.
    """
    return [vault_sources.source_record(
        subject="s", corpus=corpus, box_id=box,
        source_id=f"{prefix}-{i:03d}", filename=f"{prefix}-{i}.md",
        sha256=f"h{i}", chunk_count=2, bytes=100, by=by,
        managed=managed, state=state) for i in range(count)]


def _write_registry(tmp_path, records):
    path = tmp_path / "registry.json"
    path.write_text(json.dumps({"sources": records, "files": {}}),
                    encoding="utf-8")
    return path


def _plan(boxes=("box-a",), corpora=("scratch",), models=(), **kw):
    kw.setdefault("reservations_fn", lambda: [])
    return uninstall.plan(list(boxes), list(corpora), list(models), **kw)


# ------------------------------------------------------------- the scope


def test_empty_scope_is_refused():
    with pytest.raises(uninstall.UninstallRefused, match="explicit scope"):
        uninstall.plan()


def test_box_without_corpus_is_refused():
    with pytest.raises(uninstall.UninstallRefused, match="no corpus"):
        uninstall.plan(["box-a"], [])


def test_corpus_without_box_is_refused():
    with pytest.raises(uninstall.UninstallRefused, match="no box"):
        uninstall.plan([], ["scratch"])


def test_unknown_metadata_policy_is_refused():
    with pytest.raises(uninstall.UninstallRefused, match="not a metadata policy"):
        _plan(metadata_policy="purge")


def test_default_policy_is_keep():
    assert _plan(registry={"sources": _records()})["metadata_policy"] == "keep"


# -------------------------------------------------------------- the plan


def test_plan_counts_owned_observed_and_unknown():
    reg = {"sources": _records(3) + _records(1, by="observed", managed="",
                                            prefix="obs")}
    row = _plan(registry=reg)["corpora"][0]
    assert row["owned"]["count"] == 3
    assert row["observed"]["count"] == 1
    assert row["unknown"]["count"] == 0


def test_plan_writes_nothing(tmp_path):
    path = _write_registry(tmp_path, _records(3))
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    result = uninstall.plan(["box-a"], ["scratch"],
                            registry=vault_sources.read_registry(path),
                            reservations_fn=lambda: [])
    after = hashlib.sha256(path.read_bytes()).hexdigest()
    assert before == after
    assert result["applied"] is False
    assert result["backup"] is None
    assert sorted(p.name for p in tmp_path.glob("*.bak-*")) == []


def test_already_removed_records_are_not_replanned():
    reg = {"sources": _records(2) + _records(1, state="removed",
                                             prefix="gone")}
    row = _plan(registry=reg)["corpora"][0]
    assert row["owned"]["count"] == 2


def test_held_box_is_refused_in_the_plan():
    reg = {"sources": _records(2)}
    result = _plan(registry=reg, requester="tester", reservations_fn=lambda: [{
        "devices": ["box-a"], "owner": "friendly", "purpose": "purge",
        "state": "active"}])
    assert "reserved by friendly" in result["corpora"][0]["refusals"][0]


def test_own_reservation_does_not_refuse():
    reg = {"sources": _records(2)}
    result = _plan(registry=reg, requester="tester", reservations_fn=lambda: [{
        "devices": ["box-a"], "owner": "tester", "state": "active"}])
    assert result["corpora"][0]["refusals"] == []


def test_registry_delete_gate_refuses_the_whole_corpus(monkeypatch):
    """A second, independent gate: the registry's own may_delete.

    The engine partitions by custody; this module also asks the
    registry's delete gate about every id it would remove, and a single
    refusal refuses the corpus rather than silently removing less than
    the plan said.
    """
    reg = {"sources": _records(2)}
    monkeypatch.setattr(vault_sources, "may_delete",
                        lambda sid, *a, **k: (False, "refused for the test"))
    row = _plan(registry=reg)["corpora"][0]
    assert row["refusals"]
    assert "delete gate refused" in row["refusals"][0]
    assert len(row["guard_failures"]) == 2


def test_models_are_reported_and_never_removed():
    result = _plan(models=("Qwen/Qwen3.6-35B-A3B",))
    model = result["models"][0]
    assert model["removable"] is False
    assert "download | start | stop" in model["reason"]
    assert uninstall.MODEL_REMOVAL_SUPPORTED is False


def test_the_pick_list_invents_no_path_and_no_command():
    """Everything the pick list says has to be traceable.

    The mesh asks the appliance to download over its own HTTP API and
    never learns where the bytes landed, and no command in this
    codebase removes a model - so the pick list names neither. A path or
    a command printed here would be an instruction an operator cannot
    trust, and an instruction sheet that is wrong is worse than one
    that says it does not know.
    """
    model = _plan(models=("Qwen/Qwen3.6-35B-A3B",))["models"][0]
    assert model["command"] is None
    assert model["where"]["store_path"] is None
    assert model["where"]["path_recorded"] is False
    assert uninstall.MODEL_PATH_RECORDED is False
    assert uninstall.MODEL_REMOVE_COMMAND is None

    text = json.dumps(model)
    assert "/var/lib" not in text
    assert "tiinyctl" not in text

    # What it does say is the appliance's own surface, which the mesh
    # already calls: the download endpoint, and the catalogue that
    # reports whether the weights are still there.
    assert "/api/v1/models/Qwen/Qwen3.6-35B-A3B/download" in text
    assert "/api/v1/models/online_models" in text
    assert "not_downloaded" in text


def test_the_printed_pick_list_prints_no_command(capsys):
    """The dry run an operator reads must not hand them a command."""
    uninstall._print_plan(_plan(models=("Qwen/Qwen3.6-35B-A3B",)))
    out = capsys.readouterr().out
    assert "PICK LIST" in out
    assert "not recorded" in out
    assert "command : none" in out
    assert "tiinyctl" not in out


# ------------------------------------------------------ the CLI command


def _package_root() -> Path:
    """The directory that holds the uncommon_agency package.

    The two layouts nest it differently: in the source tree the package
    sits beside this file, and in the published tree it sits one level
    up. Rather than assume either, the directory that actually contains
    the package is the one the command is run from.
    """
    here = Path(__file__).resolve().parent
    for candidate in (here, *here.parents):
        if (candidate / "uncommon_agency" / "__init__.py").exists():
            return candidate
    return here


def _cli(*args):
    """Run the command the way an operator does: by name.

    PYTHONPATH is dropped for the child because this machine's shell
    sometimes carries one pointing at a Python 3.14 environment that
    3.9 cannot parse - an environment quirk, not the code's business.
    """
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    return subprocess.run(
        [sys.executable, "-m", "uncommon_agency.cli", *args],
        text=True, capture_output=True, cwd=str(_package_root()),
        env=env, timeout=120)


def test_the_cli_has_an_uninstall_command():
    """The module runs as a script; the command has to answer by name.

    An operator who installed the wheel does not know where the script
    is, and the product's premise is that the thing is reachable by
    name.
    """
    proc = _cli("uninstall", "--help")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "--box" in proc.stdout
    assert "--corpus" in proc.stdout


def test_the_cli_uninstall_refuses_an_unscoped_request():
    """The refusal is the safety property, and it has to be reachable
    through the command - not only through plan()."""
    proc = _cli("uninstall")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "REFUSED" in proc.stdout
    assert "explicit scope" in proc.stdout


def test_the_cli_flags_are_untouched_by_the_subcommand():
    """Adding subcommands must not change what an existing flag does.

    A reader's script that passes --check has to keep working, so this
    pins the behaviour rather than the parser's shape.
    """
    proc = _cli("--check", "--config", "/nonexistent/uncommon-agency.json")
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert "no config at" in proc.stdout


def test_space_is_measured_and_reclaim_is_not_promised():
    reg = {"sources": _records(3)}
    space = _plan(registry=reg)["space"]
    assert space["sources"] == 3
    assert space["chunks"] == 6
    assert space["document_bytes"] == 300
    assert space["reclaimed_bytes"] is None
    assert "compaction" in space["reclaim_note"]


def test_token_tracks_the_scope():
    reg = {"sources": _records(2)}
    assert _plan(registry=reg)["token"] == _plan(registry=reg)["token"]
    assert _plan(registry=reg)["token"] != \
        _plan(registry=reg, corpora=("other",))["token"]


# ------------------------------------------------------------- the apply


def _apply_ready(tmp_path, records):
    path = _write_registry(tmp_path, records)
    reg = vault_sources.read_registry(path)
    result = uninstall.plan(["box-a"], ["scratch"], registry=reg,
                            reservations_fn=lambda: [])
    return path, reg, result


def test_apply_removes_only_owned_sources(tmp_path):
    path, reg, result = _apply_ready(
        tmp_path, _records(2) + _records(1, by="observed", managed="",
                                         prefix="obs"))
    calls = []
    uninstall.apply(result, registry_path=path, deleter=calls.append,
                    reservations_fn=lambda: [], ledger_fn=lambda e: True)
    assert sorted(calls) == ["file-000", "file-001"]


def test_apply_marks_records_and_never_erases_them(tmp_path):
    path, reg, result = _apply_ready(tmp_path, _records(3))
    uninstall.apply(result, registry_path=path, deleter=lambda sid: None,
                    reservations_fn=lambda: [], ledger_fn=lambda e: True)
    after = vault_sources.read_registry(path)
    assert vault_sources.source_count(after) == 3
    assert all(r["state"] == "removed" for r in after["sources"])


def test_apply_never_calls_forget_source(tmp_path, monkeypatch):
    def _boom(*a, **k):
        raise AssertionError("forget_source erases the audit trail")

    monkeypatch.setattr(vault_sources, "forget_source", _boom)
    path, reg, result = _apply_ready(tmp_path, _records(2))
    uninstall.apply(result, registry_path=path, deleter=lambda sid: None,
                    reservations_fn=lambda: [], ledger_fn=lambda e: True)


def test_apply_backs_up_before_the_first_write(tmp_path):
    path, reg, result = _apply_ready(tmp_path, _records(2))
    before = path.read_bytes()
    report = uninstall.apply(result, registry_path=path,
                             deleter=lambda sid: None,
                             reservations_fn=lambda: [],
                             ledger_fn=lambda e: True)
    backup = Path(report["backup"])
    assert backup.exists()
    assert backup.read_bytes() == before
    assert path.read_bytes() != before


def test_apply_refuses_a_plan_that_drifted(tmp_path):
    path, reg, result = _apply_ready(tmp_path, _records(2))
    grown = json.loads(path.read_text())
    grown["sources"].extend(_records(1, prefix="new"))
    path.write_text(json.dumps(grown), encoding="utf-8")
    calls = []
    with pytest.raises(uninstall.UninstallRefused, match="changed since"):
        uninstall.apply(result, registry_path=path, deleter=calls.append,
                        reservations_fn=lambda: [], ledger_fn=lambda e: True)
    assert calls == []


def test_apply_refuses_a_box_somebody_holds(tmp_path):
    path, reg, result = _apply_ready(tmp_path, _records(2))
    calls = []
    with pytest.raises(uninstall.UninstallRefused, match="reserved by"):
        uninstall.apply(result, registry_path=path, deleter=calls.append,
                        reservations_fn=lambda: [{
                            "devices": ["box-a"], "owner": "friendly",
                            "state": "active"}],
                        ledger_fn=lambda e: True)
    assert calls == []


def test_apply_is_all_or_nothing_across_corpora(tmp_path):
    """One refused corpus stops the run before the first write."""
    path = _write_registry(tmp_path, _records(2) + _records(
        2, corpus="held", prefix="held"))
    reg = vault_sources.read_registry(path)
    result = uninstall.plan(["box-a"], ["scratch", "held"], registry=reg,
                            reservations_fn=lambda: [])
    calls = []
    with pytest.raises(uninstall.UninstallRefused):
        uninstall.apply(result, registry_path=path, deleter=calls.append,
                        reservations_fn=lambda: [{
                            "devices": ["box-a"], "owner": "friendly",
                            "state": "active"}],
                        ledger_fn=lambda e: True)
    assert calls == []
    assert sorted(p.name for p in tmp_path.glob("*.bak-*")) == []


def test_apply_counts_only_what_was_actually_deleted(tmp_path):
    path, reg, result = _apply_ready(tmp_path, _records(3))
    deleted = []

    def _deleter(sid):
        if sid == "file-001":
            raise RuntimeError("the appliance refused this one")
        deleted.append(sid)

    report = uninstall.apply(result, registry_path=path, deleter=_deleter,
                             reservations_fn=lambda: [],
                             ledger_fn=lambda e: True)
    assert report["removed_sources"] == 2
    # 2 deleted sources x 2 chunks each - the failed one is not counted.
    assert report["removed_chunks"] == 4
    assert report["removed_document_bytes"] == 200
    assert report["reclaimed_bytes"] is None


def test_apply_refuses_the_live_registry_without_allow_live(tmp_path,
                                                            monkeypatch):
    path = _write_registry(tmp_path, _records(1))
    monkeypatch.setattr(vault_sources, "registry_path", lambda: path)
    monkeypatch.setattr(vault_sources, "is_live_registry", lambda p=None: True)
    result = _plan(registry=vault_sources.read_registry(path))
    with pytest.raises(uninstall.UninstallRefused, match="live vault registry"):
        uninstall.apply(result, deleter=lambda sid: None,
                        reservations_fn=lambda: [], ledger_fn=lambda e: True)


def test_apply_appends_to_the_ledger(tmp_path):
    path, reg, result = _apply_ready(tmp_path, _records(2))
    rows = []
    uninstall.apply(result, registry_path=path, deleter=lambda sid: None,
                    reservations_fn=lambda: [], ledger_fn=rows.append)
    assert len(rows) == 1
    assert rows[0]["kind"] == "uninstall"
    assert rows[0]["deleted"] == 2
    assert rows[0]["metadata_policy"] == "keep"
    assert rows[0]["backup"]


def test_report_never_promises_reclaimed_disk(tmp_path):
    path, reg, result = _apply_ready(tmp_path, _records(2))
    report = uninstall.apply(result, registry_path=path,
                             deleter=lambda sid: None,
                             reservations_fn=lambda: [],
                             ledger_fn=lambda e: True)
    assert report["reclaimed_bytes"] is None
    assert "compaction" in report["reclaim_note"]
