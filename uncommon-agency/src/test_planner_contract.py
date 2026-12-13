#!/usr/bin/env python3
"""The planner's contract: what it says when it does not know something.

**Pax reviewed the planner on 2026-12-13 and listed seven defects in
its contract** — not in the arithmetic, which was right, but in what the
planner does when a fact is missing, a fact is unreadable, or two facts
disagree. The first two change behaviour; the other five change what a
caller is told.

**The two that change behaviour:**

* **An unknown weight is not zero.** A model whose weight the appliance
  does not report used to weigh 0.0, so it was free, and the plan
  happily loaded it beside a 48% model. An unknown footprint is not a
  free one — the planner refuses to size a plan that contains one, and
  names it.
* **A failed fact read fails the plan CLOSED.** It used to return empty
  facts, which read as "nothing is resident, nothing is active,
  nothing is reserved" — the most permissive reading there is, and the
  one that lets a plan through exactly when the mesh knows least.

**The five that change what the caller is told:** the physical free
percent is carried beside the arithmetic one; a blocker appears once;
"too big" is not "in the way"; the reason is an enum; and our own
reservation does not block us.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import capacity  # noqa: E402
import mesh as M  # noqa: E402

Q4 = "Qwen/Qwen4-35B-A3B"
Q36 = "Qwen/Qwen3.6-35B-A3B"


def _rows(resident=(), weights=None, unsized=()):
    weights = weights or {Q4: 48, Q36: 47}
    rows = {mid: {"model_id": mid,
                  "status": "running" if mid in resident else "downloaded",
                  "npu_usage": weights.get(mid, 0)}
            for mid in weights}
    for mid in unsized:
        rows[mid] = {"model_id": mid, "status": "downloaded"}
    return rows


# --- 1. an unknown weight is not zero --------------------------------------

def test_a_model_with_no_reported_weight_cannot_be_sized():
    """It used to weigh 0.0, so it was free."""
    rows = _rows(resident=[Q4], unsized=[Q36])
    p = capacity.plan("tiiny-a", [Q36], rows, headroom_pct=20)
    assert p.can_proceed is False
    assert p.sizing_complete is False
    assert p.unsized == [Q36]
    assert p.blocked and p.blocked[0]["reason"] == "unsized"
    assert Q36 in p.reason, "and it names the model it could not size"


def test_an_unknown_weight_is_not_treated_as_free():
    """The arithmetic must not silently skip the unsized model."""
    rows = _rows(resident=[Q4], unsized=[Q36])
    p = capacity.plan("tiiny-a", [Q36], rows, headroom_pct=20)
    assert p.evict == [], "it does not evict on the strength of a guess"
    assert p.weights_pct == 0.0, "and it does not report a size it does not have"


def test_an_unsized_RESIDENT_model_also_stops_the_plan():
    """We cannot know what stopping it would free, so we cannot size the
    pool with it in it."""
    rows = _rows(unsized=[Q4], weights={Q36: 47})
    rows[Q4] = {"model_id": Q4, "status": "running"}
    p = capacity.plan("tiiny-a", [Q36], rows, headroom_pct=20)
    assert p.can_proceed is False
    assert p.unsized == [Q4]


# --- 2. a failed fact read fails the plan closed --------------------------

def test_a_failed_fact_read_is_a_refusal_not_an_empty_room():
    """Empty facts read as 'nothing is resident, nothing is active'."""
    p = capacity.plan("tiiny-a", [Q36], _rows(), headroom_pct=20,
                      facts_error="the catalogue (connection refused)")
    assert p.can_proceed is False
    assert p.sizing_complete is False
    assert p.evict == []
    assert "could not be read" in p.reason


def test_the_facts_carry_the_failure_up():
    """The mesh has to record it, or the planner never hears."""
    src = (Path(__file__).resolve().parent / "mesh.py").read_text()
    assert 'errors.append("the occupant list")' in src
    assert 'errors.append("the reservation store")' in src
    assert 'errors.append("the catalogue' in src
    assert "facts_error=" in src


def test_a_failed_occupant_read_is_not_an_empty_occupant_list():
    """`None` is the absence of a fact; an empty set is a fact."""
    src = (Path(__file__).resolve().parent / "mesh.py").read_text()
    i = src.find("def _active_models")
    j = src.find("def _physical_free_pct")
    block = src[i:j]
    assert "return None" in block, "a failed read must not return an empty set"
    assert block.count("return None") >= 2


# --- 3. the physical free percent ------------------------------------------

def test_the_physical_free_percent_is_carried_beside_the_arithmetic_one():
    """Two different facts: what the arithmetic says will be free, and what
    the appliance says IS free. The caches live in the second one."""
    p = capacity.plan("tiiny-a", [Q36], _rows(), headroom_pct=20,
                      physical_free_pct=37.5)
    assert p.physical_free_pct == 37.5
    assert p.free_pct == 33.0, "the arithmetic one is a different number"
    assert p.as_dict()["physical_free_pct"] == 37.5


# --- 4. a blocker appears once ---------------------------------------------

def test_a_model_is_listed_as_a_blocker_only_once():
    """The eviction loop and the final sweep could both name it, and a list
    that says the same thing twice reads as two problems."""
    rows = _rows(resident=[Q4, "OTHER"], weights={Q4: 48, "OTHER": 30, Q36: 47})
    p = capacity.plan("tiiny-a", [Q36], rows, active={"OTHER"}, headroom_pct=20)
    models = [b["model"] for b in p.blocked]
    assert len(models) == len(set(models)), models


# --- 5. "too big" is not "in the way" ---------------------------------------

def test_a_model_too_big_for_the_pool_says_so():
    """A different refusal from 'something is in the way', and a different
    remedy: no amount of stopping anybody else will help."""
    rows = _rows(weights={Q36: 95})
    p = capacity.plan("tiiny-a", [Q36], rows, headroom_pct=20)
    assert p.can_proceed is False
    assert p.oversized == [Q36]
    assert p.blocked and p.blocked[0]["reason"] == "oversized"
    assert "does not fit on its own" in p.reason


# --- 6. the reason is an enum ----------------------------------------------

def test_every_blocker_carries_an_enum_reason():
    rows = _rows(resident=[Q4], unsized=[Q36])
    p = capacity.plan("tiiny-a", [Q36], rows, active={Q4}, headroom_pct=20)
    for entry in p.blocked:
        assert entry["reason"] in ("in_flight", "held_by_another_agent",
                                   "oversized", "unsized"), entry
        assert entry.get("detail"), "and the human text sits beside it"


# --- 7. our own reservation does not block us ------------------------------

def _mesh(tmp_path):
    m = M.Mesh.__new__(M.Mesh)
    import json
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
    return m, t


def test_our_own_reservation_does_not_block_us(tmp_path, monkeypatch):
    """A reservation names a BOX, so a box held by somebody else covers
    every model on it. A box held by US is ours to use - and a request
    that holds the box would otherwise refuse to evict its own model."""
    import reservations
    m, t = _mesh(tmp_path)
    m.agent = "me"
    monkeypatch.setattr(reservations, "for_device",
                        lambda device: {"device": device, "owner": "me"})
    monkeypatch.setattr(M, "catalogue", lambda target: {
        "models": [{"model_id": Q4, "status": "running", "npu_usage": 48}]})
    assert m._reserved_models(t) == set()


def test_another_agents_reservation_still_blocks(tmp_path, monkeypatch):
    import reservations
    m, t = _mesh(tmp_path)
    m.agent = "me"
    monkeypatch.setattr(reservations, "for_device",
                        lambda device: {"device": device, "owner": "somebody-else"})
    monkeypatch.setattr(M, "catalogue", lambda target: {
        "models": [{"model_id": Q4, "status": "running", "npu_usage": 48}]})
    assert m._reserved_models(t) == {Q4}


def test_a_failed_reservation_read_is_none_not_empty(tmp_path, monkeypatch):
    """Not the same as 'nothing is reserved'."""
    import reservations

    def boom(device):
        raise RuntimeError("the store is not readable")

    m, t = _mesh(tmp_path)
    monkeypatch.setattr(reservations, "for_device", boom)
    assert m._reserved_models(t) is None
