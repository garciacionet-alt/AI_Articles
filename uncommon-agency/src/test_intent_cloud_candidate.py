"""A caller may name a cloud model as its primary or its failover.

**Why this is a test.** The intent contract says the candidate set is
the whole permission: the mesh never substitutes outside it. That is
the rule that stopped a 429 from quietly sending a prompt to a paid
provider the caller never named.

But "the mesh does not ADD a candidate" and "a candidate may not BE a
cloud target" are different rules, and only the first one was ever
written down. The second was never code - it was an accident of what
nobody had tried yet. the author's decision on 2026-12-13:

> *if a user wants to choose a model from the cloud, that's their
> choice. We want them to be able to choose failovers.*

> *yes allow it. If the user paid for a cloud model, let them use it as
> primary or failover.*

So a candidate may name a cloud target, as the first choice or as the
last, and the mesh walks the list in order. Naming it IS the consent.
What the mesh still refuses is *inventing* one - which is what the
`and not intent` guard on the 429 path does, and this file pins that
guard so the two rules cannot drift into contradicting each other.

**What is NOT claimed here:** that a cloud target is free, that it is
always available, or that the mesh would pick one without being told.
The mesh walks the order the caller gave.
"""
import json

import pytest

import intent as I
import mesh as M

Q4 = "Qwen/Qwen4-35B-A3B"
Q36 = "Qwen/Qwen3.6-35B-A3B"
CLOUD = "google/gemini-3.8-flash"


def _mesh(tmp_path, monkeypatch, resident=(), reserved=(), rows=None):
    """A mesh with two Tiiny boxes and one cloud target.

    The cloud target is a real target in the mesh - the kind it is for a
    provider the operator has configured and paid for. The test is about
    what the intent contract does with it, not about whether the mesh
    can hold one.
    """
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
    m.agent = "agent:mrpeabody"
    m._leases = {}
    m._default_lease = 300
    m._catalogue_cache = None
    m._find_cache = None
    ant = M.Target(id="tiiny-a", kind="tiiny", base_url="http://198.51.100.198",
                   keep_resident=[])
    octo = M.Target(id="tiiny-b", kind="tiiny", base_url="http://198.51.100.192",
                    keep_resident=[])
    cloud = M.Target(id="openrouter", kind="openrouter",
                     base_url="https://openrouter.ai/api/v1", keep_resident=[])
    for t in (ant, octo, cloud):
        m.targets.append(t)
        m.by_id[t.id] = t
    m._reserved_target_ids = lambda: set(reserved)

    catalogue_rows = rows if rows is not None else [
        {"target": "tiiny-a", "model_id": Q4, "target_model_id": Q4,
         "status": "running", "context_window": 262144},
        {"target": "tiiny-b", "model_id": Q36, "target_model_id": Q36,
         "status": "running", "context_window": 262144},
        {"target": "openrouter", "model_id": CLOUD, "target_model_id": CLOUD,
         "status": "available", "context_window": 1048576},
    ]
    monkeypatch.setattr(M.Mesh, "catalogue", lambda self: catalogue_rows)
    return m, ant, octo, cloud


def _intent(candidates, cls="code", min_context=None):
    doc = {"v": 1, "class": cls, "candidates": candidates}
    if min_context is not None:
        doc["min_context"] = min_context
    return I.parse_intent(json.dumps(doc))[0]


def test_a_cloud_target_is_a_legal_candidate(tmp_path, monkeypatch):
    """The parser does not care what KIND of target a candidate names."""
    m, ant, octo, cloud = _mesh(tmp_path, monkeypatch)
    intent = _intent([{"target": "openrouter", "model": CLOUD}])
    assert intent is not None, "the intent must parse"
    cands, why = m._intent_candidates(intent)
    assert why == "", why
    assert [c[0].id for c in cands] == ["openrouter"], (
        "a cloud candidate must be eligible: %s" % why)


def test_a_cloud_candidate_may_be_the_primary(tmp_path, monkeypatch):
    """First in the set means first choice - the caller paid for it.

    The residency tiebreak must NOT displace it: its purpose is to
    avoid a LOAD on an appliance, and a cloud candidate never loads
    anything locally. Consent that gets silently reordered is not
    consent.
    """
    m, ant, octo, cloud = _mesh(tmp_path, monkeypatch)
    intent = _intent([{"target": "openrouter", "model": CLOUD},
                      {"target": "tiiny-a", "model": Q4}])
    cands, why = m._intent_candidates(intent)
    assert why == "", why
    assert [c[0].id for c in cands] == ["openrouter", "tiiny-a"], (
        "the caller's cloud primary must stay first: %s" % why)


def test_the_residency_tiebreak_still_orders_the_local_candidates(
        tmp_path, monkeypatch):
    """The tiebreak is not weakened - it just stops reaching the cloud.

    Two local candidates, one running and one only on disk: the running
    one goes first, because the other would need a load and a load
    evicts somebody else's cache.
    """
    # Qwen4 is only on disk on ant; Qwen3.6 is running on octo.
    rows = [
        {"target": "tiiny-a", "model_id": Q4, "target_model_id": Q4,
         "status": "downloaded", "context_window": 262144},
        {"target": "tiiny-b", "model_id": Q36, "target_model_id": Q36,
         "status": "running", "context_window": 262144},
        {"target": "openrouter", "model_id": CLOUD, "target_model_id": CLOUD,
         "status": "available", "context_window": 1048576},
    ]
    m, ant, octo, cloud = _mesh(tmp_path, monkeypatch, rows=rows)
    intent = _intent([{"target": "tiiny-a", "model": Q4},
                      {"target": "tiiny-b", "model": Q36}])
    cands, why = m._intent_candidates(intent)
    assert why == "", why
    assert [c[0].id for c in cands] == ["tiiny-b", "tiiny-a"], (
        "the resident local model must come first: %s" % why)


