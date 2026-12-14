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
import subprocess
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

    def _lifecycle(tid, model, action, evict=False):
        # **A stop that takes effect is visible when the box is read
        # back.** The eviction is verified before the load that depends
        # on it, so the fake has to move the model off the catalogue -
        # a fake that records the stop and leaves the model resident is
        # a fake of a box where the stop did not take.
        m.calls.append((model, action))
        if action == "stop" and model in rows:
            rows[model]["status"] = "stopped"
        return {"ok": True, "status": 200}
    m.lifecycle = _lifecycle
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

    def _fake_request(url, *a, **k):
        calls.append(url)
        # **A stop that takes effect is visible when the box is read
        # back.** The eviction is verified before the start, so the fake
        # has to move the model off the catalogue - a fake that records
        # the stop and leaves the model resident is a fake of a box where
        # the stop did not take.
        if str(url).endswith("/stop"):
            for r in rows.values():
                if r.get("status") == "running":
                    r["status"] = "stopped"
        return (200, {"ok": True}, {})
    monkeypatch.setattr(M, "_request", _fake_request)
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


# --- the box's OWN verdict, and the contention guard ----------------------

def test_a_latched_box_is_refused_instead_of_hanging(tmp_path, monkeypatch):
    """A box that is FAULTING NOW cannot serve anything.

    The mesh was reading /api/v1/npu/status and throwing the verdict
    away - so a sick box looked like a box with room, and the request
    went out and hung for the full timeout instead of being refused in
    milliseconds.

    **The verdict is `failure` and `status`, NOT `reason`** - see the
    test below for why that distinction is the whole ballgame.
    """
    m, t, _cat = _mesh(tmp_path, _rows(resident=[Q4]))
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    monkeypatch.setattr(M.Mesh, "_npu_status",
                        lambda self, target: {"status": "error",
                                              "failure": {"code": "npu_overrun"},
                                              "reason": None})
    out = m.borrow(t, Q4)
    assert out["ok"] is False
    assert "npu_overrun" in (out.get("error") or ""), \
        "and the refusal names the appliance's own current fault"
    assert out["status"] == 409


def test_an_OLD_fault_does_not_take_a_healthy_box_offline(tmp_path, monkeypatch):
    """`reason` is a HISTORY. A box that recovered keeps the code.

    tiiny-a read, on 2026-12-13, with its NPU healthy:

        status: "ready"   status_message: "The NPU is ready."
        reason: {"code": "pcie_hdma_timeout",   <- from 2026-12-12
                 "message": "The NPU PCIe HDMA transfer timed out."}
        failure: null

    tiiny-b, which had never faulted, read `reason: null`.

    **Refusing on `reason` would have taken a healthy box offline for
    ever because of a fault from last week.**
    """
    m, t, _cat = _mesh(tmp_path, _rows(resident=[Q4]))
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    monkeypatch.setattr(M.Mesh, "_npu_status",
                        lambda self, target: {
                            "status": "ready",
                            "status_message": "The NPU is ready.",
                            "reason": {"code": "pcie_hdma_timeout",
                                       "message": "The NPU PCIe HDMA transfer timed out."},
                            "failure": None})
    assert m._npu_fault(m._npu_status(t)) == "", \
        "an old fault is history, not a verdict"
    out = m.borrow(t, Q4)
    assert out["ok"] is True, "so the box still serves"


def test_a_healthy_npu_is_not_refused(tmp_path, monkeypatch):
    m, t, _cat = _mesh(tmp_path, _rows(resident=[Q4]))
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    monkeypatch.setattr(M.Mesh, "_npu_status",
                        lambda self, target: {"reason": {"code": "ok"},
                                              "free_pct": 52.0, "used_pct": 48.0})
    assert m._npu_reason(m._npu_status(t)) == "ok"
    assert m._npu_free_pct(m._npu_status(t)) == 52.0


