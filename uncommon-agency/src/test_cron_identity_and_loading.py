#!/usr/bin/env python3
"""A cron job is an AGENT with a name, and a loading model is not a failure.

Two debts, both mine, both paid here.

**The cron identity.** Every scheduled job in Hermes pointed at the mesh
with the same key, so the gateway could not tell the author's cron from a
script, and the ledger had nothing to name. Pax's design: the agent id is
``cron:<job-id>`` and the registry entry carries ``{kind: "cron", job_id,
job_name}``. The ledger lifts the job id and name from that metadata, and
falls back to parsing the agent id when the metadata is absent - so a row
that predates it still names its job.

**The loading response.** A Tiiny that has accepted a start and has not
become resident yet is not a failure and not a refusal. It is a model that
is loading. Answering 502 makes a two-minute wait look like a broken
gateway, and the caller gives up on a job that was about to succeed.

    A refusal means "this will never work here".
    A load in progress means "ask again in a minute".

Collapsing the two is what turns a wait into a lost job.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mesh as M  # noqa: E402
import agent_registry as R  # noqa: E402


def _mesh(tmp_path, targets=None):
    doc = {"targets": targets or {}}
    p = tmp_path / "config.json"
    p.write_text(json.dumps(doc, indent=2))
    m = M.Mesh.__new__(M.Mesh)
    m.config_path = str(p)
    m.raw = json.loads(p.read_text())
    m.targets = []
    m.by_id = {}
    m.policy = {}
    m.defaults = {}
    m.disabled_targets = set()
    m.agent = ""
    m.failed_starts = {}
    m._leases = {}
    m._default_lease = 300
    m._catalogue_cache = None
    m._find_cache = None
    return m, p


def _target(tid="tiiny-a", keep=None):
    return M.Target(id=tid, kind="tiiny", base_url="http://198.51.100.198",
                    keep_resident=list(keep or []))


# --- the loading response --------------------------------------------------

def _borrowing_mesh(tmp_path, resident_after_wait):
    """A mesh whose model never becomes resident within the wait."""
    m, p = _mesh(tmp_path)
    t = _target()
    m.targets = [t]
    m.by_id = {t.id: t}
    m.lifecycle = lambda target_id, model, action: {"ok": True, "status": "started"}
    m.wait_resident = lambda target_id, model, wait_s=90: resident_after_wait
    m.unborrow = lambda target, model, was: []
    # borrow() calls the MODULE-level catalogue(), so that is the one to
    # stand in - patching the instance would leave the real one running
    # and the test would talk to the network.
    m._catalogue_stub = lambda target: {"models": [
        {"model_id": "Qwen/Qwen4-35B-A3B", "status": "downloaded", "npu_usage": 47}]}
    return m, t


def test_a_model_that_is_still_loading_is_not_a_failure(tmp_path, monkeypatch):
    m, t = _borrowing_mesh(tmp_path, "loading")
    monkeypatch.setattr(M, "catalogue", m._catalogue_stub)
    b = m.borrow(t, "Qwen/Qwen4-35B-A3B")
    assert b["loading"] is True
    assert b["ok"] is False
    assert b["model"] == "Qwen/Qwen4-35B-A3B"
    assert b["target"] == "tiiny-a"
    assert b["retry_after_s"] > 0
    assert "loading" in b["error"].lower()
    assert "tiiny-a" in b["error"]


def test_a_refusal_is_not_loading(tmp_path, monkeypatch):
    """The refusal case must not borrow the loading answer - a model the
    appliance will never run is a different thing entirely."""
    m, t = _borrowing_mesh(tmp_path, "loading")
    monkeypatch.setattr(M, "catalogue", m._catalogue_stub)
    t.unsupported_models = ["Qwen/Qwen4-35B-A3B"]
    b = m.borrow(t, "Qwen/Qwen4-35B-A3B")
    assert not b.get("loading")
    assert b["ok"] is False
    assert "does not support" in b["error"]


def test_a_model_that_becomes_resident_is_fine(tmp_path, monkeypatch):
    m, t = _borrowing_mesh(tmp_path, "running")
    monkeypatch.setattr(M, "catalogue", m._catalogue_stub)
    b = m.borrow(t, "Qwen/Qwen4-35B-A3B")
    assert b["ok"] is True
    assert not b.get("loading")


def test_the_gateway_answers_a_loading_model_with_503_and_retry_after():
    """Not a bare 502. A 502 says the gateway is broken; this says the
    model is coming."""
    src = (Path(__file__).resolve().parent / "gateway.py").read_text()
    assert 'if result.get("loading"):' in src
    assert '"Retry-After"' in src
    assert '"loading": True' in src
    # and it must come BEFORE the generic 502 path
    assert src.index('if result.get("loading"):') < src.index(
        'status = result.get("status") or 502')


def test_the_mesh_carries_the_loading_marker_to_the_caller(tmp_path):
    src = (Path(__file__).resolve().parent / "mesh.py").read_text()
    assert '"loading": True' in src
    assert "LOADING_RETRY_S" in src


# --- the cron identity -----------------------------------------------------

def test_the_registry_stores_metadata(tmp_path, monkeypatch):
    store = tmp_path / "agent_keys.json"
    monkeypatch.setattr(R, "agent_keys_path", lambda: store)
    out = R.issue("cron:abc123", owner="the author",
                  scopes=("route", "read"),
                  metadata={"kind": "cron", "job_id": "abc123",
                            "job_name": "Daily job digest"})
    assert out["id"] == "cron:abc123"
    assert out["metadata"]["job_name"] == "Daily job digest"
    data = json.loads(store.read_text())
    row = next(r for r in data["agents"] if r["id"] == "cron:abc123")
    assert row["metadata"]["kind"] == "cron"
    # the key itself is never stored in the clear
    assert out["key"] not in store.read_text()


def test_the_metadata_reaches_the_caller_through_verification(tmp_path, monkeypatch):
    store = tmp_path / "agent_keys.json"
    monkeypatch.setattr(R, "agent_keys_path", lambda: store)
    out = R.issue("cron:abc123", scopes=("route",),
                  metadata={"kind": "cron", "job_id": "abc123",
                            "job_name": "Daily job digest"})
    who = R.resolve_agent(presented_key=out["key"])
    assert who["agent"] == "cron:abc123"
    assert who["metadata"]["job_id"] == "abc123"
    assert who["metadata"]["job_name"] == "Daily job digest"


def test_the_ledger_lookup_lifts_the_job_id_and_name(tmp_path, monkeypatch):
    store = tmp_path / "agent_keys.json"
    monkeypatch.setattr(R, "agent_keys_path", lambda: store)
    R.issue("cron:abc123", scopes=("route",),
            metadata={"kind": "cron", "job_id": "abc123",
                      "job_name": "Daily job digest"})
    meta = R.metadata_for("cron:abc123")
    assert meta["kind"] == "cron"
    assert meta["job_id"] == "abc123"
    assert meta["job_name"] == "Daily job digest"


def test_the_lookup_falls_back_to_the_agent_id(tmp_path, monkeypatch):
    """A row that predates the metadata still names its job, rather than
    coming out as 'unattributed'."""
    store = tmp_path / "agent_keys.json"
    monkeypatch.setattr(R, "agent_keys_path", lambda: store)
    R.issue("cron:legacy01", scopes=("route",))
    meta = R.metadata_for("cron:legacy01")
    assert meta["kind"] == "cron"
    assert meta["job_id"] == "legacy01"


def test_an_unknown_cron_still_names_its_job(tmp_path, monkeypatch):
    """`cron:<job-id>` is the contract, so the id alone names the job -
    even for a row that is not in the store. An empty answer would lose
    the only thing the ledger had."""
    store = tmp_path / "agent_keys.json"
    monkeypatch.setattr(R, "agent_keys_path", lambda: store)
    meta = R.metadata_for("cron:nobody")
    assert meta["job_id"] == "nobody"
    assert meta["kind"] == "cron"


def test_an_agent_that_is_not_a_cron_has_no_job(tmp_path, monkeypatch):
    store = tmp_path / "agent_keys.json"
    monkeypatch.setattr(R, "agent_keys_path", lambda: store)
    R.issue("hermes", scopes=("route", "read"))
    meta = R.metadata_for("hermes")
    assert meta["job_id"] == ""
    assert meta["kind"] == ""


# --- the ledger write: job_id and job_name land in the row ----------------

def _recorded_row(tmp_path, monkeypatch, agent):
    try:
        from . import gateway
    except ImportError:
        import gateway
    monkeypatch.setattr(R, "agent_keys_path", lambda: tmp_path / "agent_keys.json")
    rows = []
    monkeypatch.setattr(gateway.ledger, "record", lambda row: rows.append(row) or True)
    import types
    m = types.SimpleNamespace(by_id={})
    result = {"target": "tiiny-a", "status": 200,
              "payload": {"model": "Qwen/Qwen4-35B-A3B",
                          "usage": {"prompt_tokens": 1, "completion_tokens": 2,
                                    "total_tokens": 3}}}
    gateway._record_usage(m, agent, "Qwen/Qwen4-35B-A3B", result)
    assert len(rows) == 1
    return rows[0]


def test_the_ledger_row_carries_the_job_id_and_name(tmp_path, monkeypatch):
    monkeypatch.setattr(R, "agent_keys_path", lambda: tmp_path / "agent_keys.json")
    R.issue("cron:abc123", scopes=("route", "read"),
            metadata={"kind": "cron", "job_id": "abc123",
                      "job_name": "Daily job digest"})
    row = _recorded_row(tmp_path, monkeypatch, "cron:abc123")
    assert row["agent"] == "cron:abc123"
    assert row["job_id"] == "abc123"
    assert row["job_name"] == "Daily job digest"


def test_a_legacy_cron_row_names_the_job_without_inventing_a_name(tmp_path, monkeypatch):
    row = _recorded_row(tmp_path, monkeypatch, "cron:legacy01")
    assert row["job_id"] == "legacy01"
    assert "job_name" not in row


# --- the loading status is MAPPED, not cast -------------------------------

def test_a_loading_borrow_answers_503_and_not_a_value_error():
    """A borrow that is still loading carries the STRING status
    ``"loading"``. ``int("loading")`` raises ValueError, and a handler
    that raises while answering a refusal answers with a stack trace
    instead of the refusal. Pax found this in the uncommitted change,
    before it shipped; the TTS, ASR and image handlers all cast it.
    """
    try:
        from . import gateway
    except ImportError:
        import gateway
    assert gateway._borrow_status({"status": "loading", "loading": True}) == 503
    assert gateway._borrow_status({"status": 409}) == 409
    assert gateway._borrow_status({"status": 409, "loading": False}) == 409
    assert gateway._borrow_status({}) == 502
    assert gateway._borrow_status(None) == 502
    # and it never raises on anything a borrow can carry
    for status in ("loading", 409, 503, None, "refused"):
        assert isinstance(gateway._borrow_status({"status": status}), int)


def test_the_gateway_does_not_cast_the_borrow_status():
    """The cast is the bug. The helper is the fix."""
    src = (Path(__file__).resolve().parent / "gateway.py").read_text()
    assert "int((borrow or {}).get(\"status\")" not in src


# --- the error body is in the shape an OpenAI client reads ----------------

def test_an_error_body_is_an_object_not_a_string():
    """`{"error": "..."}` hides the reason from every OpenAI client.

    A client reads `error.message`. When "error" is a string, it finds
    nothing and concludes the response was malformed - which is exactly
    what a delegated agent was told when the mesh refused it because the
    appliance was busy. The information was there; the shape hid it.
    """
    try:
        from . import gateway
    except ImportError:
        import gateway
    body = gateway._openai_error("could not load Qwen on tiiny-oct",
                                 "the weights are 95% and the caches need 20%",
                                 409)
    assert isinstance(body["error"], dict)
    assert body["error"]["message"].startswith("could not load")
    assert body["error"]["detail"].startswith("the weights")
    assert body["error"]["type"] == "capacity_refusal"
    assert body["error"]["code"] == "409"
    # and the flat detail stays for the panel and the CLI
    assert body["detail"].startswith("the weights")


def test_the_chat_route_sends_the_openai_shape():
    src = (Path(__file__).resolve().parent / "gateway.py").read_text()
    assert "_openai_error(" in src
    assert '{"error": result.get("error", "request failed"),' not in src, \
        "the flat string shape is the bug"


def test_a_non_cron_row_gets_no_job_fields(tmp_path, monkeypatch):
    row = _recorded_row(tmp_path, monkeypatch, "friendly")
    assert "job_id" not in row
    assert "job_name" not in row