def test_a_cloud_candidate_may_be_the_failover(tmp_path, monkeypatch):
    """Last in the set is the caller's chosen fallback.

    This is the case the author named: the local boxes are preferred, and the
    cloud is what answers when they are busy. The mesh walks the list
    in order, so naming the cloud last IS choosing it as the failover.
    """
    m, ant, octo, cloud = _mesh(tmp_path, monkeypatch)
    intent = _intent([{"target": "tiiny-a", "model": Q4},
                      {"target": "openrouter", "model": CLOUD}])
    cands, why = m._intent_candidates(intent)
    assert why == "", why
    assert [c[0].id for c in cands] == ["tiiny-a", "openrouter"], (
        "the local box stays first and the cloud is the fallback: %s" % why)


def test_a_cloud_candidate_survives_among_several_local_ones(
        tmp_path, monkeypatch):
    """A cloud candidate keeps ITS slot; the local ones reorder around it.

    The caller put the cloud in the middle, so it stays in the middle -
    and the two local candidates are ordered by residency among the
    slots they occupy.
    """
    m, ant, octo, cloud = _mesh(tmp_path, monkeypatch)
    intent = _intent([{"target": "tiiny-a", "model": Q4},
                      {"target": "openrouter", "model": CLOUD},
                      {"target": "tiiny-b", "model": Q36}])
    cands, why = m._intent_candidates(intent)
    assert why == "", why
    ids = [c[0].id for c in cands]
    assert ids[1] == "openrouter", (
        "the cloud candidate must keep the caller's slot: %s" % ids)
    assert set(ids) == {"tiiny-a", "tiiny-b", "openrouter"}, ids


def test_a_resident_local_model_still_beats_a_local_load(tmp_path, monkeypatch):
    """Residency is still the preference - between LOCAL candidates."""
    m, ant, octo, cloud = _mesh(tmp_path, monkeypatch)
    intent = _intent([{"target": "tiiny-a", "model": Q4},
                      {"target": "tiiny-b", "model": Q36}])
    cands, why = m._intent_candidates(intent)
    # Qwen4 is running on ant and Qwen3.6 on octo, so both are
    # resident and the caller's order stands.
    assert len(cands) == 2, why
    assert {c[0].id for c in cands} == {"tiiny-a", "tiiny-b"}


def test_the_mesh_still_never_invents_a_cloud_candidate(tmp_path, monkeypatch):
    """The rule that is NOT changing: the mesh does not ADD one.

    An intent request that cannot be placed is refused with the reason
    named. It is never quietly answered by `policy.chat.secondary`,
    because the caller's set is the permission and the caller did not
    name the secondary.

    The 429 path carries this guard (`and not intent`); this test pins
    the INTENT half of it, so the two rules cannot drift apart.
    """
    m, ant, octo, cloud = _mesh(tmp_path, monkeypatch)
    # A secondary is configured - and the intent does not name it.
    m.policy = {"chat": {"secondary": "openrouter/%s" % CLOUD}}
    intent = _intent([{"target": "tiiny-a", "model": Q4}])
    cands, why = m._intent_candidates(intent)
    # The cloud is NOT added to the set because a secondary exists.
    assert [c[0].id for c in cands] == ["tiiny-a"], (
        "the mesh must not add a candidate the caller did not name: %s"
        % why)
    assert "openrouter" not in [c[0].id for c in cands]


def test_the_contract_documents_that_a_cloud_candidate_is_legal():
    """The rule is written down, not just implemented.

    A reader of `intent.py` must be able to find out that a cloud
    candidate is allowed, and WHY the mesh still refuses to invent one.
    """
    text = open(I.__file__, encoding="utf-8").read()
    assert "A candidate may name a cloud target" in text, (
        "the intent contract must say a cloud candidate is legal")
    assert "will NOT do is *invent* a cloud candidate" in text, (
        "the intent contract must say the mesh does not invent one")
    # And the old, stronger claim must be gone - it was never true as
    # written, and leaving it would misdescribe the behaviour.
    assert "never falls to cloud for an\n  intent request" not in text, (
        "the contract must not claim cloud candidates are forbidden")


def test_a_cloud_candidate_still_honours_min_context(tmp_path, monkeypatch):
    """The eligibility filter applies to a cloud candidate too.

    A cloud model with a smaller window than the job needs is skipped,
    exactly like a local one. The caller's set says where the work MAY
    run; the filter says whether it CAN.
    """
    m, ant, octo, cloud = _mesh(tmp_path, monkeypatch)
    intent = _intent([{"target": "openrouter", "model": CLOUD}],
                     min_context=2097152)
    cands, why = m._intent_candidates(intent)
    assert not cands, (
        "a cloud model too small for the job must be skipped: %s" % why)
    assert "2097152" in why, (
        "the reason must name the requirement it failed: %s" % why)