def test_two_requests_cannot_share_one_boxes_session_cache(tmp_path, monkeypatch):
    """ONE request per box for a big model.

    The NPU holds the weights, the prompt cache and a KV session cache
    per request in flight. The 20% headroom is sized for ONE session's
    cache - so two concurrent requests on one box make the appliance
    evict a session cache, and the evicted agent re-prefills its whole
    context on its next turn.

    tiiny-a latched that way on 2026-12-13: one 35B resident, two
    agents, and the box stopped answering entirely.
    """
    m, t, _cat = _mesh(tmp_path, _rows(resident=[Q4]))
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    monkeypatch.setattr(M.Mesh, "_model_footprint", lambda self, target, model: 48.0)
    claims = tmp_path / "claims"
    monkeypatch.setattr(M, "_claims_dir", lambda: claims)

    held = []
    out = m.call_with_borrow(t, Q4, lambda: held.append("first") or "ok")
    assert out[0] == "ok"

    # the second request on the same box, while the first is in flight
    got = m._inflight_acquire(t, Q4)
    assert got[0] is True, "the first request gave its slot back"
    second = m.call_with_borrow(t, Q4, lambda: "should not run")
    assert second[0] is None, "the second request did not go out"
    refusal = second[1]
    assert refusal["status"] == 409
    assert refusal["retryable"] is True
    assert refusal["limit"] == 1
    assert "KV cache" in refusal["detail"] or "session" in refusal["detail"]


def test_a_claim_is_a_file_so_two_PROCESSES_cannot_both_hold_the_box(tmp_path, monkeypatch):
    """The loopback gateway and the LAN gateway are separate processes.

    A counter in memory only ever knew about its own process, so each
    gateway could admit the same constrained resource on its own. **The
    claim is a file created with O_EXCL**, which is atomic across
    processes.
    """
    m, t, _cat = _mesh(tmp_path, _rows(resident=[Q4]))
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    monkeypatch.setattr(M.Mesh, "_model_footprint", lambda self, target, model: 48.0)
    claims = tmp_path / "claims"
    monkeypatch.setattr(M, "_claims_dir", lambda: claims)

    ok, _count = m._inflight_acquire(t, Q4)
    assert ok is True
    key, _limit = m._inflight_slot(t, Q4)
    name = "%s.0.claim" % M._safe_slot(key)

    # a SEPARATE PROCESS tries to claim the same box
    script = (
        "import sys, os\n"
        "d = sys.argv[1]\n"
        "n = sys.argv[2]\n"
        "try:\n"
        "    fd = os.open(os.path.join(d, n), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)\n"
        "    os.close(fd)\n"
        "    print('ACQUIRED')\n"
        "except FileExistsError:\n"
        "    print('REFUSED')\n"
    )
    out = subprocess.run([sys.executable, "-c", script, str(claims), name],
                         capture_output=True, text=True, timeout=60)
    assert "REFUSED" in out.stdout, \
        "another process was refused the claim: %r %r" % (out.stdout, out.stderr)


def test_a_claim_left_by_a_dead_process_is_reclaimed(tmp_path, monkeypatch):
    """A crash must not block a box for ever."""
    m, t, _cat = _mesh(tmp_path, _rows(resident=[Q4]))
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    monkeypatch.setattr(M.Mesh, "_model_footprint", lambda self, target, model: 48.0)
    claims = tmp_path / "claims"
    monkeypatch.setattr(M, "_claims_dir", lambda: claims)
    claims.mkdir(parents=True, exist_ok=True)
    stale = claims / "tiiny-a__large_.0.claim"
    stale.write_text("1 0")
    import os as _os
    old = _os.utime(stale, (0, 0))     # a long-dead claim
    assert M._claim_is_stale(stale)
    ok, _count = m._inflight_acquire(t, Q4)
    assert ok is True, "the stale claim was reclaimed"


