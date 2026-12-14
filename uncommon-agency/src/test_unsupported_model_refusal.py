#!/usr/bin/env python3
"""An appliance that cannot run a model must be refused BEFORE the download.

**The situation (2026-12-12).** tiiny-b came back from its OS upgrade
with a newer operating system in the appliance store but an older one on
the box. The model catalogue is the same on both - Qwen4 and Inkling can
be DOWNLOADED to octo - but octo cannot RUN them. A download is 48 GB and
the model still will not serve.

The failure that must never happen: the mesh downloads 48 GB to a box that
cannot run it, and then the box answers with its own generic 404
("... is not loaded"), and the agent reads that as "the model is not
loaded yet" and tries again.

**What is defended here:**

1. **The refusal comes before the download.** The mesh knows a box's
   operating system cannot run a model, and says so in its own words.
2. **The error is honest and actionable.** It names the model, the box,
   the reason, and - the part that matters - the boxes that CAN run it.
   "is not loaded" is true and useless.

Both were live bugs. The first one shipped as a download. The second one
shipped as a swallowed refusal: `borrow()` refuses with
``needed=False, ok=False``, and the caller only looked inside
``if b.get("needed")`` - so the refusal fell on the floor and the request
went to the appliance anyway.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mesh as M  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_claims(tmp_path, monkeypatch):
    """Isolate claims dir to prevent interference from live claims or other tests."""
    c_dir = tmp_path / "claims"
    c_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(M, "_claims_dir", lambda: c_dir)


UNSUPPORTED = ["Qwen/Qwen4-35B-A3B", "thinkingmachines/Inkling-2-Mini"]


def _target(tid="tiiny-b", kind="tiiny", unsupported=None, base="http://198.51.100.192"):
    return M.Target(id=tid, kind=kind, base_url=base,
                    unsupported_models=list(unsupported or []))


class _FakeMesh(M.Mesh):
    """A mesh with no appliances on the network.

    The tests here are about the DECISION, not about the network: which
    targets does the mesh consider, and what does it say when it refuses.
    """

    def __init__(self, targets, running=None, downloaded=None):
        self.targets = list(targets)
        self.by_id = {t.id: t for t in self.targets}
        self.defaults = {}
        self.policy = {}
        self.disabled_targets = set()
        self.agent = ""
        self.failed_starts = {}
        self._leases = {}
        self._default_lease = 300
        self._running = dict(running or {})
        self._downloaded = set(downloaded or [])
        self.borrowed: list[tuple] = []

    def catalogue(self, full=False):
        rows = []
        for t in self.targets:
            for mid in sorted(self._running.get(t.id, set()) | self._downloaded):
                rows.append({"target": t.id, "model_id": mid,
                             "status": "running" if mid in self._running.get(t.id, set())
                                       else "downloaded",
                             "routable": True, "npu_usage": 48,
                             "mesh_id": f"{t.id}/{mid}", "target_model_id": mid})
        return rows

    def borrow(self, target, model):
        self.borrowed.append((target.id, model))
        if target.unsupported_models and model in target.unsupported_models:
            return {"needed": False, "was_resident": [], "ok": False,
                    "error": f"{model} cannot run on {target.id}: the target's OS does not support it"}
        return {"needed": False, "was_resident": [], "ok": True}

    def _may_use(self, target_id):
        return True

    def _inflight_acquire(self, target, model):
        return True, 1

    def _inflight_release(self, target, model):
        pass


# --- the refusal comes before the download ------------------------------------

def test_an_explicitly_named_box_that_cannot_run_the_model_is_refused():
    mesh = _FakeMesh([_target("tiiny-oct", unsupported=UNSUPPORTED)])
    result = mesh.chat("tiiny-oct/Qwen/Qwen4-35B-A3B", {"model": "tiiny-oct/Qwen/Qwen4-35B-A3B"})
    assert result["ok"] is False
    assert "cannot run on tiiny-oct" in result["error"]
    assert "operating system" in result["error"]


def test_the_refusal_names_the_box_that_can_run_it():
    """The actionable half. An agent that asked for octo needs to know that
    ant has the model, without having to go and look."""
    mesh = _FakeMesh([_target("tiiny-oct", unsupported=UNSUPPORTED),
                      _target("tiiny-a", unsupported=[])])
    result = mesh.chat("tiiny-oct/Qwen/Qwen4-35B-A3B", {"model": "x"})
    assert "tiiny-a" in result["detail"], result["detail"]
    assert "it can run on: tiiny-a" in result["detail"]


def test_the_refusal_happens_before_anything_is_borrowed():
    """The whole point: no download, no load, no 48 GB."""
    mesh = _FakeMesh([_target("tiiny-oct", unsupported=UNSUPPORTED)])
    mesh.chat("tiiny-oct/Qwen/Qwen4-35B-A3B", {"model": "x"})
    assert mesh.borrowed == [], "the mesh tried to load a model the box cannot run"


def test_the_error_is_not_the_appliances_generic_404():
    """The bug this defends: the mesh knew the answer and passed on the
    appliance's instead."""
    mesh = _FakeMesh([_target("tiiny-oct", unsupported=UNSUPPORTED)])
    result = mesh.chat("tiiny-oct/Qwen/Qwen4-35B-A3B", {"model": "x"})
    blob = str(result)
    assert "is not loaded" not in blob, blob


