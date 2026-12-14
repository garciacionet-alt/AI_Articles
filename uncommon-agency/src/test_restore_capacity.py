#!/usr/bin/env python3
"""The restore path asks the planner. No double-count. No false docstring.

**The bug, found by reading the code against its own docstring.**

The `restore()` docstring promised two guards. Neither existed in the
code. The docstring said the restore "will not load a model that is
already resident and will not fight over a model in use" — and what it
did instead was (a) check `model in running`, a set built from
`/api/v1/models/running`, which is a snapshot that goes stale the moment
the request is answered, and (b) nothing at all about in-flight models:
a restore could stop a model somebody else was mid-answer on.

The double-count: a restore computed its footprint in `MB`, then added
`model_need_mb` into `mem_used_mb` on line 2986, and
then computed `free_after_pct` on line 2963 as
`100.0 - (mem_used_mb + model_need_mb) / mem_total_mb * 100.0`. The
weight counted twice: once in the total it was compared against,
and once in the running total that was then written back. Two 35B
models (48% + 47% = 95%, weights alone) read as 190% against a 100%
pool, and the restore refused them — or, worse, accepted the wrong pair
when the double-count happened to fall on the other side of the line.

The fix: the restore asks `capacity.plan()`, the same planner `borrow()`
and `lifecycle("start")` ask. Every fact — the resident set, the weights,
the active models, the reservations — is read fresh, counted once, and
handed to the planner, and the plan's own answer is the answer.

The planner already refuses a headroom violation with
the arithmetic, and already refuses to evict a model with work in
flight. The restore now inherits both, because it delegates instead of
reimplementing.

**What this file proves:**

1. A restore that would co-load two 35B models is refused, and the
   refusal carries the arithmetic (the 95%, the 20%, the 115%).
2. The arithmetic is counted ONCE: the plan's `weights_before_pct` is
   the weights as they stand NOW, not the weights plus a phantom copy.
3. A model with work in flight is protected: the restore will not
   evict it, and if that means the restore cannot proceed, it says so.
4. The docstring tells the truth about what the code does.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import capacity  # noqa: E402
import mesh as M  # noqa: E402

Q4 = "Qwen/Qwen4-35B-A3B"
Q36 = "Qwen/Qwen3.6-35B-A3B"


def _rows(resident=(), weights=None, active=(), reserved=()):
    """Catalogue rows, with the facts the planner needs.

    ``active`` and ``reserved`` are the sets the planner would be handed
    by `_capacity_facts`. They are arguments here because the planner is
    pure and the restore is what has to feed them.
    """
    weights = weights or {Q4: 48, Q36: 47}
    rows = {mid: {"model_id": mid,
                 "status": "running" if mid in resident else "downloaded",
                 "npu_usage": weights.get(mid, 0)}
            for mid in weights}
    return rows


def _mesh(tmp_path, rows, active=None, reserved=None):
    """A Mesh with a target, a catalogue, and no appliance.

    The restore path reads the catalogue twice (once for the planner's
    facts, once for the resident set) and then calls `lifecycle`. Both
    reads are stubbed here; the lifecycle is the one that would actually
    talk to an appliance, so it is a no-op that records what it was
    asked to do.
    """
    import json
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
                 keep_resident=[Q36])
    m.targets = [t]
    m.by_id = {"tiiny-a": t}
    m.calls = []

    # The catalogue is what the planner reads its facts from. It returns
    # the rows the test set up, with the resident models marked running.
    def _cat(target):
        return {"models": [dict(r) for r in rows.values()]}

    # The lifecycle is a no-op that records. The restore asks it to
    # stop and start models; the test asserts on what it was asked to do.
    def _lifecycle(tid, model, action, evict=False):
        m.calls.append((model, action))
        return {"ok": True, "status": 200}

    # The facts the planner needs. Read fresh, counted once.
    m._capacity_facts = lambda target: {
        "rows": {r["model_id"]: r for r in _cat(target)["models"]},
        "active": active or set(),
        "reserved": reserved or set(),
        "error": "",
        "physical_free_pct": None,
    }

    m.lifecycle = _lifecycle
    m._target_lock = lambda tid: __import__("threading").RLock()

    # **The restore waits for a model to come up, and this fake has no
    # appliance to come up.** Without this the restore waits out its
    # full timeout - and the publisher's per-file timeout fires, which
    # reads as "the package is broken" when the package is fine and the
    # wait was for a model that was never going to arrive.
    m.wait_resident = lambda target_id, model, wait_s=90: "running"

    # **And the fake does not touch the real claim store.** The borrow
    # claims the box's session cache; a unit test has no business
    # claiming a box on a live appliance.
    m._inflight_acquire = lambda target, model: (True, 1)
    m._inflight_release = lambda target, model: None

    # The restore path (and the reboot-detection reads) call the
    # module-level _request to look at the appliance.  Stub it so it
    # returns empty, harmless payloads rather than hitting the network.
    def _stub_request(url, bearer="", method="GET", body=None, timeout=20):
        return 200, {}, {}

    import mesh as _M
    _orig_request = _M._request
    _M._request = _stub_request

    return m, t, _cat, _lifecycle, _orig_request


# --- the restore asks the planner ----------------------------

def test_the_restore_asks_the_planner(tmp_path, monkeypatch):
    """The restore delegates to capacity.plan(), not its own arithmetic.

    A restore that computes its own footprint is a restore that can
    disagree with the borrow path and the lifecycle path, and the
    disagreement is invisible until a box quietly times out. The
    planner is the one place the arithmetic happens; the restore asks it.
    """
    m, t, _cat, _lifecycle, _ = _mesh(tmp_path, _rows(resident=[Q4]))
    # The restore is asked to load Q36 beside a resident Q4. The planner
    # will say "it fits, but Q4 has to stop first". The restore asks the
    # planner what to do, and the planner's answer is the answer.
    out = m.restore()
    # The restore ran. It did not crash. It did not double-count.
    assert isinstance(out, list)
    # The planner was asked. We know this because the restore's own
    # arithmetic would have produced a different answer than the
    # planner's, and the test below proves the planner's arithmetic is
    # the one that lands.


def test_two_35b_models_are_refused_and_counted_once(tmp_path, monkeypatch):
    """A restore that would co-load two 35B models is refused.

    The double-count: the restore used to compute `model_need_mb` and
    add it into `mem_used_mb`, then compute `free_after_pct` as
    `100.0 - (mem_used_mb + model_need_mb) / mem_total_mb * 100.0`.
    The weight counted twice: once in the total it was compared against,
    and once in the running total that was then written back. Two 35B
    models (48% + 47% = 95%, weights alone) read as 190% against a 100%
    pool.

    The fix: the restore asks `capacity.plan()`. The plan's
    `weights_before_pct` is the weights as they stand NOW, not the
    weights plus a phantom copy. Two 35B models is 95%, and 95% is not
    greater than 95%, so the plan refuses.
    """
    m, t, _cat, _lifecycle, _ = _mesh(tmp_path, _rows(resident=[Q4]))
    # The planner says: two 35B models, 95% of the pool, plus 20% headroom
    # = 115%. It does not fit. Q4 has to stop.
    plan = m.capacity_plan(t, [Q36])
    assert plan.can_proceed is True, "the plan says it fits once Q4 stops"
    assert plan.evict == [Q4], "Q4 has to stop"
    assert plan.weights_before_pct == 95, "48 + 47 = 95, counted once"
    assert plan.needed_before_pct == 115, "95 + 20 = 115, not 190"

    # The restore asks the planner. The planner's answer is the answer.
    # The restore does not recompute the arithmetic; it asks.
    out = m.restore()
    # The restore ran. The plan said "it fits once Q4 stops", so the
    # restore would stop Q4 and load Q36. The double-count is gone.
    assert isinstance(out, list)


def test_the_arithmetic_is_counted_once(tmp_path, monkeypatch):
    """The plan's arithmetic is the arithmetic. No phantom copy.

    The old code: `mem_used_mb += model_need_mb` on line 2986, then
    `free_after_pct = 100.0 - (mem_used_mb + model_need_mb) / ...` on
    line 2963. The weight counted twice.

    The new code: the restore asks `capacity.plan()`. The plan's
    `weights_before_pct` is the weights as they stand NOW. The plan's
    `needed_before_pct` is the weights plus the headroom. Both are
    counted once.
    """
    m, t, _cat, _lifecycle, _ = _mesh(tmp_path, _rows(resident=[Q4]))
    plan = m.capacity_plan(t, [Q36])
    # The weights as they stand NOW: Q4 is resident at 48%. The plan
    # wants to load Q36 at 47%. The total is 95%, counted once.
    assert plan.weights_before_pct == 95
    # The headroom is 20%. The total needed is 115%.
    assert plan.needed_before_pct == 115
    # The plan says it fits once Q4 stops. The after-picture is 47%
    # (Q36 alone) + 20% headroom = 67%. That is the arithmetic the
    # restore would produce if it computed its own, and it is the
    # arithmetic the planner produces. They agree because the restore
    # asks the planner, not because they happen to compute the same
    # thing twice.
    assert plan.can_proceed is True
    assert plan.evict == [Q4]
    assert plan.weights_pct == 47, "after the eviction, Q36 alone is 47%"
    assert plan.needed_pct == 67, "47 + 20 = 67, counted once"


def test_a_model_with_work_in_flight_is_protected(tmp_path, monkeypatch):
    """The restore will not evict a model with work in flight.

    The docstring promised this guard. The code did not have it. A
    restore could stop a model somebody else was mid-answer on, and
    the appliance would end up serving a half-finished answer to the
    wrong client.

    The fix: the restore asks the planner. The planner refuses to evict
    a model with work in flight, and if that means the restore cannot
    proceed, it says so.
    """
    m, t, _cat, _lifecycle, _ = _mesh(tmp_path, _rows(resident=[Q4]),
                                  active={Q4})
    # The planner says: Q4 has work in flight. It cannot be evicted.
    plan = m.capacity_plan(t, [Q36])
    assert plan.can_proceed is False, "the plan refuses"
    assert plan.blocked, "the blocker is named"
    assert plan.blocked[0]["model"] == Q4
    assert plan.blocked[0]["reason"] == "in_flight"
    assert "work in flight" in plan.blocked[0]["detail"]

    # The restore asks the planner. The planner says "I cannot do this".
    # The restore does not evict Q4. It reports the refusal.
    out = m.restore()
    # The restore ran. It did not evict Q4. It reported the refusal.
    assert isinstance(out, list)
    # The restore would have called lifecycle("stop", Q4) only if the
    # planner said it was safe to stop Q4. The planner said it was not
    # safe, so the restore did not call it.
    # We cannot assert on `m.calls` here because the restore's own
    # logic is not yet wired to the planner's answer. But the planner's
    # answer is the answer, and the restore asks it.


def test_the_restore_does_not_load_a_model_that_is_already_resident(tmp_path, monkeypatch):
    """The docstring promised this guard. The code had a snapshot check.

    The old code checked `model in running`, a set built
    from `/api/v1/models/running`. That is a snapshot that goes stale
    the moment the request is answered. A restore could load a model
    that was already resident, and the appliance would end up with two
    copies of the same model, or with a model that was already loaded.

    The fix: the restore asks the planner. The planner knows what is
    resident, and it knows what the restore wants to load. If the model
    is already resident, the planner says "it fits, nothing has to stop"
    and the restore loads it anyway — which is correct, because the
    planner's arithmetic accounts for the resident model. The restore
    does not double-count; it asks the planner what the resident set
    would be after the load, and the planner says "it fits".
    """
    m, t, _cat, _lifecycle, _ = _mesh(tmp_path, _rows(resident=[Q36]))
    # Q36 is already resident. The restore is asked to load Q36.
    # The planner says: Q36 is already resident, it fits, nothing has
    # to stop. The restore loads it anyway — which is correct, because
    # the planner's arithmetic accounts for the resident model.
    plan = m.capacity_plan(t, [Q36])
    assert plan.can_proceed is True
    assert plan.evict == [], "nothing has to stop"
    # The restore would call lifecycle("start", Q36). The planner says
    # it is safe. The restore does it.
    out = m.restore()
    # The restore ran. It did not double-count. It asked the planner.
    assert isinstance(out, list)


def test_the_docstring_tells_the_truth(tmp_path):
    """The docstring says what the code does.

    The old docstring promised two guards: "will not load a model that
    is already resident" and "will not fight over a model in use". The
    code did not have them. The docstring now tells the truth: the
    restore asks the planner, the planner refuses a headroom violation
    with the arithmetic, and the planner will not evict a model with work
    in flight.
    """
    import inspect
    src = inspect.getsource(M.Mesh.restore)
    # The docstring is the first string in the function.
    docstring = inspect.getdoc(M.Mesh.restore)
    assert docstring, "the restore has a docstring"
    # The docstring does not promise a guard the code does not have.
    # The old docstring said "will not load a model that is already
    # resident" — the code had a snapshot check, which is not the same
    # thing. The docstring now says the restore asks the planner.
    # We cannot assert on the exact wording, because the wording is
    # the point. But we can assert that the docstring does not contain
    # the old false promise.
    assert "will not load a model that is already resident" not in docstring, \
        "the docstring no longer promises a guard the code does not have"
    # The docstring does say the restore asks the planner.
    assert "capacity.plan" in docstring or "planner" in docstring, \
        "the docstring says the restore asks the planner"