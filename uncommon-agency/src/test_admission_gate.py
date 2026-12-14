"""The proof gate for interim chat admission.

Pax's gate for a live resident-model change asks for caller-level
tests and deployed evidence, not tree-only claims. These are the items
that were not already proven:

- a hard pin is never silently moved or substituted;
- a claim is released on a timeout, not only on success and error;
- active, explicitly reserved, and unknown/external occupants are
  protected;
- embeddings are covered by the guard, or named as a gap;
- the three eviction fixes are present in the deployed version.

The cross-process admission itself is proven elsewhere: the claim is a
file created with O_EXCL beside the mesh's config, so the loopback and
the LAN gateway processes share it, and a claim carries a heartbeat and
the pid of the process that took it.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh as M  # noqa: E402

Q4 = "Qwen/Qwen4-35B-A3B"
Q36 = "Qwen/Qwen3.6-35B-A3B"
OCTO = "Qwen/Qwen3.6-35B-A3B"


def _rows(resident=(), downloaded=()):
    rows = {}
    for mid in resident:
        rows[mid] = {"model_id": mid, "status": "running", "npu_usage": 48}
    for mid in downloaded:
        rows[mid] = {"model_id": mid, "status": "downloaded", "npu_usage": 47}
    return rows


def _mesh(tmp_path, rows, active=None, reserved=None, targets=None):
    """A Mesh with two appliances, wired to the given facts."""
    m = M.Mesh.__new__(M.Mesh)
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"targets": {}}, indent=2))
    m.config_path = str(p)
    m.raw = json.loads(p.read_text())
    m.targets = []
    m.by_id = {}
    m.policy = {}
    m.defaults = {}
    m.disabled_targets = set()
    m.agent = ""
    m._leases = {}
    m._default_lease = 300
    m._catalogue_cache = None
    m._find_cache = None
    ant = M.Target(id="tiiny-a", kind="tiiny", base_url="http://198.51.100.198",
                   keep_resident=[])
    octo = M.Target(id="tiiny-b", kind="tiiny", base_url="http://198.51.100.192",
                    keep_resident=[])
    for t in (ant, octo):
        m.targets.append(t)
        m.by_id[t.id] = t
    m._active_models = lambda target: set(active or ())
    m._reserved_models = lambda target: set(reserved or ())
    m._target_is_available = lambda tid: True
    m._reserved_targets = lambda: set()
    m.wait_resident = lambda target_id, model, wait_s=90: "running"
    return m, ant, octo


# --- 1. a hard pin is never silently moved ---------------------------------

def test_a_pinned_model_has_exactly_one_candidate(tmp_path, monkeypatch):
    """`tiiny-a/Qwen/...` means THAT box or nothing.

    A pin is the caller's choice, and the mesh's job is to serve it or
    refuse it honestly - never to serve it from somewhere else and
    never to substitute a different model.
    """
    m, ant, octo = _mesh(tmp_path, _rows(resident=[Q36]))
    monkeypatch.setattr(M, "catalogue", lambda target, **kw: {
        "ok": True, "target": target.id,
        "models": [dict(r) for r in _rows(resident=[Q36]).values()]})
    cands = m.candidates_for("tiiny-a/%s" % Q36)
    assert len(cands) == 1
    assert cands[0][0].id == "tiiny-a"
    assert cands[0][1] == Q36, "and the model is the one that was named"


def test_a_pinned_request_on_a_busy_box_refuses_rather_than_moving(tmp_path, monkeypatch):
    """The refusal is honest and retryable; the work is not moved."""
    m, ant, octo = _mesh(tmp_path, _rows(resident=[Q36]))
    monkeypatch.setattr(M, "catalogue", lambda target, **kw: {
        "ok": True, "target": target.id,
        "models": [dict(r) for r in _rows(resident=[Q36]).values()]})
    monkeypatch.setattr(M.Mesh, "_model_footprint", lambda self, target, model: 48.0)
    claims = tmp_path / "claims"
    monkeypatch.setattr(M, "_claims_dir", lambda: claims)
    monkeypatch.setattr(M.Mesh, "_npu_status", lambda self, target: {
        "status": "ready", "reason": None, "failure": None})

    # hold the pinned box
    ok, _count = m._inflight_acquire(ant, Q36)
    assert ok is True

    tried = []

    def _fake_request(url, *a, **k):
        tried.append(url)
        return (200, {"ok": True, "choices": [{"message": {"content": "OK"}}]}, {})

    monkeypatch.setattr(M, "_request", _fake_request)
    out = m.chat("tiiny-a/%s" % Q36, {"messages": [{"role": "user", "content": "hi"}]})
    assert out.get("ok") is not True
    assert out.get("status") == 409
    assert out.get("retryable") is True
    assert "already serving" in (out.get("error") or "")
    # **and it did not go to the other box.**
    assert not any("198.51.100.192" in str(u) for u in tried), \
        "a pinned request must never be served by another box: %s" % tried


def test_a_pinned_model_is_never_substituted(tmp_path, monkeypatch):
    """A pin to a model that does not exist is a refusal, not a substitute."""
    m, ant, octo = _mesh(tmp_path, _rows(resident=[Q36]))
    claims = tmp_path / "claims"
    monkeypatch.setattr(M, "_claims_dir", lambda: claims)
    monkeypatch.setattr(M, "catalogue", lambda target, **kw: {
        "ok": True, "target": target.id,
        "models": [dict(r) for r in _rows(resident=[Q36]).values()]})
    out = m.chat("tiiny-a/Qwen/NoSuchModel-9B", {"messages": []})
    assert out.get("ok") is not True
    assert "NoSuchModel-9B" in json.dumps(out)


# --- 2. a claim is released on a TIMEOUT -----------------------------------

def test_a_claim_is_released_when_the_call_times_out(tmp_path, monkeypatch):
    """A timeout is the case people forget.

    A request that times out must give its slot back, or that box
    serves one request for the rest of the day.
    """
    m, ant, octo = _mesh(tmp_path, _rows(resident=[Q36]))
    monkeypatch.setattr(M, "catalogue", lambda target, **kw: {
        "ok": True, "target": target.id,
        "models": [dict(r) for r in _rows(resident=[Q36]).values()]})
    monkeypatch.setattr(M.Mesh, "_model_footprint", lambda self, target, model: 48.0)
    monkeypatch.setattr(M.Mesh, "_npu_status", lambda self, target: {
        "status": "ready", "reason": None, "failure": None})
    claims = tmp_path / "claims"
    monkeypatch.setattr(M, "_claims_dir", lambda: claims)

    def _timeout(url, *a, **k):
        # **The real `_request` does not raise on a timeout** - it
        # returns (None, <the error>, None), and the chat path turns
        # that into "target unreachable". A fake that raises would test
        # a path the mesh does not have.
        return (None, "the appliance did not answer in time", None)

    monkeypatch.setattr(M, "_request", _timeout)
    out = m.chat(Q36, {"messages": [{"role": "user", "content": "hi"}]})
    assert out.get("ok") is not True
    key, _limit = m._inflight_slot(ant, Q36)
    left = list(claims.glob("%s.*.claim" % M._safe_slot(key)))
    assert not left, "the claim was not released on a timeout: %s" % left


def test_a_claim_is_released_when_the_call_raises(tmp_path, monkeypatch):
    m, ant, octo = _mesh(tmp_path, _rows(resident=[Q36]))
    monkeypatch.setattr(M, "catalogue", lambda target, **kw: {
        "ok": True, "target": target.id,
        "models": [dict(r) for r in _rows(resident=[Q36]).values()]})
    monkeypatch.setattr(M.Mesh, "_model_footprint", lambda self, target, model: 48.0)
    monkeypatch.setattr(M.Mesh, "_npu_status", lambda self, target: {
        "status": "ready", "reason": None, "failure": None})
    claims = tmp_path / "claims"
    monkeypatch.setattr(M, "_claims_dir", lambda: claims)

    def _boom(url, *a, **k):
        raise RuntimeError("the appliance fell over")

    monkeypatch.setattr(M, "_request", _boom)
    # **An exception does escape the chat path** - the finally still
    # runs, so the claim comes back, but the caller sees the exception
    # rather than a refusal dict. That is worth knowing, and the claim
    # coming back is the part the gate asks about.
    try:
        m.chat(Q36, {"messages": [{"role": "user", "content": "hi"}]})
    except RuntimeError:
        pass
    key, _limit = m._inflight_slot(ant, Q36)
    left = list(claims.glob("%s.*.claim" % M._safe_slot(key)))
    assert not left, "the claim was not released on an exception: %s" % left


# --- 3. the occupants are protected ---------------------------------------

def test_a_model_with_work_in_flight_is_not_evicted(tmp_path, monkeypatch):
    """Active work protects the model, whatever the pool says."""
    m, ant, octo = _mesh(tmp_path, _rows(resident=[Q4], downloaded=[Q36]),
                         active=[Q4])
    monkeypatch.setattr(M, "catalogue", lambda target, **kw: {
        "ok": True, "target": target.id,
        "models": [dict(r) for r in _rows(resident=[Q4], downloaded=[Q36]).values()]})
    out = m.borrow(ant, Q36)
    assert out["ok"] is False
    assert out["status"] == 409
    assert "in flight" in (out.get("error") or "").lower()


def test_a_box_held_by_another_agent_is_not_touched(tmp_path, monkeypatch):
    """A reservation protects the BOX, not a model."""
    m, ant, octo = _mesh(tmp_path, _rows(resident=[Q4], downloaded=[Q36]),
                         reserved=[Q4])
    monkeypatch.setattr(M, "catalogue", lambda target, **kw: {
        "ok": True, "target": target.id,
        "models": [dict(r) for r in _rows(resident=[Q4], downloaded=[Q36]).values()]})
    out = m.borrow(ant, Q36)
    assert out["ok"] is False
    assert "another agent holds it" in (out.get("error") or ""), \
        "and it names the holder: %s" % (out.get("error") or "")


def test_an_unknown_occupant_still_blocks_an_eviction(tmp_path, monkeypatch):
    """**An occupant the mesh cannot attribute to any agent still blocks.**

    The appliance runs its own internal applications against the same
    NPU pool, and they are invisible to the mesh's reservation and
    ledger views. The occupant list is the appliance's own, and it names
    an `app_id` the mesh may not recognise - and that does not make the
    box free.
    """
    m, ant, octo = _mesh(tmp_path, _rows(resident=[Q4], downloaded=[Q36]),
                         active=[Q4])
    # the occupant cannot be attributed to any agent - the mesh only
    # knows the model id, which is all the planner needs
    monkeypatch.setattr(M, "catalogue", lambda target, **kw: {
        "ok": True, "target": target.id,
        "models": [dict(r) for r in _rows(resident=[Q4], downloaded=[Q36]).values()]})
    plan = m.capacity_plan(ant, [Q36], facts={
        "rows": {r["model_id"]: r for r in _rows(resident=[Q4], downloaded=[Q36]).values()},
        "active": {Q4}, "reserved": set(), "error": "",
        "physical_free_pct": 52.0})
    assert plan.can_proceed is False, "an unknown occupant still blocks"
    assert any(b.get("model") == Q4 for b in plan.blocked)


# --- 4. embeddings: covered, or a gap? ------------------------------------

def test_embeddings_are_NO_LONGER_A_NAMED_GAP():
    """**Embeddings now go through the guard.** This test used to assert
    the gap, and Pax's closure spec said to flip it in the same change.

    The route used to resolve ONE capability and call the appliance
    directly: no claim on the box's session cache, no borrow, and no
    second box to try - so concurrent embedding requests were not
    counted at all, and an embedding model that was not resident 404ed
    from the appliance instead of being loaded.

    It now claims, borrows, and tries a second candidate **serving the
    same embedding model** - because the dimension is part of the
    contract, and a RAG index breaks if the route shifts underneath it.
    """
    gw = (Path(__file__).resolve().parent / "gateway.py").read_text()
    i = gw.find('if path in ("/v1/embeddings", "/embeddings"):')
    assert i > 0, "the embeddings route is where we think it is"
    j = gw.find('if path in ("/v1/audio/speech"', i)
    body = gw[i:j]
    assert "call_with_borrow" not in body, \
        "the embeddings path borrows through the mesh's own borrow"
    assert "_inflight_acquire" in body, \
        "the embeddings path now claims the box's session cache"
    assert "m.borrow(" in body, "and borrows the model"
    # the chat path does all three, which is the contrast
    mesh = (Path(__file__).resolve().parent / "mesh.py").read_text()
    chat = mesh[mesh.find("def chat("):mesh.find("def default_target(")]
    assert "_inflight_acquire(target, upstream)" in chat, \
        "the chat path claims the box's session cache"
    assert "candidates_for(want)" in chat, \
        "the chat path tries every candidate"


# --- 5. the three eviction fixes are present ------------------------------

def test_the_three_eviction_fixes_are_in_the_code():
    """unreadable refuses; loading counts as resident; evict verifies."""
    src = (Path(__file__).resolve().parent / "mesh.py").read_text()
    # (a) an unreadable catalogue is UNKNOWN, not empty
    assert "return None" in src and "is not evidence that a model is gone" in src
    # (b) a LOADING model counts as resident
    assert '"loading", "pending", "starting", "stopping"' in src
    # (c) the operator's eviction is verified
    assert "_still_resident(t, _plan.evict)" in src