def test_the_claim_is_released_when_the_call_finishes(tmp_path, monkeypatch):
    """A slot that is never given back is a box that serves one request
    for the rest of the day."""
    m, t, _cat = _mesh(tmp_path, _rows(resident=[Q4]))
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    monkeypatch.setattr(M.Mesh, "_model_footprint", lambda self, target, model: 48.0)
    claims = tmp_path / "claims"
    monkeypatch.setattr(M, "_claims_dir", lambda: claims)

    def _boom():
        raise RuntimeError("the call failed")
    try:
        m.call_with_borrow(t, Q4, _boom)
    except RuntimeError:
        pass
    key, _limit = m._inflight_slot(t, Q4)
    left = list(claims.glob("%s.*.claim" % M._safe_slot(key)))
    assert not left, "the claim file came back: %s" % left


# --- Pax's three eviction defects -----------------------------------------

def test_an_unreadable_catalogue_refuses_rather_than_proceeding(tmp_path, monkeypatch):
    """A failure to read is not evidence that a model is gone.

    `_still_resident()` used to return an empty list when the catalogue
    could not be read, and an empty list reads as "nothing is still
    there" - so the dependent load went ahead on a pool nobody could
    confirm. **An unverifiable eviction is not an eviction.**

    And the catalogue never raises: it returns `ok: false` with no rows,
    which is indistinguishable from an empty box unless the flag is
    read. That is the shape the fail-open actually took.
    """
    m, t, _cat = _mesh(tmp_path, _rows(resident=[Q4]))
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    monkeypatch.setattr(M.Mesh, "_model_footprint", lambda self, target, model: 48.0)
    monkeypatch.setattr(M, "catalogue",
                        lambda target: {"ok": False, "models": [], "error": "unreachable"})
    assert m._still_resident(t, [Q4]) is None, "unreadable is UNKNOWN, not empty"
    out = m.borrow(t, Q36)
    assert out["ok"] is False
    assert out["status"] == 409
    assert "could not be read" in (out.get("error") or "")


def test_a_model_that_is_LOADING_counts_as_still_resident(tmp_path, monkeypatch):
    """It is loading its weights into the pool - it occupies the NPU now.

    Counting only `running` made the verification blind to exactly the
    race it was written to catch.
    """
    m, t, _cat = _mesh(tmp_path, _rows(resident=[Q4]))
    rows = _rows(resident=[Q4])
    rows[Q4]["status"] = "loading"
    monkeypatch.setattr(M, "catalogue", lambda target: {"models": list(rows.values())})
    still = m._still_resident(t, [Q4])
    assert still == [Q4], "a loading model is still occupying the pool"


def test_the_operator_eviction_is_verified_like_the_borrow(tmp_path, monkeypatch):
    """`evict: true` used to discard the stop's result and start anyway.

    The stop is a request, not a fact: it races a model that is still
    loading and does not always take. Here it does not take - the model
    is still resident when the box is read back - so the start must not
    happen.
    """
    rows = _rows(resident=[Q4])
    m, t, _cat = _mesh(tmp_path, rows)
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    monkeypatch.setattr(M.Mesh, "_model_footprint", lambda self, target, model: 48.0)
    calls = []

    def _fake_request(url, *a, **k):
        calls.append(url)
        # the stop is RECORDED but does not take: the row stays running
        return (200, {"ok": True}, {})
    monkeypatch.setattr(M, "_request", _fake_request)
    out = m.lifecycle(t.id, Q36, "start", evict=True)
    assert out["ok"] is False
    assert out["status"] == 409
    assert out.get("still_resident") == [Q4], "and it names the model that would not stop"
    assert not any(str(c).endswith("/start") for c in calls), \
        "nothing was started - the room was never made"


def test_the_chat_path_claims_the_slot_and_spreads_to_the_other_box(tmp_path, monkeypatch):
    """The guard that only lived in call_with_borrow() never saw chat traffic.

    Two agents landed on one box anyway, and the box spent over 120
    seconds per request. **The claim belongs in the path every agent
    request takes.**
    """
    src = (Path(__file__).resolve().parent / "mesh.py").read_text()
    i = src.find("def chat(")
    j = src.find("def default_target(", i)
    body = src[i:j]
    assert "_inflight_acquire(target, upstream)" in body, \
        "the chat path claims the box's session cache"
    # and the refusal moves to the NEXT box rather than failing the request
    assert body.count("_inflight_release(target, upstream)") >= 2, \
        "the slot comes back on every path out"


