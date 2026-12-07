#!/usr/bin/env python3
"""Tests for the Tiiny Vault client.

These run without a Tiiny box: the transport is injected, so the filtering
rules - the floor, the corpus filter, the two score scales - are exercised
against known answers. A rule that cannot be shown to fail against a wrong
answer is not a rule.

The suite owns every input it reads. It never touches the operator's real
CLI config, and it never reaches the network.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import vault  # noqa: E402


def _entry(text, semantic=None, keyword=None, source=None, entry_id="e1"):
    """One retrieval result, shaped like the service's own."""
    recalls = []
    if semantic is not None:
        recalls.append({"arm": "semantic", "rank": 1, "score": semantic})
    if keyword is not None:
        recalls.append({"arm": "keyword", "rank": 2, "score": keyword})
    body = text
    if source:
        body = f"Source file: {source}\nSource title: {source}\n\n{text}"
    return {
        "entry_id": entry_id,
        "lossless_restatement": body,
        "keywords": [],
        "entities": [source] if source else [],
        "topic": "document_chunk",
        "recalls": recalls,
    }


class FakeTransport:
    """A transport that answers with whatever the test put in it."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, box, method, path, body, key, timeout):
        self.calls.append({"box": box.id, "method": method, "path": path,
                           "body": body, "key": key, "timeout": timeout})
        for match, (status, payload) in self.responses.items():
            if match in path:
                return status, payload
        return 404, {"error": f"no fake for {path}"}


def _client_config(**extra):
    """The default test config, with the operator's declarations added.

    Corpus filename patterns live in the config because they are the
    operator's knowledge about their own files, not the mesh's
    knowledge about what a name means.
    """
    cfg = {
        "enabled": True,
        "default_box": "tiiny-a",
        "boxes": {
            "tiiny-a": {"host": "192.0.2.10", "corpora": ["owasp", "devdocs"]},
            "tiiny-b": {"host": "192.0.2.11", "corpora": ["osv"]},
        },
    }
    cfg.update(extra)
    return cfg


def _client(responses, config=None, key="test-key"):
    transport = FakeTransport(responses)
    cfg = config if config is not None else _client_config()
    handle = tempfile.NamedTemporaryFile("w", suffix=".json", delete=False)
    with handle as fh:
        json.dump({"account": {"authKey": key}}, fh)
    client = vault.VaultClient(config=cfg, transport=transport,
                               cli_config=handle.name)
    # The on-box worker is faked as well as the transport: a test that
    # plans a refresh over SSH is a test that reaches the real box.
    client.worker = _no_worker
    return client, transport


def _no_worker(box, job, timeout=None):
    """A worker that reports an empty corpus and writes nothing."""
    if job.get("mode") == "plan":
        return {"mode": "plan", "files": [], "skip": [], "finalized": []}
    return {"mode": "ingest", "results": []}


# ------------------------------------------------------------------ scoring


def test_semantic_score_reads_the_semantic_arm_only():
    entry = _entry("x", semantic=0.71, keyword=65.78)
    assert vault.semantic_score(entry) == 0.71


def test_keyword_arm_is_not_a_semantic_score():
    entry = _entry("x", keyword=65.78)
    assert vault.semantic_score(entry) is None
    assert vault.has_keyword_arm(entry) is True


def test_source_name_comes_from_the_source_file_prefix():
    entry = _entry("body", source="SQL_Injection_Prevention_Cheat_Sheet.md")
    assert vault.source_name(entry) == "SQL_Injection_Prevention_Cheat_Sheet.md"


def test_source_name_falls_back_to_entities():
    entry = {"lossless_restatement": "no prefix here", "entities": ["osv-pypi-018.txt"]}
    assert vault.source_name(entry) == "osv-pypi-018.txt"


# ------------------------------------------------------------------- floor


def test_floor_drops_a_hit_below_it():
    client, _ = _client({"/kb/retrieve": (200, {"results": [
        _entry("good", semantic=0.73, source="owasp-x.md"),
        _entry("weak", semantic=0.39, source="owasp-y.md"),
    ]})})
    out = client.retrieve("sql injection")
    assert [r["source"] for r in out["results"]] == ["owasp-x.md"]
    assert out["dropped_below_floor"] == 1


def test_the_floor_is_the_calibrated_default():
    client, _ = _client({"/kb/retrieve": (200, {"results": []})})
    out = client.retrieve("q")
    assert out["score_floor"] == 0.50


def test_a_keyword_only_hit_is_dropped_not_survived():
    # The service always answers, and on an off-topic question its answer
    # is made of keyword matches with no semantic arm at all. Those are the
    # hits that put a Python reference in front of a cake recipe, so the
    # floor drops them: relevance has to be semantic, not lexical.
    client, _ = _client({"/kb/retrieve": (200, {"results": [
        _entry("keyword hit", keyword=61.4, source="devdocs-python.txt"),
    ]})})
    out = client.retrieve("asyncio")
    assert out["results"] == []
    assert out["count"] == 0
    assert out["dropped_below_floor"] == 1


def test_a_keyword_only_hit_is_never_counted_as_relevant():
    client, _ = _client({"/kb/retrieve": (200, {"results": [
        _entry("a", semantic=0.9, source="owasp-a.md", entry_id="a"),
        _entry("b", keyword=61.4, source="devdocs-python.txt", entry_id="b"),
        _entry("c", semantic=0.2, source="owasp-c.md", entry_id="c"),
    ]})})
    out = client.retrieve("q")
    assert [row["source"] for row in out["results"]] == ["owasp-a.md"]
    assert out["dropped_below_floor"] == 2


def test_top_k_is_applied_after_the_floor():
    client, _ = _client({"/kb/retrieve": (200, {"results": [
        _entry("a", semantic=0.9, source="a.md", entry_id="a"),
        _entry("b", semantic=0.8, source="b.md", entry_id="b"),
        _entry("c", semantic=0.7, source="c.md", entry_id="c"),
    ]})})
    out = client.retrieve("q", top_k=2)
    assert len(out["results"]) == 2
    assert out["count"] == 2


def test_results_are_ranked_by_semantic_score():
    client, _ = _client({"/kb/retrieve": (200, {"results": [
        _entry("low", semantic=0.50, source="low.md", entry_id="l"),
        _entry("high", semantic=0.90, source="high.md", entry_id="h"),
    ]})})
    out = client.retrieve("q")
    assert [r["source"] for r in out["results"]] == ["high.md", "low.md"]


# ------------------------------------------------------------------ corpus


def test_corpus_filter_keeps_only_that_corpus():
    client, _ = _client({"/kb/retrieve": (200, {"results": [
        _entry("owasp text", semantic=0.8, source="SQL_Injection_Prevention_Cheat_Sheet.md"),
        _entry("osv text", semantic=0.9, source="osv-pypi-018.txt"),
    ]})})
    out = client.retrieve("q", corpus="osv")
    assert [r["source"] for r in out["results"]] == ["osv-pypi-018.txt"]


def test_the_owasp_corpus_filter_finds_the_cheat_sheets():
    """The OWASP files are named after their topic, not after the corpus.

    Every OWASP source on the box is "Something_Cheat_Sheet.md" - none
    of them contain the word "owasp" - so a filter that looks for the
    corpus name in the filename drops every OWASP passage. The agent
    asks for "owasp", the box holds 143 sheets, and the filter returns
    nothing: that reads as "the vault has no OWASP material" and it
    costs the agent the security guidance it asked for.

    The mesh does not ship a table saying what a corpus called "owasp"
    contains - that would be the system deciding what a name means,
    which is exactly what a free-form name forbids. The operator
    declares it, and the declaration is honoured.
    """
    client, _ = _client({"/kb/retrieve": (200, {"results": [
        _entry("sqli text", semantic=0.8,
               source="SQL_Injection_Prevention_Cheat_Sheet.md"),
        _entry("xss text", semantic=0.7,
               source="Cross_Site_Scripting_Prevention_Cheat_Sheet.md"),
        _entry("osv text", semantic=0.9, source="osv-pypi-018.txt"),
    ]})}, config=_client_config(corpus_patterns={
        "owasp": ["_cheat_sheet.md"],
    }))
    out = client.retrieve("q", corpus="owasp")
    assert [r["source"] for r in out["results"]] == [
        "SQL_Injection_Prevention_Cheat_Sheet.md",
        "Cross_Site_Scripting_Prevention_Cheat_Sheet.md",
    ], "the owasp filter kept nothing"


def test_a_corpus_filter_still_drops_the_other_corpora():
    """Widening the match must not widen it past the corpus."""
    client, _ = _client({"/kb/retrieve": (200, {"results": [
        _entry("owasp text", semantic=0.8,
               source="SQL_Injection_Prevention_Cheat_Sheet.md"),
        _entry("devdocs text", semantic=0.9,
               source="devdocs-python~3.13-002.txt"),
        _entry("osv text", semantic=0.7, source="osv-pypi-018.txt"),
    ]})}, config=_client_config(corpus_patterns={
        "owasp": ["_cheat_sheet.md"],
    }))
    out = client.retrieve("q", corpus="owasp")
    sources = [r["source"] for r in out["results"]]
    assert sources == ["SQL_Injection_Prevention_Cheat_Sheet.md"]
    assert not any(s.startswith("devdocs-") or s.startswith("osv-")
                   for s in sources)


def test_every_corpus_filter_finds_its_own_files():
    """Each corpus is reachable by name."""
    cases = {
        "owasp": "SQL_Injection_Prevention_Cheat_Sheet.md",
        "devdocs": "devdocs-python~3.13-002.txt",
        "osv": "osv-pypi-018.txt",
    }
    for corpus, source in cases.items():
        client, _ = _client({"/kb/retrieve": (200, {"results": [
            _entry("text", semantic=0.8, source=source),
        ]})}, config=_client_config(corpus_patterns={
            "owasp": ["_cheat_sheet.md"],
        }))
        out = client.retrieve("q", corpus=corpus)
        assert [r["source"] for r in out["results"]] == [source], (
            f"the {corpus} filter found nothing for {source}"
        )


def test_a_corpus_filter_knows_nothing_about_a_corpus_it_was_not_told():
    """The mesh holds no opinion about what a name contains.

    A corpus named "owasp" that the operator said nothing about is not
    allowed to borrow the shape of a corpus named "owasp" somewhere
    else. Two corpora can share a name in two installs and mean
    different things; the mesh has to serve what the local operator
    declared.
    """
    client, _ = _client({"/kb/retrieve": (200, {"results": [
        _entry("text", semantic=0.8,
               source="SQL_Injection_Prevention_Cheat_Sheet.md"),
    ]})})
    out = client.retrieve("q", corpus="owasp")
    assert out["results"] == [], (
        "the mesh matched a corpus it was never told about"
    )


def test_a_corpus_request_goes_to_the_box_that_holds_it():
    client, transport = _client({"/kb/retrieve": (200, {"results": []})})
    client.retrieve("q", corpus="osv")
    assert transport.calls[0]["box"] == "tiiny-b"


def test_a_corpusless_request_goes_to_the_default_box():
    client, transport = _client({"/kb/retrieve": (200, {"results": []})})
    client.retrieve("q")
    assert transport.calls[0]["box"] == "tiiny-a"


def test_a_box_with_no_corpus_list_holds_everything():
    box = vault.BoxSpec.from_dict("b", {"host": "192.0.2.12"})
    assert box.holds("osv") is True


# ------------------------------------------------------------------ errors


def test_retrieve_without_a_question_raises():
    client, _ = _client({"/kb/retrieve": (200, {"results": []})})
    try:
        client.retrieve("   ")
    except vault.VaultError as exc:
        assert "question" in str(exc)
    else:
        raise AssertionError("an empty question must be refused")


# ------------------------------------------------------------ the fast path


def test_retrieve_asks_the_box_for_the_fast_path():
    # The fast path skips the box's chat model and answers from the
    # vector store alone. That is what lets a retrieval run while the
    # appliance is busy generating, so it is on unless an operator
    # turns it off.
    client, transport = _client({"/kb/retrieve": (200, {"results": []})})
    client.retrieve("q")
    body = transport.calls[0]["body"]
    assert body["fast_mode"] is True
    assert body["question"] == "q"


def test_a_caller_can_ask_for_the_slow_path_for_one_call():
    # The config decides the default. A caller that asks for the slow
    # path gets the slow path - a flag that is silently ignored leaves
    # the operator unable to tell which behaviour they got.
    client, transport = _client({"/kb/retrieve": (200, {"results": []})})
    client.retrieve("q", fast_mode=False)
    body = transport.calls[0]["body"]
    assert "fast_mode" not in body
    assert body["question"] == "q"


def test_a_caller_can_ask_for_the_fast_path_when_the_config_says_no():
    # The override runs both ways: the config's default does not get
    # in the way of a call that asks for the fast path explicitly.
    client, transport = _client(
        {"/kb/retrieve": (200, {"results": []})},
        config={"enabled": True, "default_box": "tiiny-a",
                "fast_mode": False,
                "boxes": {"tiiny-a": {"host": "192.0.2.10"}}})
    client.retrieve("q", fast_mode=True)
    body = transport.calls[0]["body"]
    assert body["fast_mode"] is True


def test_leaving_the_override_out_uses_the_configured_default():
    # None means "no opinion": the configured value decides.
    client, transport = _client(
        {"/kb/retrieve": (200, {"results": []})},
        config={"enabled": True, "default_box": "tiiny-a",
                "fast_mode": False,
                "boxes": {"tiiny-a": {"host": "192.0.2.10"}}})
    client.retrieve("q")
    assert "fast_mode" not in transport.calls[0]["body"]


def test_the_fast_path_can_be_turned_off_in_the_config():
    # An operator whose box rewrites the question better than the
    # embedding does can ask for the slow path.
    client, transport = _client(
        {"/kb/retrieve": (200, {"results": []})},
        config={"enabled": True, "default_box": "tiiny-a",
                "fast_mode": False,
                "boxes": {"tiiny-a": {"host": "192.0.2.10"}}})
    client.retrieve("q")
    assert "fast_mode" not in transport.calls[0]["body"]


def test_the_fast_path_is_the_default_when_the_config_says_nothing():
    # A config written before fast_mode existed still gets the fast
    # path. An old install must not fall back to the slow one.
    client, transport = _client({"/kb/retrieve": (200, {"results": []})})
    client.retrieve("q")
    assert transport.calls[0]["body"]["fast_mode"] is True


def test_the_fast_path_does_not_change_which_entries_are_kept():
    # The path is an implementation detail of the box. What the mesh
    # returns must not depend on it, so the same entries survive the
    # floor either way.
    entry = {"entry_id": "e1", "lossless_restatement": "text",
             "keywords": [], "entities": [], "topic": "document_chunk",
             "recalls": [{"arm": "semantic", "rank": 1, "score": 0.8}]}
    kept = []
    for fast in (True, False):
        client, _ = _client(
            {"/kb/retrieve": (200, {"results": [entry]})},
            config={"enabled": True, "default_box": "tiiny-a",
                    "fast_mode": fast,
                    "boxes": {"tiiny-a": {"host": "192.0.2.10"}}})
        out = client.retrieve("q")
        kept.append([(r["entry_id"], r["semantic_score"]) for r in out["results"]])
    assert kept[0] == kept[1] == [("e1", 0.8)]


def test_no_boxes_configured_raises():
    client, _ = _client({}, config={"enabled": True, "boxes": {}})
    try:
        client.retrieve("q")
    except vault.VaultError as exc:
        assert "no Tiiny box" in str(exc)
    else:
        raise AssertionError("a mesh with no vault must say so")


def test_a_refused_key_is_reported_as_a_refusal():
    client, _ = _client({"/kb/retrieve": (401, {"detail": "not authorized"})})
    try:
        client.retrieve("q")
    except vault.VaultError as exc:
        assert "refused the key" in str(exc)
    else:
        raise AssertionError("a 401 must be reported as a refused key")


# --------------------------------------------------------------- the key


def test_the_key_reaches_the_transport_and_is_not_stored_on_the_client():
    client, transport = _client({"/kb/retrieve": (200, {"results": []})},
                                key="secret-key-value")
    client.retrieve("q")
    assert transport.calls[0]["key"] == "secret-key-value"
    # the client must not have cached it anywhere an operator can read
    assert "secret-key-value" not in json.dumps(client.config, default=str)
    assert "secret-key-value" not in json.dumps(
        {k: v for k, v in vars(client).items() if k != "config"}, default=str)


def test_the_remote_command_never_contains_a_key():
    command = vault._remote_command("POST", "/kb/retrieve", True, 5003)
    assert "Bearer" in command          # the header name, not a value
    assert "$K" in command               # the value comes from stdin
    assert "http://127.0.0.1:5003/kb/retrieve" in command


def test_the_body_is_not_in_the_remote_command():
    command = vault._remote_command("POST", "/kb/retrieve", True, 5003)
    assert "--data-binary" in command
    assert "question" not in command


# -------------------------------------------------------------- manifest


def test_the_manifest_round_trips():
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "vault_manifest.json"
        os.environ["TIINY_VAULT_MANIFEST"] = str(target)
        try:
            vault.record_refresh("tiiny-a", "osv", version="2026-12-04")
            manifest = vault.read_manifest()
            entry = manifest["corpora"]["tiiny-a/osv"]
            assert entry["version"] == "2026-12-04"
            assert entry["last_refresh"]
            assert target.exists()
        finally:
            os.environ.pop("TIINY_VAULT_MANIFEST", None)


def test_a_missing_manifest_is_an_empty_manifest():
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["TIINY_VAULT_MANIFEST"] = str(Path(tmp) / "absent.json")
        try:
            assert vault.read_manifest() == {}
        finally:
            os.environ.pop("TIINY_VAULT_MANIFEST", None)


# ------------------------------------------------------------------ status


def test_status_reports_each_box_and_its_manifest():
    client, _ = _client({
        "/health": (200, {"status": "ok"}),
        "/kb/sources/files": (200, {"total": 31, "items": [
            {"source_id": "file-abc", "filename": "a.md", "chunk_count": 17}]}),
    })
    out = client.status(manifest={"corpora": {"tiiny-a/osv": {"version": "x"}}})
    rows = {row["box"]: row for row in out["boxes"]}
    assert rows["tiiny-a"]["reachable"] is True
    # The registry counts only UPLOADED files, so it is not the size of
    # the corpus and must not be reported as one.
    assert rows["tiiny-a"]["registered_file_sources"] == 31
    assert rows["tiiny-a"]["corpora"]
    assert out["manifest"]["corpora"]["tiiny-a/osv"]["version"] == "x"


def test_status_does_not_raise_when_a_box_is_unreachable():
    def boom(box, method, path, body, key, timeout):
        raise vault.VaultError("cannot reach the vault on tiiny-a")

    def unreachable_worker(box, job, timeout=None):
        raise vault.VaultError("cannot reach the vault on tiiny-a")

    client = vault.VaultClient(
        config={"enabled": True, "boxes": {"tiiny-a": {"host": "192.0.2.10"}}},
        transport=boom, cli_config=None, worker=unreachable_worker)
    out = client.status()
    assert out["boxes"][0]["reachable"] is False
    assert "cannot reach" in out["boxes"][0]["error"]


# ------------------------------------------------------------------ busy box
#
# A Tiiny that is busy with another job answers slowly. That is not the
# same as a Tiiny that is gone, and a caller that cannot tell them apart
# will report a working appliance as broken.


def test_the_timeout_comes_from_the_configuration():
    # The budget belongs in the configuration: a loaded box needs a
    # longer wait, and that must not need a code change.
    client, transport = _client(
        {"/kb/retrieve": (200, {"results": []})},
        config={"enabled": True, "timeout": 42, "default_box": "tiiny-a",
                "boxes": {"tiiny-a": {"host": "192.0.2.10"}}})
    client.retrieve("how do I prevent SQL injection")
    assert transport.calls[0]["timeout"] == 42


def test_the_default_timeout_is_used_when_the_configuration_is_silent():
    client, transport = _client({"/kb/retrieve": (200, {"results": []})})
    client.retrieve("how do I prevent SQL injection")
    assert transport.calls[0]["timeout"] == vault.DEFAULT_TIMEOUT


def test_a_busy_box_is_not_reported_as_unreachable():
    def slow(box, method, path, body, key, timeout):
        raise vault.VaultError(
            f"the vault on {box.id} did not answer within {timeout}s "
            f"(the box may be busy with another job)")

    client = vault.VaultClient(
        config={"enabled": True, "boxes": {"tiiny-a": {"host": "192.0.2.10"}}},
        transport=slow, cli_config=None, worker=_no_worker)
    row = client.status()["boxes"][0]
    assert row["busy"] is True
    assert row["reachable"] is False
    assert "busy" in row["error"]


def test_the_status_renderer_says_busy_when_the_box_is_working_hard():
    payload = _status_payload()
    payload["boxes"][0]["reachable"] = False
    payload["boxes"][0]["busy"] = True
    text = _status_text(payload)
    assert "BUSY" in text


# --------------------------------------------------------- the hash baseline
#
# A file the box already indexed, whose hash this bridge never recorded,
# is a file the bridge cannot tell from one that changed. Without a hash
# to compare, every later plan calls it unchanged and the corpus drifts
# with nothing to show for it.


def test_an_apply_records_the_hash_of_a_file_it_did_not_write():
    with tempfile.TemporaryDirectory() as tmp:
        manifest = str(Path(tmp) / "manifest.json")
        os.environ["TIINY_VAULT_MANIFEST"] = manifest
        try:
            client, _ = _refresh_client(_worker(
                [{"filename": "already.md", "sha256": "c" * 64, "size": 10}],
                skip=["already.md"]), manifest=manifest)
            out = client.refresh(client.default_box(), "owasp",
                                 "/tmp/vault-corpus/owasp", apply=True)
            # Nothing was ingested: the box had it already.
            assert out["files_added"] == 0
            assert out["files_replaced"] == 0
            # The hash is recorded anyway, so the next plan can compare.
            row = vault.read_manifest()["files"]["tiiny-a/owasp"]["already.md"]
            assert row["sha256"] == "c" * 64
            assert row["by"] == "observed"
        finally:
            os.environ.pop("TIINY_VAULT_MANIFEST", None)


def test_a_file_this_bridge_did_not_write_is_never_prunable():
    # Pruning deletes from the box. This bridge did not write that file,
    # so it must never be able to delete it.
    with tempfile.TemporaryDirectory() as tmp:
        manifest = str(Path(tmp) / "manifest.json")
        os.environ["TIINY_VAULT_MANIFEST"] = manifest
        try:
            client, _ = _refresh_client(_worker(
                [{"filename": "already.md", "sha256": "c" * 64, "size": 10}],
                skip=["already.md"]), manifest=manifest)
            client.refresh(client.default_box(), "owasp",
                           "/tmp/vault-corpus/owasp", apply=True)
            prunable = client._prunable(client.default_box(), "owasp")
            assert "already.md" not in prunable
        finally:
            os.environ.pop("TIINY_VAULT_MANIFEST", None)


def test_a_file_that_changed_is_caught_once_its_hash_was_recorded():
    # The payoff of the baseline: a cheat sheet that moved is now a
    # "replace", not a silent "unchanged".
    with tempfile.TemporaryDirectory() as tmp:
        manifest = str(Path(tmp) / "manifest.json")
        os.environ["TIINY_VAULT_MANIFEST"] = manifest
        try:
            client, _ = _refresh_client(_worker(
                [{"filename": "sheet.md", "sha256": "d" * 64, "size": 10}],
                skip=["sheet.md"]), manifest=manifest)
            client.refresh(client.default_box(), "owasp",
                           "/tmp/vault-corpus/owasp", apply=True)
            moved, _ = _refresh_client(_worker(
                [{"filename": "sheet.md", "sha256": "e" * 64, "size": 11}],
                skip=["sheet.md"]), manifest=manifest)
            plan = moved.plan_refresh(moved.default_box(), "owasp",
                                      "/tmp/vault-corpus/owasp")
            actions = {row["filename"]: row["action"] for row in plan["files"]}
            assert actions["sheet.md"] == "replace"
        finally:
            os.environ.pop("TIINY_VAULT_MANIFEST", None)


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"FAIL {name}: {exc}")
    print(f"\n{failures} failure(s)")
    raise SystemExit(1 if failures else 0)


# ------------------------------------------------------------- the refresh


def _worker(files, skip=(), finalized=()):
    """A stand-in for the on-box worker.

    It answers a plan job with the files it was given, and an ingest job
    with one finalized result per target.
    """
    def run(box, job, timeout=None):
        if job.get("mode") == "plan":
            return {"mode": "plan", "files": list(files),
                    "skip": list(skip), "finalized": list(finalized)}
        return {"mode": "ingest", "results": [
            {"filename": target["filename"], "source_id": target["source_id"],
             "chunks": 7, "entries": 7, "error": None}
            for target in job.get("targets") or []]}
    return run


def _refresh_client(worker, manifest=None):
    client, transport = _client({})
    client.worker = worker
    if manifest is not None:
        os.environ["TIINY_VAULT_MANIFEST"] = manifest
    return client, transport


def test_a_refresh_plans_before_it_writes():
    # Planning writes nothing. The route defaults to a plan because
    # applying embeds a corpus on somebody's box.
    client, transport = _refresh_client(_worker([
        {"filename": "new.md", "sha256": "a" * 64, "size": 10}]))
    out = client.refresh(client.default_box(), "owasp", "/tmp/vault-corpus/owasp")
    assert out["applied"] is False
    assert out["plan"]["counts"]["add"] == 1
    assert transport.calls == []


def test_a_file_the_box_already_indexed_is_not_added_again():
    # The box's skip list is the record of what an earlier ingest found
    # already indexed. Re-adding those files would double the corpus.
    client, _ = _refresh_client(_worker(
        [{"filename": "already.md", "sha256": "b" * 64, "size": 10}],
        skip=["already.md"]))
    plan = client.plan_refresh(client.default_box(), "owasp", "/tmp/vault-corpus/owasp")
    assert plan["counts"]["add"] == 0
    assert plan["counts"]["unchanged"] == 1


def test_a_file_finalized_by_an_earlier_ingest_is_not_added_again():
    client, _ = _refresh_client(_worker(
        [{"filename": "done.md", "sha256": "c" * 64, "size": 10}],
        finalized=["done.md"]))
    plan = client.plan_refresh(client.default_box(), "osv", "/tmp/vault-corpus/osv")
    assert plan["counts"]["add"] == 0


def test_a_new_file_is_added():
    client, _ = _refresh_client(_worker(
        [{"filename": "new.md", "sha256": "d" * 64, "size": 10}]))
    plan = client.plan_refresh(client.default_box(), "owasp", "/tmp/vault-corpus/owasp")
    assert plan["counts"]["add"] == 1
    assert plan["files"][0]["action"] == "add"


def test_a_file_whose_hash_moved_is_replaced():
    with tempfile.TemporaryDirectory() as tmp:
        manifest = str(Path(tmp) / "manifest.json")
        os.environ["TIINY_VAULT_MANIFEST"] = manifest
        try:
            vault.record_files("tiiny-a", "owasp", {
                "changed.md": {"sha256": "e" * 64, "source_id": "file-abc",
                               "by": "bridge"}})
            client, _ = _refresh_client(_worker(
                [{"filename": "changed.md", "sha256": "f" * 64, "size": 10}]),
                manifest=manifest)
            plan = client.plan_refresh(client.default_box(), "owasp",
                                       "/tmp/vault-corpus/owasp")
            assert plan["counts"]["replace"] == 1
            assert plan["files"][0]["action"] == "replace"
        finally:
            os.environ.pop("TIINY_VAULT_MANIFEST", None)


def test_a_file_the_bridge_never_wrote_is_never_pruned():
    # Pruning a file somebody else indexed would empty somebody's
    # knowledge base because of a mistyped directory.
    with tempfile.TemporaryDirectory() as tmp:
        manifest = str(Path(tmp) / "manifest.json")
        os.environ["TIINY_VAULT_MANIFEST"] = manifest
        try:
            vault.record_files("tiiny-a", "owasp", {
                "theirs.md": {"sha256": "1" * 64, "by": "someone-else"},
                "mine.md": {"sha256": "2" * 64, "by": "bridge"}})
            client, _ = _refresh_client(_worker([]), manifest=manifest)
            prunable = client._prunable(client.default_box(), "owasp")
            assert set(prunable) == {"mine.md"}
        finally:
            os.environ.pop("TIINY_VAULT_MANIFEST", None)


def test_applying_a_refresh_writes_the_hash_of_what_it_wrote():
    with tempfile.TemporaryDirectory() as tmp:
        manifest = str(Path(tmp) / "manifest.json")
        os.environ["TIINY_VAULT_MANIFEST"] = manifest
        try:
            client, _ = _refresh_client(_worker(
                [{"filename": "new.md", "sha256": "9" * 64, "size": 10}]),
                manifest=manifest)
            out = client.refresh(client.default_box(), "owasp",
                                 "/tmp/vault-corpus/owasp", apply=True)
            assert out["applied"] is True
            assert out["files_added"] == 1
            written = vault.read_manifest()["files"]["tiiny-a/owasp"]
            assert written["new.md"]["sha256"] == "9" * 64
            assert written["new.md"]["by"] == "bridge"
        finally:
            os.environ.pop("TIINY_VAULT_MANIFEST", None)


def test_the_chunker_follows_the_type_not_the_name():
    # Each corpus was built with its own chunking rule. Changing one
    # leaves the corpus answering the same question in two shapes.
    #
    # The rule follows the corpus's TYPE, which the operator chose, and
    # not its NAME. A corpus named "osv" that the operator declared as
    # general text is chunked as general text, because the system does
    # not get to decide what the name means.
    assert vault.chunker_for_type("general-text") == "markdown"
    assert vault.chunker_for_type("code") == "code-symbols"
    assert vault.chunker_for_type("reference-docs") == "reference"
    assert vault.chunker_for_type("records") == "records"
    assert vault.chunker_for_type("cited-documents") == "clause"
    assert vault.chunker_for_type("conversations") == "transcript"
    # "custom" is the operator's own rules: the mesh has no opinion, so
    # it falls back to the general rule and the operator overrides it.
    assert vault.chunker_for_type("custom") == "markdown"


def test_an_unknown_type_falls_back_to_the_general_rule():
    assert vault.chunker_for_type("") == "markdown"
    assert vault.chunker_for_type("not-a-type") == "markdown"


def test_a_corpus_name_never_decides_its_chunker():
    """No name is special. The type is what a chunk shape comes from."""
    for name in ("owasp", "devdocs", "osv", "field-notes", "Q3 Research Notes"):
        assert vault.chunker_for_type("general-text") == "markdown", name
    # And the old entry point, which inferred a chunker from a name, is
    # gone: a caller that wanted name-based chunking would be asking
    # the system to have opinions about its own labels.
    assert not hasattr(vault, "chunker_for"), (
        "chunker_for() infers a chunk shape from a corpus name"
    )


def test_the_worker_must_sit_beside_the_client():
    # The worker runs on the box, so it travels with the client, and it
    # takes the KB key on stdin and nowhere else.
    source = vault.worker_source()
    assert "def do_plan" in source
    assert "def do_ingest" in source
    assert "sys.stdin.readline()" in source


# ------------------------------------------------------------------ status
#
# The gateway reports each corpus as a RECORD - how many files sit on the
# box, how many are indexed, how many still want in - not as a name. A
# renderer that treats a record as a string raises, and then the status
# tool answers with a failure instead of the truth. These two tests hold
# that shape in place.


def _status_payload():
    return {
        "boxes": [{
            "box": "tiiny-a",
            "reachable": True,
            "corpora": [
                {"corpus": "owasp", "files_on_disk": 143,
                 "already_indexed": 143, "to_add": 0, "to_replace": 0},
                {"corpus": "devdocs", "files_on_disk": 5,
                 "already_indexed": 5, "to_add": 0, "to_replace": 0},
            ],
            "registered_file_sources": 31,
            "sources": [{"filename": "SQL_Injection_Prevention_Cheat_Sheet.md",
                         "chunks": 17}],
        }],
        "manifest": {},
    }


def _status_text(payload):
    """Ask the MCP server to render a status payload, without a mesh."""
    import mcp_server
    original = mcp_server._mesh_call

    def fake(method, path, body=None, timeout=240):
        return 200, payload

    mcp_server._mesh_call = fake
    try:
        return mcp_server.call_tool("vault_status", {})
    finally:
        mcp_server._mesh_call = original


def test_the_status_renderer_survives_a_corpus_that_is_a_record():
    text = _status_text(_status_payload())
    assert "tiiny-a: reachable" in text
    assert "corpus owasp" in text
    assert "143 file(s) on the box" in text
    assert "31 file source(s) registered" in text
    assert "No refresh recorded yet" in text


def test_the_status_renderer_says_so_when_no_box_has_a_vault():
    text = _status_text({"boxes": [], "manifest": {}})
    assert "No Tiiny box has a vault configured." in text


# ------------------------------------------------------- the ownership guard
#
# On 2026-12-04 a cleanup routine deleted three sources on a box the mesh
# had never written to, and they could not be restored. The guard below is
# the fix: a deletion may only remove a source the registry says the mesh
# owns. These tests are the proof that it is wired in, not just written.


def _guard_client(manifest):
    """A client whose registry holds exactly the manifest given."""
    import vault_sources
    os.environ["TIINY_VAULT_MANIFEST"] = manifest
    vault_sources.write_registry(
        {"sources": [
            vault_sources.source_record(**row)
            for row in vault_sources.read_registry(manifest).get("sources", [])
        ]},
        manifest)
    client, transport = _client({})
    return client, transport


# ------------------------------------------- per-box credentials and routing
#
# A mesh with two boxes has two bearers. Using one key for both boxes
# gets a 401 that reads like a broken vault rather than a wrong
# credential, so the box's own credential has to win.


def test_a_box_carries_its_own_cli_config():
    box = vault.BoxSpec.from_dict("tiiny-a", {
        "host": "192.0.2.11", "cli_config": "~/keys/octo.json"})
    assert box.cli_config == "~/keys/octo.json"
    # A box with no credential of its own inherits the client's.
    plain = vault.BoxSpec.from_dict("tiiny-a", {"host": "192.0.2.10"})
    assert plain.cli_config == ""


def test_the_call_uses_the_box_own_key_and_not_the_clients():
    # Two boxes, two keys. The transport records the key it was handed.
    seen = {}

    def transport(box, method, path, body, key, timeout):
        seen[box.id] = key
        return 200, {"ok": True}

    client = vault.VaultClient(
        config={"enabled": True, "default_box": "a", "boxes": {
            "a": {"host": "192.0.2.10", "cli_config": "/keys/a.json"},
            "b": {"host": "192.0.2.11", "cli_config": "/keys/b.json"},
        }},
        transport=transport, cli_config="/keys/client.json")
    # Point auth_key at files that hold known values.
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        for name, value in (("a", "KEY-A"), ("b", "KEY-B"),
                            ("client", "KEY-CLIENT")):
            Path(tmp, name + ".json").write_text(json.dumps(
                {"account": {"authKey": value}}))
        client.cli_config = str(Path(tmp, "client.json"))
        for box_id in ("a", "b"):
            box = next(b for b in client.boxes() if b.id == box_id)
            box.cli_config = str(Path(tmp, box_id + ".json"))
            client._call(box, "GET", "/kb/health")
    assert seen == {"a": "KEY-A", "b": "KEY-B"}


def test_the_source_listing_uses_the_box_own_key_and_not_the_clients():
    # sources_of() reads the box's file sources. It talked to the box
    # with the *client's* key, so on a two-box mesh it answered 401 from
    # every box but the one the local CLI was signed in to. A 401 reads
    # like a broken vault rather than a wrong credential, which is why
    # this is pinned rather than left to a manual check.
    seen = {}

    def transport(box, method, path, body, key, timeout):
        seen[box.id] = key
        return 200, {"items": [], "total": 0}

    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        for name, value in (("a", "KEY-A"), ("b", "KEY-B")):
            Path(tmp, name + ".json").write_text(json.dumps(
                {"account": {"authKey": value}}))
        client = vault.VaultClient(
            config={"enabled": True, "default_box": "a", "boxes": {
                "a": {"host": "192.0.2.10"},
                "b": {"host": "192.0.2.11"},
            }},
            transport=transport, cli_config=str(Path(tmp, "a.json")))
        for box_id in ("a", "b"):
            box = next(b for b in client.boxes() if b.id == box_id)
            box.cli_config = str(Path(tmp, box_id + ".json"))
            vault.sources_of(box, transport=transport)
    assert seen == {"a": "KEY-A", "b": "KEY-B"}


def test_the_on_box_worker_is_given_the_box_own_key():
    # The worker runs on the appliance and talks to the local KB
    # service, so it needs the bearer's box's key on stdin. Handing it
    # the client's key makes the worker fail on every box but one.
    import tempfile
    seen = {}

    def fake_exec(box, remote, stdin_text=None, timeout=None):
        seen[box.id] = stdin_text
        return '{"ok": true}', "", 0

    with tempfile.TemporaryDirectory() as tmp:
        for name, value in (("a", "KEY-A"), ("b", "KEY-B")):
            Path(tmp, name + ".json").write_text(json.dumps(
                {"account": {"authKey": value}}))
        client = vault.VaultClient(
            config={"enabled": True, "default_box": "a", "boxes": {
                "a": {"host": "192.0.2.10"},
                "b": {"host": "192.0.2.11"},
            }},
            cli_config=str(Path(tmp, "a.json")))
        original = vault.ssh_exec
        vault.ssh_exec = fake_exec
        try:
            for box_id in ("a", "b"):
                box = next(b for b in client.boxes() if b.id == box_id)
                box.cli_config = str(Path(tmp, box_id + ".json"))
                try:
                    client._run_worker(box, {"mode": "plan"})
                except Exception:
                    pass
        finally:
            vault.ssh_exec = original
    assert seen.get("a", "").strip() == "KEY-A"
    assert seen.get("b", "").strip() == "KEY-B"


def test_the_retrieval_corpus_filter_asks_the_registry():
    # A filename need not contain its corpus name. A dated corpus
    # files are named by publication date, so only the registry knows
    # they belong to the dated corpus.
    entry = {"lossless_restatement": "Source file: 2026-11-17-thing.md\nbody"}
    registry = {"sources": [vault.vault_sources.source_record(
        box_id="tiiny-b", corpus="corpus-x",
        source_id="file-abc123456789", filename="2026-11-17-thing.md",
        by="bridge", state="indexed")]}
    assert vault.matches_corpus(entry, "corpus-x", "tiiny-b", registry)
    # The same file is not in the other corpus.
    assert not vault.matches_corpus(entry, "owasp", "tiiny-b", registry)
    # And on another box the registry does not speak for it.
    assert not vault.matches_corpus(entry, "corpus-x", "tiiny-a", registry)


def test_the_retrieval_corpus_filter_still_falls_back_to_the_filename():
    # When the registry does not know the file, the old filename test
    # still decides, so a mesh with no registry keeps working.
    entry = {"lossless_restatement": "Source file: owasp_xss_cheat_sheet.md"}
    assert vault.matches_corpus(entry, "owasp")
    assert not vault.matches_corpus(entry, "devdocs")


def test_a_retrieval_keeps_a_registry_known_file_of_the_named_corpus():
    # The end-to-end shape: the service returns a file whose name does
    # not carry the corpus, and the result survives the filter.
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        manifest = str(Path(tmp) / "manifest.json")
        Path(manifest).write_text(json.dumps({"sources": [
            vault.vault_sources.source_record(
                box_id="tiiny-a", corpus="corpus-x",
                source_id="file-abc123456789", filename="2026-11-17-thing.md",
                by="bridge", state="indexed")]}))
        transport = FakeTransport({"/kb/retrieve": (200, {"results": [{
            "entry_id": "e1",
            "lossless_restatement": "Source file: 2026-11-17-thing.md\nbody",
            "recalls": [{"arm": "semantic", "score": 0.9},
                        {"arm": "keyword", "score": 5.0}],
        }]})})
        client = vault.VaultClient(
            config={"enabled": True, "default_box": "tiiny-a", "boxes": {
                "tiiny-a": {"host": "192.0.2.10", "corpora": ["corpus-x"]}}},
            transport=transport, registry_path=manifest)
        out = client.retrieve("what happened", top_k=5, corpus="corpus-x")
        assert out["count"] == 1
        assert out["results"][0]["source"] == "2026-11-17-thing.md"


def test_a_deletion_against_an_unknown_source_id_is_refused():
    # The registry has never heard of this id, so the mesh does not own
    # it, so the mesh does not delete it.
    with tempfile.TemporaryDirectory() as tmp:
        manifest = str(Path(tmp) / "manifest.json")
        try:
            client, transport = _guard_client(manifest)
            with open(manifest, "w") as fh:
                json.dump({"sources": []}, fh)
            box = client.default_box()
            try:
                client.delete_source(box, "file-neverseen")
            except vault.VaultError as exc:
                assert "file-neverseen" in str(exc)
            else:
                raise AssertionError("an unknown source id must not be deletable")
            # And nothing was sent to the box.
            assert transport.calls == []
        finally:
            os.environ.pop("TIINY_VAULT_MANIFEST", None)


def test_a_deletion_against_an_observed_source_is_refused():
    # The mesh found this file already indexed and recorded only its
    # hash. The mesh observes it; the mesh does not own it.
    with tempfile.TemporaryDirectory() as tmp:
        manifest = str(Path(tmp) / "manifest.json")
        try:
            client, transport = _guard_client(manifest)
            with open(manifest, "w") as fh:
                json.dump({"sources": [{
                    "box_id": "tiiny-a", "corpus": "owasp",
                    "source_id": "file-observed1", "filename": "sheet.md",
                    "by": "observed",
                }]}, fh)
            box = client.default_box()
            try:
                client.delete_source(box, "file-observed1")
            except vault.VaultError as exc:
                assert "file-observed1" in str(exc)
            else:
                raise AssertionError("an observed source must not be deletable")
            assert transport.calls == []
        finally:
            os.environ.pop("TIINY_VAULT_MANIFEST", None)


def test_a_deletion_against_a_bridge_source_is_allowed():
    # The mesh wrote this one, so the mesh may remove it.
    with tempfile.TemporaryDirectory() as tmp:
        manifest = str(Path(tmp) / "manifest.json")
        try:
            client, transport = _guard_client(manifest)
            with open(manifest, "w") as fh:
                json.dump({"sources": [{
                    "box_id": "tiiny-a", "corpus": "owasp",
                    "source_id": "file-bridge01", "filename": "sheet.md",
                    "by": "bridge",
                }]}, fh)
            transport.responses = {"/kb/delete-memory": (
                200, {"success": True, "deleted_source": True})}
            box = client.default_box()
            out = client.delete_source(box, "file-bridge01")
            assert out["success"] is True
            assert len(transport.calls) == 1
            assert transport.calls[0]["body"] == {"source_id": "file-bridge01"}
            assert transport.calls[0]["path"] == "/kb/delete-memory"
        finally:
            os.environ.pop("TIINY_VAULT_MANIFEST", None)


def test_a_source_the_bridge_never_wrote_is_never_prunable():
    # The prune path resolves through the registry, not through an id
    # prefix. A file the bridge only observed is not prunable.
    with tempfile.TemporaryDirectory() as tmp:
        manifest = str(Path(tmp) / "manifest.json")
        os.environ["TIINY_VAULT_MANIFEST"] = manifest
        try:
            client, _ = _refresh_client(_worker(
                [{"filename": "already.md", "sha256": "c" * 64, "size": 10}],
                skip=["already.md"]), manifest=manifest)
            client.refresh(client.default_box(), "owasp",
                           "/tmp/vault-corpus/owasp", apply=True)
            prunable = client._prunable(client.default_box(), "owasp")
            assert "already.md" not in prunable
        finally:
            os.environ.pop("TIINY_VAULT_MANIFEST", None)

# --------------------------- the subject model


def _subject_config(**extra):
    """A config with two subjects and two boxes."""
    cfg = {
        "enabled": True,
        "default_box": "tiiny-a",
        "score_floor": 0.5,
        "boxes": {
            "tiiny-a": {"host": "192.0.2.10", "corpora": ["owasp", "devdocs"]},
            "tiiny-b": {"host": "192.0.2.11", "corpora": ["corpus-b"]},
        },
        "timeout": 5,
    }
    cfg.update(extra)
    return cfg


def test_a_config_without_subjects_still_routes():
    """The old shape keeps working with no edit to the config.

    Each box's corpus list is read as one subject per corpus, named
    after the corpus, so an install that has never been touched routes
    exactly as it did before.
    """
    client = vault.VaultClient(config=_subject_config())
    names = [s.name for s in client.subjects()]
    assert sorted(names) == ["corpus-b", "devdocs", "owasp"]
    assert client.box_for_corpus("owasp").id == "tiiny-a"
    assert client.box_for_corpus("corpus-b").id == "tiiny-b"
    assert client.box_for_corpus("").id == "tiiny-a"


def test_a_subject_names_its_own_box():
    """The subject map is the authority on which box serves a corpus."""
    client = vault.VaultClient(config=_subject_config(subjects={
        "coding": {"box": "tiiny-a", "corpora": ["owasp", "devdocs"]},
        "subject-b": {"box": "tiiny-b", "corpora": ["corpus-b"]},
    }))
    assert client.box_for_subject("coding").id == "tiiny-a"
    assert client.box_for_subject("subject-b").id == "tiiny-b"
    assert client.box_for_corpus("owasp").id == "tiiny-a"
    assert client.box_for_corpus("corpus-b").id == "tiiny-b"


def test_any_subject_name_is_allowed():
    """There is no list of known subjects and no allow-list.

    The whole point of a subject-first vault is that the operator names
    it after whatever their work is about.
    """
    client = vault.VaultClient(config=_subject_config(subjects={
        "an obscure subject nobody has heard of": {"box": "tiiny-a"},
    }))
    spec = client.subject("an obscure subject nobody has heard of")
    assert spec is not None
    assert spec.box == "tiiny-a"


def test_an_unknown_subject_falls_back_to_the_default_box():
    """Asking for a subject that is not there is not an error.

    It routes to the default box, because a request with no better
    answer is still a request somebody made.
    """
    client = vault.VaultClient(config=_subject_config())
    assert client.box_for_subject("never heard of it").id == "tiiny-a"


def test_a_subject_without_a_box_takes_the_box_holding_its_corpus():
    """A subject added without a box still routes."""
    client = vault.VaultClient(config=_subject_config(subjects={
        "security": {"corpora": ["owasp"]},
    }))
    assert client.box_for_subject("security").id == "tiiny-a"


def test_creating_a_subject_writes_only_the_vault_section(tmp_path):
    """A writer that replaced the whole config would take the targets with it."""
    config = tmp_path / "config.json"
    config.write_text(json.dumps({
        "targets": {"a": {"kind": "tiiny", "host": "192.0.2.1"}},
        "policy": {"fallback": "off"},
        "vault": {"enabled": True, "default_box": "tiiny-a"},
    }, indent=2))

    client = vault.VaultClient(config=vault.load_vault_config(config))
    spec = client.create_subject("a new subject", box="tiiny-a",
                                  corpora=["corpus-a"], config_path=config)

    assert spec.name == "a new subject"
    # The corpus is a declaration: the label the operator chose, the
    # type they picked, and the key the mesh files it under.
    assert [c["name"] for c in spec.corpora] == ["corpus-a"]
    assert spec.corpora[0]["type"] == "general-text"
    assert spec.corpora[0]["key"] == "corpus-a"
    doc = json.loads(config.read_text())
    assert doc["targets"] == {"a": {"kind": "tiiny", "host": "192.0.2.1"}}
    assert doc["policy"] == {"fallback": "off"}
    assert "a new subject" in doc["vault"]["subjects"]


def test_a_subject_needs_a_name():
    """An empty name is refused, and said so."""
    client = vault.VaultClient(config=_subject_config())
    try:
        client.create_subject("   ")
    except vault.VaultError as exc:
        assert "name" in str(exc)
    else:
        raise AssertionError("an empty subject name was accepted")


def test_a_subject_may_be_created_before_it_has_a_corpus():
    """An operator loads the corpus next, so the subject exists first."""
    config = Path(tempfile.mkdtemp()) / "config.json"
    client = vault.VaultClient(config=vault.load_vault_config(config))
    spec = client.create_subject("not loaded yet", config_path=config)
    assert spec.corpora == ()
    assert spec.box == ""
    doc = json.loads(config.read_text())
    assert "not loaded yet" in doc["vault"]["subjects"]


def test_creating_a_subject_twice_updates_it():
    """Re-creating a subject is how a subject is re-pointed."""
    config = Path(tempfile.mkdtemp()) / "config.json"
    client = vault.VaultClient(config=vault.load_vault_config(config))
    client.create_subject("s", box="tiiny-a", config_path=config)
    client.create_subject("s", box="tiiny-b", config_path=config)
    doc = json.loads(config.read_text())
    assert doc["vault"]["subjects"]["s"]["box"] == "tiiny-b"
    assert len(doc["vault"]["subjects"]) == 1


def test_a_corpus_keeps_working_as_an_alias():
    """``corpus`` still names what it always named.

    A subject whose name equals one of its corpora resolves either way,
    so an existing caller that passes a corpus name is unaffected by the
    subject model.
    """
    client = vault.VaultClient(config=_subject_config(subjects={
        "owasp": {"box": "tiiny-a", "corpora": ["owasp"]},
    }))
    assert client.box_for_corpus("owasp").id == "tiiny-a"
    assert client.box_for_subject("owasp").id == "tiiny-a"

# --------------------------- the status report


def _stub_worker(box, job, timeout=None):
    """A worker that reports a staging directory with three files."""
    return {"mode": job.get("mode"), "corpus_dir": job.get("corpus_dir"),
            "files": [{"filename": f"f{i}.md", "size": 10, "sha256": "x" * 64}
                      for i in range(3)],
            "staged_dir": True, "skip": [], "finalized": [], "results": []}


class _StubTransport:
    """Answers the KB routes with fixed counts."""

    def __init__(self, total=600, page=200):
        self.total = total
        self.page = page

    def __call__(self, box, method, path, body, key, timeout):
        if path.startswith("/health"):
            return 200, {"status": "ok"}
        if path.startswith("/kb/sources/files"):
            query = path.split("?", 1)[1] if "?" in path else ""
            params = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
            limit = int(params.get("limit") or 200)
            offset = int(params.get("offset") or 0)
            items = [{"source_id": f"file-{i:012d}", "filename": f"f{i}.md",
                      "chunk_count": 3} for i in range(offset, min(offset + limit, self.total))]
            return 200, {"items": items, "total": self.total}
        return 200, {}


def test_the_source_listing_is_paged_and_not_capped():
    """A 600-file corpus read as one page is 200 files.

    The limit is a page size, not a ceiling on what the box holds.
    """
    client = vault.VaultClient(config=_subject_config(),
                                transport=_StubTransport(), worker=_stub_worker)
    box = client.boxes()[0]
    payload = client.all_sources(box)
    assert len(payload["items"]) == 600
    assert payload["total"] == 600


def test_the_status_report_keeps_the_declared_corpus_names():
    """The declared names and the refresh plan are different things.

    Writing both into one key meant the declared names were lost the
    moment the plan was computed.
    """
    client = vault.VaultClient(config=_subject_config(),
                                transport=_StubTransport(), worker=_stub_worker)
    row = client.status()["boxes"][0]
    assert row["corpora"] == ["owasp", "devdocs"]
    assert "corpus_plans" in row
    assert [p["corpus"] for p in row["corpus_plans"]] == ["owasp", "devdocs"]


def test_the_status_report_says_when_a_listing_is_truncated():
    """A preview that under-reports must say it is a preview."""
    client = vault.VaultClient(config=_subject_config(),
                                transport=_StubTransport(total=600, page=200),
                                worker=_stub_worker)
    # all_sources pages, so nothing is truncated.
    row = client.status()["boxes"][0]
    assert row["sources_total"] == 600
    assert row["sources_shown"] == 600
    assert row["sources_truncated"] is False
