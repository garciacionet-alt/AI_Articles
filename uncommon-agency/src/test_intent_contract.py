"""The intent contract: a guess may be moved, a pin may not.

Pax's shape, and the author's approval: **Hermes delegation only, into the
beta if proof passes.**

The rules under test:

- **A pin stays exact.** A caller naming a box and a model gets that
  box or a refusal - never another box, never another model.
- **An intent from an identity without the `schedule` scope is
  ignored**, the request is treated as the hard pin it appears to be,
  and the ignoring is logged. **An intent is only a claim.**
- **The mesh never substitutes outside the equivalence set** and never
  falls to cloud for an intent request.
- **A candidate held by another's reservation is SKIPPED**, not a
  refusal of the whole request - the point of a set is that there is
  somewhere else to go.
- **`min_context` is a hard eligibility filter**, so a child that has
  outgrown a model is placed where it fits or refused BEFORE it starts.
- **A resident model beats a load**, because on this estate a load is a
  swap that costs somebody else's cache.
- **The route records what was requested and what served.**
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import mesh as M  # noqa: E402
import intent as I  # noqa: E402

Q4 = "Qwen/Qwen4-35B-A3B"
Q36 = "Qwen/Qwen3.6-35B-A3B"


# --- the header itself ------------------------------------------------------

def test_a_well_formed_intent_parses():
    raw = json.dumps({"v": 1, "class": "code",
                      "candidates": [{"target": "tiiny-a", "model": Q4},
                                      {"target": "tiiny-b", "model": Q36}],
                      "min_context": 32768})
    parsed, reason = I.parse_intent(raw)
    assert parsed is not None, reason
    assert parsed["class"] == "code"
    assert parsed["v"] == 1
    assert len(parsed["candidates"]) == 2
    assert parsed["min_context"] == 32768


def test_a_malformed_intent_is_refused_with_a_reason():
    """Every malformed shape says WHY, so a log line is useful."""
    for raw, why in (
        ("not json at all", "JSON"),
        (json.dumps({"class": "code", "candidates": []}), "version"),
        (json.dumps({"v": 1, "candidates": []}), "class"),
        (json.dumps({"v": 1, "class": "code"}), "candidates"),
        (json.dumps({"v": 1, "class": "code", "candidates": []}), "candidates"),
        (json.dumps({"v": 1, "class": "code",
                     "candidates": [{"target": "tiiny-a"}]}), "model"),
        (json.dumps({"v": 1, "class": "code",
                     "candidates": [{"model": Q4}]}), "target"),
        (json.dumps({"v": 1, "class": "code",
                     "candidates": [{"target": "t", "model": Q4}],
                     "min_context": "lots"}), "min_context"),
    ):
        parsed, reason = I.parse_intent(raw)
        assert parsed is None, "this should not have parsed: %s" % raw
        assert why.lower() in reason.lower(), \
            "the reason %r does not mention %r" % (reason, why)


def test_an_unknown_intent_version_is_not_guessed_at():
    """A newer caller cannot change the meaning of an older mesh."""
    parsed, reason = I.parse_intent(json.dumps(
        {"v": 99, "class": "code", "candidates": [{"target": "t", "model": Q4}]}))
    assert parsed is None
    assert "version" in reason.lower()


def test_a_pin_is_a_box_and_a_model():
    """**The separator is not the test.** A model id has a slash of its own."""
    known = {"tiiny-a", "tiiny-b"}
    assert I.describes_intent("tiiny-a/%s" % Q4, known) is True
    assert I.describes_intent(Q4, known) is False
    # a bare model id that happens to spell a target's name is still not a pin
    assert I.describes_intent("mock-primary", known) is False
    # and with no target list, nothing can be a pin
    assert I.describes_intent("tiiny-a/%s" % Q4) is False


# --- the mesh's placement ---------------------------------------------------

def _mesh(tmp_path, monkeypatch, resident=(), reserved=(), rows=None):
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
    for t in (ant, octo):
        m.targets.append(t)
        m.by_id[t.id] = t
    m._reserved_target_ids = lambda: set(reserved)

    catalogue_rows = rows if rows is not None else [
        {"target": "tiiny-a", "model_id": Q4, "target_model_id": Q4,
         "status": "running", "context_window": 262144},
        {"target": "tiiny-b", "model_id": Q36, "target_model_id": Q36,
         "status": "running", "context_window": 262144},
    ]
    monkeypatch.setattr(M.Mesh, "catalogue", lambda self: catalogue_rows)
    return m, ant, octo


def _intent(candidates, cls="code", min_context=None):
    doc = {"v": 1, "class": cls, "candidates": candidates}
    if min_context is not None:
        doc["min_context"] = min_context
    return I.parse_intent(json.dumps(doc))[0]


def test_an_intent_places_against_its_equivalence_set(tmp_path, monkeypatch):
    m, ant, octo = _mesh(tmp_path, monkeypatch)
    intent = _intent([{"target": "tiiny-a", "model": Q4},
                       {"target": "tiiny-b", "model": Q36}])
    cands, why = m._intent_candidates(intent)
    assert why == ""
    assert [c[0].id for c in cands] == ["tiiny-a", "tiiny-b"]


def test_the_mesh_never_substitutes_outside_the_set(tmp_path, monkeypatch):
    """A candidate that cannot be honoured is a refusal, not a substitute."""
    m, ant, octo = _mesh(tmp_path, monkeypatch)
    # the set names one box, and that box does not exist
    intent = _intent([{"target": "tiiny-nope", "model": Q4}])
    cands, why = m._intent_candidates(intent)
    assert cands == []
    assert "tiiny-nope" in why
    # and the request itself refuses, naming the reason
    out = m.chat(Q4, {"messages": []}, intent=intent)
    assert out.get("ok") is not True
    assert out.get("status") == 409
    assert "tiiny-nope" in (out.get("detail") or "")


def test_a_reserved_candidate_is_skipped_not_refused(tmp_path, monkeypatch):
    """The point of a set is that there is somewhere else to go."""
    m, ant, octo = _mesh(tmp_path, monkeypatch, reserved=["tiiny-a"])
    intent = _intent([{"target": "tiiny-a", "model": Q4},
                       {"target": "tiiny-b", "model": Q36}])
    cands, why = m._intent_candidates(intent)
    assert [c[0].id for c in cands] == ["tiiny-b"], why


def test_min_context_is_a_hard_filter(tmp_path, monkeypatch):
    """A child that outgrows a model is placed where it fits, or refused."""
    rows = [
        {"target": "tiiny-a", "model_id": Q4, "target_model_id": Q4,
         "status": "running", "context_window": 32768},
        {"target": "tiiny-b", "model_id": Q36, "target_model_id": Q36,
         "status": "running", "context_window": 262144},
    ]
    m, ant, octo = _mesh(tmp_path, monkeypatch, rows=rows)
    intent = _intent([{"target": "tiiny-a", "model": Q4},
                       {"target": "tiiny-b", "model": Q36}],
                      min_context=131072)
    cands, why = m._intent_candidates(intent)
    assert [c[0].id for c in cands] == ["tiiny-b"], why
    assert "131072" in why


def test_a_resident_model_beats_a_load(tmp_path, monkeypatch):
    """A load is a swap, and a swap costs somebody else's cache."""
    rows = [
        {"target": "tiiny-a", "model_id": Q4, "target_model_id": Q4,
         "status": "downloaded", "context_window": 262144},
        {"target": "tiiny-b", "model_id": Q36, "target_model_id": Q36,
         "status": "running", "context_window": 262144},
    ]
    m, ant, octo = _mesh(tmp_path, monkeypatch, rows=rows)
    # the caller listed ant first, but octo already holds its model
    intent = _intent([{"target": "tiiny-a", "model": Q4},
                       {"target": "tiiny-b", "model": Q36}])
    cands, why = m._intent_candidates(intent)
    # **Both stay eligible** - the set is the permission, and neither is
    # excluded - but the resident one is tried first.
    assert [c[0].id for c in cands] == ["tiiny-b", "tiiny-a"], why


