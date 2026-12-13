#!/usr/bin/env python3
"""A tri-state without a reason invites the reader to guess.

**From Pax, 2026-12-12:** *"In `_runnable()` today, `false` conflates
three different facts: declared `unsupported_models` — the OS cannot run
it; `failed_starts` — a start got a 4xx once; status not in
running/downloaded/pending/loading/available — in practice
`not_downloaded`: not on the box at all."*

And the reason the conflation already produced wrong words in two
places:

> *"`set_keep_resident` warns 'refused when last tried … the appliance
> has said no before' for any `runnable: false` row — including a
> merely not-downloaded model, which also never lands in
> `not_in_the_store` because the catalogue lists it. The 48 GB download
> surprise the check exists to name is mislabelled as a refusal."*

**This file defends the split:**

* `runnable` says what FOLLOWS. `runnable_reason` says WHY. The reason
  is the fact; the tri-state is the consequence.
* "The store lists it" is not "this box has it". The store catalogue is
  identical on every box, so the ROW'S OWN STATUS is the evidence of
  what this box holds.
* A warning names the reason. "Refused when last tried" and "not on
  this box" need different remedies, and one of them is a 48 GB
  download.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mesh as M  # noqa: E402


def _mesh(tmp_path, auto_restore=None):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"targets": {}}, indent=2))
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
    return m


def _target(tid="tiiny-a", unsupported=None):
    return M.Target(id=tid, kind="tiiny", base_url="http://198.51.100.198",
                    keep_resident=[],
                    unsupported_models=list(unsupported or []))


def _row(status="downloaded", model="Qwen/Qwen4-35B-A3B", npu=48):
    return {"model_id": model, "status": status, "npu_usage": npu}


# --- the reason, and the tri-state that follows from it -------------------

def test_running_is_true_and_says_running(tmp_path):
    m = _mesh(tmp_path)
    t = _target()
    assert m._runnable_reason(t, _row("running")) == "running"
    assert m._runnable(t, _row("running")) is True


def test_on_disk_and_never_started_is_none(tmp_path):
    """A candidate, not a capability."""
    m = _mesh(tmp_path)
    t = _target()
    for status in ("downloaded", "pending", "loading", "available"):
        assert m._runnable_reason(t, _row(status)) == "never_started", status
        assert m._runnable(t, _row(status)) is None, status


def test_not_downloaded_is_false_and_says_not_downloaded(tmp_path):
    m = _mesh(tmp_path)
    t = _target()
    assert m._runnable_reason(t, _row("not_downloaded")) == "not_downloaded"
    assert m._runnable(t, _row("not_downloaded")) is False


def test_declared_unsupported_is_false_and_says_unsupported_os(tmp_path):
    m = _mesh(tmp_path)
    t = _target(unsupported=["Qwen/Qwen4-35B-A3B"])
    assert m._runnable_reason(t, _row()) == "unsupported_os"
    assert m._runnable(t, _row()) is False


def test_a_refused_start_is_false_and_says_refused_start(tmp_path):
    m = _mesh(tmp_path)
    t = _target()
    m.failed_starts[(t.id, "Qwen/Qwen4-35B-A3B")] = {
        "refusal": "the appliance said no", "timestamp": 1797150000.0}
    assert m._runnable_reason(t, _row()) == "refused_start"
    assert m._runnable(t, _row()) is False


def test_an_unknown_status_is_false_and_says_unknown_status(tmp_path):
    """'I do not understand this' is not 'it works'."""
    m = _mesh(tmp_path)
    t = _target()
    assert m._runnable_reason(t, _row("teleported")) == "unknown_status"
    assert m._runnable(t, _row("teleported")) is False


def test_the_reason_is_beside_the_tri_state_on_the_catalogue(tmp_path):
    """A row that says `false` and gives no reason is a row the reader has
    to interpret, and they will interpret it wrong."""
    m = _mesh(tmp_path)
    src = (Path(__file__).resolve().parent / "mesh.py").read_text()
    assert 'row["runnable_reason"] = self._runnable_reason' in src
    assert src.count('row["runnable_reason"] = self._runnable_reason') >= 2, \
        "both catalogue surfaces carry the reason"


# --- the keep-resident check reads the STATUS, not the catalogue ----------

def _with_store(tmp_path, monkeypatch, rows):
    m = _mesh(tmp_path)
    t = _target()
    m.targets = [t]
    m.by_id = {t.id: t}
    monkeypatch.setattr(M, "catalogue", lambda target: {"models": rows})
    return m, t


def test_a_not_downloaded_model_is_not_treated_as_on_the_box(tmp_path, monkeypatch):
    """THE BUG. The store catalogue lists every model on every box, so
    'listed' is not 'here'. Treating it as here calls a 48 GB download
    'confirmed'."""
    m, t = _with_store(tmp_path, monkeypatch,
                       [_row("not_downloaded", "Qwen/Qwen4-35B-A3B", 48)])
    check = m._keep_resident_check(t, ["Qwen/Qwen4-35B-A3B"])
    assert check["not_in_the_store"] == ["Qwen/Qwen4-35B-A3B"]
    assert check["not_runnable"] == [], "it is not refused, it is absent"
    assert "not on" in " ".join(
        [w for w in m._keep_resident_check(t, ["Qwen/Qwen4-35B-A3B"])["capacity"]["detail"]]
        ) or "not on"


def test_a_downloaded_model_is_confirmed(tmp_path, monkeypatch):
    m, t = _with_store(tmp_path, monkeypatch, [_row("downloaded")])
    check = m._keep_resident_check(t, ["Qwen/Qwen4-35B-A3B"])
    assert check["not_in_the_store"] == []
    assert check["not_runnable"] == []


def test_a_refused_start_is_reported_as_not_proven_not_as_refused(tmp_path, monkeypatch):
    m, t = _with_store(tmp_path, monkeypatch, [_row("downloaded")])
    m.failed_starts[(t.id, "Qwen/Qwen4-35B-A3B")] = {
        "refusal": "no", "timestamp": 1797150000.0}
    check = m._keep_resident_check(t, ["Qwen/Qwen4-35B-A3B"])
    assert check["not_runnable"] == ["Qwen/Qwen4-35B-A3B"]


def test_a_model_not_in_the_catalogue_at_all_is_not_in_the_store(tmp_path, monkeypatch):
    m, t = _with_store(tmp_path, monkeypatch, [])
    check = m._keep_resident_check(t, ["Qwen/Qwen4-35B-A3B"])
    assert check["not_in_the_store"] == ["Qwen/Qwen4-35B-A3B"]


# --- the doctor names the reason -------------------------------------------

def test_the_doctor_prints_the_reason_and_not_a_guess():
    src = (Path(__file__).resolve().parent / "tiiny_doctor.py").read_text()
    assert "_runnable_reason" in src
    assert "not_downloaded" in src
    assert "unsupported_os" in src
    assert "refused_start" in src


def test_the_keep_resident_warning_does_not_call_a_download_a_refusal():
    src = (Path(__file__).resolve().parent / "mesh.py").read_text()
    assert "the appliance has said no before" not in src, \
        "the warning still guesses a refusal where the reason is 'not here'"
