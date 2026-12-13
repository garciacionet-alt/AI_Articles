#!/usr/bin/env python3
"""Models take turns. The pool has one floor, and every path reads it.

**From the author, 2026-12-13:** *"TiinyAnt has Qwen4 loaded. I choose Qwen3.6
and UA loaded it, but did not unload Qwen4 - leading to a situation where
NPU RAM is at 95% before KVcache. I think that's a bug."*

He is right, and the bug is that `borrow()` and `lifecycle("start")` had
**no capacity check at all** — the headroom floor lived in a comment, in
the restore, and in the doctor, and neither load path read it.

**What this file defends:**

* The NPU pool holds the weights AND the prompt cache AND the KV
  session cache. A pool whose weights nearly fill it has nowhere to put
  its caches, and the result is slowness with no error message — the
  appliance keeps reporting `status: ready` while it latches
  `pcie_hdma_timeout`. So the floor is on the WEIGHTS PLUS HEADROOM.
* Two 35B models is the case that must be refused: 48 + 47 = 95%, and
  95% is not *greater than* 95%.
* A model with **work in flight** is never evicted. Neither is a model
  on a box another agent holds.
* A direct (operator) start **refuses** a violation and says what would
  have to stop. It does not quietly co-load.
* The refusals are **retryable and named**, not silent.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import capacity  # noqa: E402
import mesh as M  # noqa: E402


Q4 = "Qwen/Qwen4-35B-A3B"
Q36 = "Qwen/Qwen3.6-35B-A3B"


def _rows(resident=(), weights=None):
    """Catalogue rows: {model_id: {status, npu_usage}}."""
    weights = weights or {Q4: 48, Q36: 47}
    return {mid: {"model_id": mid,
                  "status": "running" if mid in resident else "downloaded",
                  "npu_usage": weights.get(mid, 0)}
            for mid in weights}


# --- the planner -----------------------------------------------------------

def test_a_model_that_fits_is_loaded_with_no_eviction():
    """47% of weights + 20% of headroom = 67%. Room for the caches."""
    p = capacity.plan("tiiny-a", [Q36], _rows(), headroom_pct=20)
    assert p.can_proceed is True
    assert p.evict == []
    assert p.weights_pct == 47
    assert p.needed_pct == 67


def test_two_35b_models_do_not_fit():
    """48 + 47 = 95%, and the caches need 20% more. This is the pairing
    that latched a PCIe transfer timeout on Ant."""
    p = capacity.plan("tiiny-a", [Q36], _rows(resident=[Q4]), headroom_pct=20)
    # It fits ONLY once Qwen4 steps aside - so the plan says so, and says
    # what has to stop. `can_proceed` is the operational answer (it can go
    # ahead once Qwen4 stops); `fits_without_eviction` is the arithmetic
    # fact (it does NOT fit as it stands). Two names, because `fits` read
    # as "fits as-is" in exactly the case where something has to stop.
    assert p.can_proceed is True
    assert p.fits_without_eviction is False
    assert p.evict == [Q4]
    assert p.weights_pct == 47
    assert p.needed_pct == 67


def test_a_model_with_work_in_flight_is_never_evicted():
    p = capacity.plan("tiiny-a", [Q36], _rows(resident=[Q4]),
                      active={Q4}, headroom_pct=20)
    assert p.can_proceed is False
    assert p.evict == []
    assert p.blocked and p.blocked[0]["model"] == Q4
    assert p.blocked and p.blocked[0]["reason"] == "in_flight"
    assert "work in flight" in p.blocked[0]["detail"]


def test_a_model_another_agent_holds_is_never_evicted():
    p = capacity.plan("tiiny-a", [Q36], _rows(resident=[Q4]),
                      reserved={Q4}, headroom_pct=20)
    assert p.can_proceed is False
    assert p.evict == []
    assert p.blocked and p.blocked[0]["reason"] == "held_by_another_agent"
    assert "another agent" in p.blocked[0]["detail"]


def test_a_non_keep_model_is_evicted_before_a_keep_resident_one():
    """keep_resident is the BASELINE to restore when idle, not an absolute
    pin - so it goes last, and only when nothing else will do."""
    rows = {"KEEP": {"model_id": "KEEP", "status": "running", "npu_usage": 48},
            "PLAIN": {"model_id": "PLAIN", "status": "running", "npu_usage": 30},
            "WANT": {"model_id": "WANT", "status": "downloaded", "npu_usage": 47}}
    p = capacity.plan("tiiny-a", ["WANT"], rows, keep=["KEEP"], headroom_pct=20)
    assert p.can_proceed is True
    assert p.evict == ["PLAIN", "KEEP"], "the non-keep model goes first"


def test_only_enough_models_are_evicted():
    """One model stopping is one model disturbed."""
    rows = {"A": {"model_id": "A", "status": "running", "npu_usage": 40},
            "B": {"model_id": "B", "status": "running", "npu_usage": 10},
            "WANT": {"model_id": "WANT", "status": "downloaded", "npu_usage": 40}}
    p = capacity.plan("tiiny-a", ["WANT"], rows, headroom_pct=20)
    assert p.can_proceed is True
    assert p.evict == ["A"], "the small model was not disturbed as well"


def test_the_plan_carries_the_math():
    """The operator is told the numbers, not a verdict."""
    p = capacity.plan("tiiny-a", [Q36], _rows(resident=[Q4]), headroom_pct=20)
    d = p.as_dict()
    assert d["headroom_pct"] == 20
    assert d["weights_pct"] == 47
    assert d["needed_pct"] == 67
    assert d["free_pct"] == 33
    assert "headroom" in d["reason"] or "caches" in d["reason"]


def test_a_model_that_is_already_resident_costs_nothing():
    p = capacity.plan("tiiny-a", [Q4], _rows(resident=[Q4]), headroom_pct=20)
    assert p.can_proceed is True
    assert p.evict == []


# --- the mesh's take-turns borrow ------------------------------------------

def _mesh(tmp_path, rows, active=None, reserved=None):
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
    m.failed_starts = {}
    m._leases = {}
    m._default_lease = 300
    m._catalogue_cache = None
    m._find_cache = None
    t = M.Target(id="tiiny-a", kind="tiiny", base_url="http://198.51.100.198",
                 keep_resident=[])
    m.targets = [t]
    m.by_id = {"tiiny-a": t}
    m.calls = []
    m._active_models = lambda target: set(active or ())
    m._reserved_models = lambda target: set(reserved or ())
    m.wait_resident = lambda target_id, model, wait_s=90: "running"

    def _cat(target):
        return {"models": [dict(r) for r in rows.values()]}

    import mesh as _m
    return m, t, _cat


def test_borrow_takes_turns(tmp_path, monkeypatch):
    """The acceptance case: Qwen3.6 (47%) beside idle Qwen4 (48%)."""
    rows = _rows(resident=[Q4])
    m, t, _cat = _mesh(tmp_path, rows)
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    m.lifecycle = lambda tid, model, action, evict=False: (
        m.calls.append((model, action)) or {"ok": True, "status": 200})
    out = m.borrow(t, Q36)
    assert out["ok"] is True
    assert out["evicted"] == [Q4], "the baseline had to step aside"
    assert ("Qwen/Qwen4-35B-A3B", "stop") in m.calls
    assert ("Qwen/Qwen3.6-35B-A3B", "start") in m.calls
    assert m.calls.index(("Qwen/Qwen4-35B-A3B", "stop")) < \
        m.calls.index(("Qwen/Qwen3.6-35B-A3B", "start")), \
        "the old model stops BEFORE the new one loads"


def test_borrow_refuses_when_something_is_in_flight(tmp_path, monkeypatch):
    """No start, no eviction, and a refusal the caller can act on."""
    rows = _rows(resident=[Q4])
    m, t, _cat = _mesh(tmp_path, rows, active={Q4})
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    m.lifecycle = lambda tid, model, action, evict=False: (
        m.calls.append((model, action)) or {"ok": True})
    out = m.borrow(t, Q36)
    assert out["ok"] is False
    assert out["status"] == 409
    assert out["retryable"] is True
    assert out["blocked"], "the blocker is named"
    assert m.calls == [], "nothing was started and nothing was stopped"
    assert "work in flight" in out["error"]


def test_borrow_refuses_when_the_box_is_held(tmp_path, monkeypatch):
    rows = _rows(resident=[Q4])
    m, t, _cat = _mesh(tmp_path, rows, reserved={Q4})
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    m.lifecycle = lambda tid, model, action, evict=False: (
        m.calls.append((model, action)) or {"ok": True})
    out = m.borrow(t, Q36)
    assert out["ok"] is False
    assert out["status"] == 409
    assert m.calls == []


def test_borrow_leaves_a_fitting_model_alone(tmp_path, monkeypatch):
    rows = _rows(resident=[])
    m, t, _cat = _mesh(tmp_path, rows)
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    m.lifecycle = lambda tid, model, action, evict=False: (
        m.calls.append((model, action)) or {"ok": True})
    out = m.borrow(t, Q36)
    assert out["ok"] is True
    assert out["evicted"] == []
    assert m.calls == [("Qwen/Qwen3.6-35B-A3B", "start")]


# --- the guarded direct start ----------------------------------------------

def test_a_direct_start_refuses_a_violation_by_default(tmp_path, monkeypatch):
    """There is no request afterwards to clean up after an operator's
    start, so it refuses and says what would have to stop.

    The REAL lifecycle runs here, with only the appliance's HTTP call
    stubbed - stubbing the function under test would prove nothing.
    """
    rows = _rows(resident=[Q4])
    m, t, _cat = _mesh(tmp_path, rows)
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    calls = []
    monkeypatch.setattr(M, "_request", lambda *a, **k: (
        calls.append(a[0]) or (200, {"ok": True}, {})))
    out = m.lifecycle("tiiny-a", Q36, "start")
    assert out["ok"] is False
    assert out["status"] == 409
    assert out["would_evict"] == [Q4]
    # the BEFORE arithmetic, which is the sentence that refuses:
    # 48 + 47 + 20 = 115
    assert out["capacity"]["needed_before_pct"] == 115
    assert out["capacity"]["weights_before_pct"] == 95
    assert not [c for c in calls if "/api/v1/models/" in str(c)], \
        "nothing was started"


def test_the_evict_path_is_explicit(tmp_path, monkeypatch):
    """`evict: true` is the operator saying 'yes, stop those'."""
    rows = _rows(resident=[Q4])
    m, t, _cat = _mesh(tmp_path, rows)
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    calls = []
    monkeypatch.setattr(M, "_request", lambda *a, **k: (
        calls.append(a[0]) or (200, {"ok": True}, {})))
    out = m.lifecycle("tiiny-a", Q36, "start", evict=True)
    assert out["ok"] is True
    # the model calls, not the reads the planner does to size the plan
    model_calls = [c for c in calls if "/api/v1/models/" in str(c)]
    assert model_calls, "the start went to the appliance"
    # and the model that had to make way ACTUALLY STOPPED. A flag that
    # only lifts the guard would let the co-load happen silently - the
    # exact thing the guard exists to prevent.
    assert len(model_calls) >= 2, "the eviction has to happen, not just be permitted"
    assert model_calls[0].endswith("/stop"), \
        "the model that had to make way stops BEFORE the new one starts"
    assert model_calls[-1].endswith("/start")


# --- one planner, everywhere -----------------------------------------------

def test_the_doctor_and_the_borrow_use_the_same_planner():
    """Four paths with four copies of the arithmetic is four paths that
    disagree - and the disagreement is invisible until a box times out."""
    src = (Path(__file__).resolve().parent / "mesh.py").read_text()
    assert "capacity.plan(" in src
    assert src.count("capacity.plan(") >= 1
    assert "from . import capacity" in src or "import capacity" in src
    doc = (Path(__file__).resolve().parent / "tiiny_doctor.py").read_text()
    assert "capacity" in doc.lower() or "npu" in doc.lower(), \
        "the doctor reports the same verdict"


def test_the_planner_is_pure():
    """Every fact is an argument, so the planner can be called from a test
    with facts invented on the spot - and with no appliance in the room."""
    import inspect
    src = inspect.getsource(capacity.plan)
    for banned in ("urllib", "requests", "http", "socket"):
        assert banned not in src, "the planner does I/O: %s" % banned

# --- the refusal has to survive the trip to the caller --------------------

def test_a_refusal_is_not_the_same_as_nothing_needed(tmp_path, monkeypatch):
    """`needed: False` used to mean "nothing to do". It now also means
    "refused", and a caller that gates on `needed` alone drops the
    refusal and calls the appliance anyway - which answers with its own
    generic 404. The mesh knew why; the caller was told something else."""
    m, t2, _cat = _mesh(tmp_path, _rows(resident=[Q4]), active={Q4})
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    m.lifecycle = lambda tid, model, action, evict=False: {"ok": True}
    calls = []
    out, info = m.call_with_borrow(t2, Q36, lambda: calls.append("called"))
    assert calls == [], "the call went out despite the refusal"
    assert out is None
    assert info["status"] == 409
    assert info["retryable"] is True


def test_the_lock_is_shared_across_mesh_instances(tmp_path):
    """The gateway builds a fresh Mesh per request, so a lock on the
    instance is a new lock every time and serialises NOTHING. Two
    requests each plan against the same free pool, and both decide they
    fit."""
    a, _, _ = _mesh(tmp_path, _rows())
    b, _, _ = _mesh(tmp_path, _rows())
    assert a._target_lock("tiiny-a") is b._target_lock("tiiny-a"), \
        "two Mesh objects in one process must share the lock"


def test_a_different_config_gets_a_different_lock(tmp_path):
    a, _, _ = _mesh(tmp_path, _rows())
    b, _, _ = _mesh(tmp_path, _rows())
    b.config_path = str(tmp_path / "other.json")
    assert a._target_lock("tiiny-a") is not b._target_lock("tiiny-a")

# --- the restore is VERIFIED, not assumed ----------------------------------

def test_the_restore_is_verified_and_reported(tmp_path, monkeypatch):
    """A stop that races a model still loading does not take effect, and
    the appliance ends up holding BOTH the borrowed model and the evicted
    one - 95% of the pool with nowhere to put the caches. That is not
    theoretical: it is what happened on 2026-12-13 when a client hung up
    mid-request. So the restore is read back from the appliance and a
    step that did not take is REPORTED."""
    m, t2, _cat = _mesh(tmp_path, _rows(resident=[Q4]))
    calls = []
    resident = {"Qwen/Qwen3.6-35B-A3B"}   # the stop does not take

    def fake_cat(target):
        return {"models": [{"model_id": mid, "status": "running", "npu_usage": 47}
                           for mid in resident] +
                [{"model_id": Q4, "status": "downloaded", "npu_usage": 48}]}
    monkeypatch.setattr(M, "catalogue", lambda target: fake_cat(target))
    m.lifecycle = lambda tid, model, action, evict=False: (
        calls.append((model, action)) or {"ok": True, "status": 200})
    out = m.unborrow(t2, Q36, [], ["Qwen/Qwen4-35B-A3B"])
    stops = [o for o in out if o["action"] == "stop"]
    assert len(stops) >= 2, "the stop is retried once"
    assert stops[-1].get("verified") is False, \
        "a stop that did not take is reported, not assumed"
    assert any(o.get("error") for o in stops), "and it says what happened"


def test_the_evicted_baseline_is_put_back(tmp_path, monkeypatch):
    m, t2, _cat = _mesh(tmp_path, _rows(resident=[Q4]))
    resident = set()
    def fake_cat(target):
        return {"models": [{"model_id": mid, "status": "running", "npu_usage": 47}
                           for mid in resident] +
                [{"model_id": mid, "status": "downloaded", "npu_usage": 48}
                 for mid in ("Qwen/Qwen4-35B-A3B",) if mid not in resident]}
    monkeypatch.setattr(M, "catalogue", lambda target: fake_cat(target))
    def fake_lifecycle(tid, model, action, evict=False):
        if action == "start":
            resident.add(model)
        else:
            resident.discard(model)
        return {"ok": True, "status": 200}
    m.lifecycle = fake_lifecycle
    out = m.unborrow(t2, Q36, [], ["Qwen/Qwen4-35B-A3B"])
    assert "Qwen/Qwen4-35B-A3B" in resident, "the baseline came back"
    restore = [o for o in out if o["action"] == "restore"]
    assert restore and restore[0].get("verified") is True