# --- the gateway's trust ----------------------------------------------------

def _handler(headers):
    class _H:
        def __init__(self):
            self.headers = headers
    return _H()


def test_an_intent_from_an_unscoped_identity_is_ignored_and_logged(tmp_path, monkeypatch):
    """**An intent is only a claim.** Without the scope it is nothing."""
    import gateway

    monkeypatch.setattr(gateway.agent_registry, "check_scope",
                        lambda agent, scope: False)
    logged = []
    monkeypatch.setattr(gateway, "_log_ignored_intent",
                        lambda agent, reason: logged.append((agent, reason)))
    handler = _handler({I.INTENT_HEADER: json.dumps(
        {"v": 1, "class": "code",
         "candidates": [{"target": "tiiny-a", "model": Q4}]})})
    assert gateway._intent_for(handler, "agent:mrpeabody", None) is None
    assert logged, "an ignored intent has to be logged"
    assert "schedule" in logged[0][1]


def test_an_intent_from_a_schedule_scoped_identity_is_honoured(tmp_path, monkeypatch):
    import gateway

    monkeypatch.setattr(gateway.agent_registry, "check_scope",
                        lambda agent, scope: scope == "schedule")
    handler = _handler({I.INTENT_HEADER: json.dumps(
        {"v": 1, "class": "code",
         "candidates": [{"target": "tiiny-a", "model": Q4},
                         {"target": "tiiny-b", "model": Q36}]})})
    parsed = gateway._intent_for(handler, "agent:mrpeabody", None)
    assert parsed is not None
    assert parsed["class"] == "code"
    assert len(parsed["candidates"]) == 2