def test_a_large_model_claims_the_BOX_not_the_model(tmp_path, monkeypatch):
    """Two different large models on one box contend for the same pool.

    Pax's question: the safe unit may be one large inference per BOX,
    because a 36B and a 47B model on one box still fight over the caches.
    """
    m, t, _cat = _mesh(tmp_path, _rows(resident=[Q4]))
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    monkeypatch.setattr(M.Mesh, "_model_footprint", lambda self, target, model: 47.0)
    key, limit = m._inflight_slot(t, "some/other-35B")
    assert limit == 1
    assert key == "%s|*large*" % t.id, "the unit is the box"
    # and a small model gets its own slot, with room for two
    monkeypatch.setattr(M.Mesh, "_model_footprint", lambda self, target, model: 4.0)
    key2, limit2 = m._inflight_slot(t, "some/4B-model")
    assert limit2 == 2
    assert key2 == "%s|some/4B-model" % t.id


def test_a_small_model_may_serve_two(tmp_path, monkeypatch):
    """The limit follows the footprint: a small model leaves room for
    more than one session's cache."""
    m, t, _cat = _mesh(tmp_path, _rows())
    monkeypatch.setattr(M, "catalogue", lambda target: _cat(target))
    monkeypatch.setattr(M.Mesh, "_model_footprint", lambda self, target, model: 4.0)
    assert m._concurrency_limit(t, "some/4B-model") == 2
    monkeypatch.setattr(M.Mesh, "_model_footprint", lambda self, target, model: None)
    assert m._concurrency_limit(t, "unknown/model") == 1, \
        "an appliance that cannot say gets the strict answer"


# --- the EVICTION is verified before the load that depends on it -----------

def test_a_stop_that_does_not_take_stops_the_load(tmp_path, monkeypatch):
    """A stop is a request, not a fact.

    The plan's arithmetic assumed the evicted model would be gone. If the
    stop races a model that is still loading and does not take, and we
    load anyway, the box ends up with the borrowed model AND the one we
    meant to evict: two 35B models at 95% of the pool with nowhere to
    put the caches.

    That is not hypothetical — tiiny-b was found at 95% (Qwen3.6 47%
    + Sage 48%) with no error and no ledger entry, which is what an
    unverified eviction looks like from the outside.
    """
    m, t2, _cat = _mesh(tmp_path, _rows(resident=[Q4]))
    resident = {"Qwen/Qwen4-35B-A3B"}   # the stop does not take

    def fake_cat(target):
        return {"models": [{"model_id": mid, "status": "running", "npu_usage": 48}
                           for mid in resident] +
                [{"model_id": mid, "status": "downloaded", "npu_usage": 47}
                 for mid in ("Qwen/Qwen3.6-35B-A3B",) if mid not in resident]}
    monkeypatch.setattr(M, "catalogue", lambda target: fake_cat(target))
    started = []
    m.lifecycle = lambda tid, model, action, evict=False: (
        started.append((model, action)) or {"ok": True, "status": 200})
    out = m.borrow(t2, Q36)
    assert out["ok"] is False
    assert out["status"] == 409
    assert out["retryable"] is True
    assert out["still_resident"] == [Q4], "and it says which model did not stop"
    assert ("Qwen/Qwen3.6-35B-A3B", "start") not in started, \
        "nothing was loaded - the pool is exactly what the floor forbids"


def test_the_eviction_is_verified_by_reading_the_box_back(tmp_path, monkeypatch):
    """The verification is a read, not an assumption."""
    src = (Path(__file__).resolve().parent / "mesh.py").read_text()
    assert "_still_resident" in src
    i = src.find("for mid in plan.evict:")
    j = src.find('r = self.lifecycle(target.id, model, "start")', i)
    assert "still = self._still_resident(target, plan.evict)" in src[i:j], \
        "the eviction is verified BETWEEN the stop and the start"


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
    claims = tmp_path / "claims"
    monkeypatch.setattr(M, "_claims_dir", lambda: claims)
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
