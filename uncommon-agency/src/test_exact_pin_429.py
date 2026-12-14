"""An exact pin must not fail over to a cloud model.

Pax's finding: in the deployed `mesh.py`, an upstream **429** re-sends
the request to `policy.chat.secondary` regardless of how the caller
named the model - and both live configs name
`openrouter/google/gemini-3.8-flash` as the secondary. So a hard pin
`tiiny-a/Qwen/Qwen4-35B-A3B` that got a 429 was silently served by a
cloud model, and "never silently moved or substituted" was not true.

**A capability or default request may still use the configured
secondary** - that is policy the operator chose, and it is a different
model doing different work, which the caller can see in the route. **A
pin is the caller naming a box AND a model**, and failing that over
would answer the request with a different model on a different machine
without the caller ever knowing: the pin would be a suggestion.

So: a pin that cannot be served is refused with the upstream's own 429.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mesh as M  # noqa: E402

Q4 = "Qwen/Qwen4-35B-A3B"
SECONDARY = "openrouter/google/gemini-3.8-flash"


def _mesh(tmp_path):
    """A Mesh with one appliance and a configured cloud secondary."""
    m = M.Mesh.__new__(M.Mesh)
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"targets": {}}, indent=2))
    m.config_path = str(p)
    m.raw = json.loads(p.read_text())
    m.targets = []
    m.by_id = {}
    m.policy = {"chat": {"primary": "tiiny-a/%s" % Q4,
                         "secondary": SECONDARY}}
    m.defaults = {}
    m.disabled_targets = set()
    m.agent = ""
    m._leases = {}
    m._default_lease = 300
    m._catalogue_cache = None
    m._find_cache = None
    ant = M.Target(id="tiiny-a", kind="tiiny", base_url="http://198.51.100.198",
                   keep_resident=[])
    m.targets.append(ant)
    m.by_id[ant.id] = ant
    # **The secondary has to be a REAL target.** Without one,
    # `_resolve_entry` returns None and the failover path never runs -
    # which is exactly how a vacuous test for this bug would look.
    cloud = M.Target(id="openrouter", kind="openai",
                     base_url="https://openrouter.ai/api/v1", keep_resident=[])
    m.targets.append(cloud)
    m.by_id[cloud.id] = cloud
    m._target_is_available = lambda tid: True
    m._reserved_targets = lambda: set()
    return m, ant


def _pin_is_429(monkeypatch, m):
    """Every upstream call answers 429, and the secondary is counted."""
    calls = []

    def _fake_request(url, *a, **k):
        calls.append(str(url))
        return (429, {"error": {"message": "rate limited"}}, {})

    monkeypatch.setattr(M, "_request", _fake_request)
    monkeypatch.setattr(M, "catalogue", lambda target, **kw: {
        "ok": True, "target": target.id,
        "models": [{"model_id": Q4, "status": "running", "npu_usage": 48}]})
    monkeypatch.setattr(M.Mesh, "_model_footprint",
                        lambda self, target, model: 48.0)
    monkeypatch.setattr(M.Mesh, "_npu_status", lambda self, target: {
        "status": "ready", "reason": None, "failure": None})
    monkeypatch.setattr(M.Mesh, "wait_resident",
                        lambda self, target_id, model, wait_s=90: "running")
    return calls


def test_a_pinned_request_that_gets_a_429_is_NOT_served_by_the_secondary(
        tmp_path, monkeypatch):
    """The pin's own 429 comes back to the caller. The cloud is not called."""
    m, ant = _mesh(tmp_path)
    calls = _pin_is_429(monkeypatch, m)
    monkeypatch.setattr(M, "_claims_dir", lambda: tmp_path / "claims")

    out = m.chat("tiiny-a/%s" % Q4, {"messages": [{"role": "user", "content": "hi"}]})

    assert out.get("ok") is not True
    assert out.get("status") == 429, "the upstream's own 429 comes back: %s" % out
    cloud = [c for c in calls if "openrouter" in c or "google" in c]
    assert not cloud, "the secondary was called for a pinned request: %s" % cloud


def test_an_unqualified_request_may_still_use_the_secondary(tmp_path, monkeypatch):
    """The operator's policy still works - and the cloud IS called.

    **Assert the secondary was actually called.** With every upstream
    answering 429, an assertion that "something was called" passes even
    if only the appliance was tried - so the operator-policy half was
    assumed rather than proven. An `openrouter` URL in the recorded
    calls is the proof.
    """
    m, ant = _mesh(tmp_path)
    calls = _pin_is_429(monkeypatch, m)
    monkeypatch.setattr(M, "_claims_dir", lambda: tmp_path / "claims")

    out = m.chat(Q4, {"messages": [{"role": "user", "content": "hi"}]})

    # **The cloud was called.** This is the assertion that was missing.
    cloud = [c for c in calls if "openrouter" in c or "google" in c]
    assert cloud, "the secondary was never called for an unqualified request: %s" % calls

    # and the result carries the route, so the caller can see the model
    # that answered was not the one it asked for
    payload = out.get("payload") or {}
    route = payload.get("mesh_route") if isinstance(payload, dict) else None
    assert out.get("ok") is not True or route, \
        "a failover that succeeded says so in the route: %s" % json.dumps(out)[:300]


def test_a_pinned_request_is_not_moved_to_another_box_on_a_429(tmp_path, monkeypatch):
    """And it is not moved to a second appliance either."""
    m, ant = _mesh(tmp_path)
    calls = _pin_is_429(monkeypatch, m)
    monkeypatch.setattr(M, "_claims_dir", lambda: tmp_path / "claims")
    m.policy = {"chat": {"primary": "tiiny-a/%s" % Q4, "secondary": SECONDARY}}
    m.defaults = {"chat": "tiiny-a/%s" % Q4}

    out = m.chat("tiiny-a/%s" % Q4, {"messages": [{"role": "user", "content": "hi"}]})
    assert out.get("status") == 429
    boxes = {c for c in calls if "192.168" in c}
    assert len(boxes) <= 1, "a pin tried more than one box: %s" % boxes