# --- the refusal must not be swallowed ----------------------------------------

def test_a_refused_borrow_is_reported_not_forwarded(monkeypatch):
    """`borrow` refuses with needed=False AND ok=False. The caller used to
    look only inside `if b.get("needed")`, so the refusal was dropped and
    the request went to the appliance anyway."""
    mesh = _FakeMesh([_target("tiiny-a", unsupported=[])],
                     running={"tiiny-a": {"Qwen/Qwen3.6-35B-A3B"}})
    calls = []

    def fake_borrow(target, model):
        calls.append((target.id, model))
        return {"needed": False, "was_resident": [], "ok": False,
                "error": f"{model} is not in this device's store"}

    monkeypatch.setattr(mesh, "borrow", fake_borrow)
    result = mesh.chat("Qwen/Qwen3.6-35B-A3B", {"model": "Qwen/Qwen3.6-35B-A3B"})
    assert calls, "the mesh never asked to load the model"
    assert result["ok"] is False
    assert "not in this device's store" in str(result.get("detail", "")), result


def test_a_successful_borrow_still_serves():
    """The fix must not break the ordinary path."""
    mesh = _FakeMesh([_target("tiiny-a", unsupported=[])],
                     running={"tiiny-a": {"Qwen/Qwen3.6-35B-A3B"}})

    def fake_request(url, key=None, method="GET", body=None, timeout=60, **kw):
        # the mesh calls the module-level _request and expects (status, resp, headers)
        return (200, {"choices": [{"message": {"content": "OK"}}]}, {})

    monkey = M._request
    try:
        M._request = fake_request
        result = mesh.chat("Qwen/Qwen3.6-35B-A3B", {"model": "Qwen/Qwen3.6-35B-A3B"})
    finally:
        M._request = monkey
    assert result.get("ok") is True, result


# --- the catalogue tells the truth --------------------------------------------

def test_an_unsupported_model_is_not_routable():
    mesh = _FakeMesh([_target("tiiny-oct", unsupported=UNSUPPORTED)],
                     downloaded={"Qwen/Qwen4-35B-A3B"})
    rows = [r for r in mesh.catalogue() if r["model_id"] == "Qwen/Qwen4-35B-A3B"]
    assert rows, "the model should still appear in the catalogue"
    # it is on disk and the appliance says it can be downloaded, but this
    # box cannot run it - so the mesh must not offer it
    assert mesh.candidates_for("Qwen/Qwen4-35B-A3B") == []


def test_a_model_the_box_can_run_is_still_offered():
    mesh = _FakeMesh([_target("tiiny-a", unsupported=[])],
                     downloaded={"Qwen/Qwen3.6-35B-A3B"})
    cands = mesh.candidates_for("Qwen/Qwen3.6-35B-A3B")
    assert [c[0].id for c in cands] == ["tiiny-a"]