def test_a_malformed_intent_is_ignored_even_from_a_scoped_identity(tmp_path, monkeypatch):
    import gateway

    monkeypatch.setattr(gateway.agent_registry, "check_scope",
                        lambda agent, scope: True)
    logged = []
    monkeypatch.setattr(gateway, "_log_ignored_intent",
                        lambda agent, reason: logged.append((agent, reason)))
    handler = _handler({I.INTENT_HEADER: "{not json"})
    assert gateway._intent_for(handler, "agent:mrpeabody", None) is None
    assert logged


def test_no_intent_header_means_no_intent(tmp_path, monkeypatch):
    import gateway

    assert gateway._intent_for(_handler({}), "agent:mrpeabody", None) is None


def test_an_intent_in_the_body_is_honoured(tmp_path, monkeypatch):
    """**The header cannot travel through a Hermes route.**

    The custom-provider fields are a whitelist and `extra_headers` is
    not on it, so a delegated route's header is dropped before the
    request is built. `extra_body` is on it, and it reaches the body
    the gateway already reads - so the intent travels there, and the
    gateway trusts both identically.
    """
    import gateway

    monkeypatch.setattr(gateway.agent_registry, "check_scope",
                        lambda agent, scope: scope == "schedule")
    body = {"ua_intent": {"v": 1, "class": "code",
                           "candidates": [{"target": "tiiny-a", "model": Q4}]}}
    parsed = gateway._intent_for(_handler({}), "hermes-delegation", None, body)
    assert parsed is not None
    assert parsed["class"] == "code"


def test_an_intent_in_the_body_from_an_unscoped_identity_is_ignored(tmp_path, monkeypatch):
    import gateway

    monkeypatch.setattr(gateway.agent_registry, "check_scope",
                        lambda agent, scope: False)
    logged = []
    monkeypatch.setattr(gateway, "_log_ignored_intent",
                        lambda agent, reason: logged.append((agent, reason)))
    body = {"ua_intent": {"v": 1, "class": "code",
                           "candidates": [{"target": "tiiny-a", "model": Q4}]}}
    assert gateway._intent_for(_handler({}), "agent:mrpeabody", None, body) is None
    assert logged
