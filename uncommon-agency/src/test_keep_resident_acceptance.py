#!/usr/bin/env python3
"""Pax's acceptance gaps on the keep-resident feature, closed.

From Pax, 2026-12-12 (`pax-friendly-keep-resident-auto-restore-ui`):

> *"Validation at write time, not only in the picker ... Either refuse
> those with a clear reason, or document and test a deliberate warn-and-
> save contract that the UI shows unmistakably."*

> *"Capacity must be plain before restore time: if a list cannot fit with
> cache headroom, the UI/API should say so or refuse, not leave the first
> signal to a failed restore."*

> *"The auto-restore route coerces with bool(...), so a JSON string such
> as "false" would enable it. Require a real boolean, with a test."*

> *"confirm which live config the panel writes and that config.json /
> config-lan.json cannot silently disagree about these variables."*

**The contract this file defends, in one place:**

* A model the appliance's operating system cannot run is **REFUSED**. It
  is a fact about the appliance, and a list that can never restore is a
  setting that only ever fails.
* A model the appliance refused when it was last tried, a model that is
  not on the box at all, and a list that does not fit are **WARNED
  about** — and the write happens. Those are observations, and one
  observation is not a verdict.
* `auto_restore` must be a **real boolean**. `bool("false")` is True,
  and the switch decides whether the estate re-loads itself after a
  reboot. A string that says "false" must not turn it ON.
* A mesh-level variable is written to **both** estate configs, so the
  panel cannot answer differently depending on which address you opened.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mesh as M  # noqa: E402


def _mesh(tmp_path, targets=None, auto_restore=None):
    doc = {"targets": targets or {}}
    if auto_restore is not None:
        doc["auto_restore"] = auto_restore
    p = tmp_path / "config.json"
    p.write_text(json.dumps(doc, indent=2))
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
    return m, p


def _target(tid="tiiny-a", keep=None, unsupported=None):
    return M.Target(id=tid, kind="tiiny", base_url="http://198.51.100.198",
                    keep_resident=list(keep or []),
                    unsupported_models=list(unsupported or []))


def _with_file(tmp_path, auto_restore=None):
    targets = {"tiiny-a": {"id": "tiiny-a", "kind": "tiiny",
                              "base_url": "http://198.51.100.198",
                              "keep_resident": []}}
    m, p = _mesh(tmp_path, targets=targets, auto_restore=auto_restore)
    t = _target()
    m.targets = [t]
    m.by_id = {t.id: t}
    return m, p, t


def _rows(status="downloaded", npu=47, runnable=None):
    return [{"model_id": "Qwen/Qwen3.6-35B-A3B", "status": status,
             "npu_usage": npu, "runnable": runnable}]


# --- the strict boolean ---------------------------------------------------

def test_a_string_false_does_not_turn_the_restore_on(tmp_path):
    """`bool("false")` is True. The switch decides whether the estate
    re-loads itself after a reboot, so a string must not turn it on."""
    m, p, _ = _with_file(tmp_path)
    result = m.set_auto_restore("false")
    assert result["ok"] is False
    assert "must be true or false" in result["error"]
    assert json.loads(p.read_text()).get("auto_restore") is None, \
        "the config was written anyway"


def test_the_string_true_is_refused_too(tmp_path):
    m, p, _ = _with_file(tmp_path)
    assert m.set_auto_restore("true")["ok"] is False


def test_a_number_is_refused(tmp_path):
    m, p, _ = _with_file(tmp_path)
    assert m.set_auto_restore(1)["ok"] is False


def test_a_real_boolean_is_accepted(tmp_path):
    m, p, _ = _with_file(tmp_path)
    result = m.set_auto_restore(True)
    assert result["ok"] is True
    assert json.loads(p.read_text())["auto_restore"] is True
    result = m.set_auto_restore(False)
    assert result["ok"] is True
    assert json.loads(p.read_text())["auto_restore"] is False


def test_the_route_does_not_coerce(tmp_path):
    """The gateway must hand the RAW value to the mesh. If it coerces
    first, the mesh never sees the string."""
    src = (Path(__file__).resolve().parent / "gateway.py").read_text()
    assert "set_auto_restore(b.get(\"enabled\"))" in src
    assert "set_auto_restore(bool(" not in src, \
        "the route is coercing, and bool('false') is True"


# --- write-time validation ------------------------------------------------

def test_a_model_the_box_can_never_run_is_refused(tmp_path, monkeypatch):
    """A fact about the appliance. A list that can never restore is a
    setting that only ever fails."""
    m, p, t = _with_file(tmp_path)
    t.unsupported_models = ["Qwen/Qwen3.6-35B-A3B"]
    result = m.set_keep_resident("tiiny-a", ["Qwen/Qwen3.6-35B-A3B"])
    assert result["ok"] is False
    assert "does not support it" in result["error"]
    assert result["unsupported"] == ["Qwen/Qwen3.6-35B-A3B"]
    assert json.loads(p.read_text())["targets"]["tiiny-a"]["keep_resident"] == [], \
        "the refused list was written anyway"


def test_a_model_not_on_the_box_is_warned_about_not_refused(tmp_path, monkeypatch):
    """The restore may be able to fetch it. A 48 GB download is a surprise
    worth naming - not a reason to refuse."""
    m, p, t = _with_file(tmp_path)
    monkeypatch.setattr(M, "catalogue", lambda target: {"models": []})
    result = m.set_keep_resident("tiiny-a", ["Qwen/Qwen3.6-35B-A3B"])
    assert result["ok"] is True
    assert result["not_in_the_store"] == ["Qwen/Qwen3.6-35B-A3B"]
    assert any("download" in w for w in result["warnings"])
    assert json.loads(p.read_text())["targets"]["tiiny-a"]["keep_resident"] \
        == ["Qwen/Qwen3.6-35B-A3B"]


def test_a_model_the_STORE_lists_but_this_box_does_not_is_a_download(
        tmp_path, monkeypatch):
    """THE BUG Pax found. The store catalogue is identical on every box,
    so 'listed' is not 'here'. The row's own status is the evidence."""
    m, p, t = _with_file(tmp_path)
    monkeypatch.setattr(M, "catalogue",
                        lambda target: {"models": _rows(status="not_downloaded")})
    result = m.set_keep_resident("tiiny-a", ["Qwen/Qwen3.6-35B-A3B"])
    assert result["ok"] is True
    assert result["not_in_the_store"] == ["Qwen/Qwen3.6-35B-A3B"], \
        "a model this box does not have was reported as confirmed"
    assert result["confirmed"] == []
    assert any("download" in w for w in result["warnings"])


def test_a_model_the_box_refused_before_is_warned_about(tmp_path, monkeypatch):
    """One attempt is not a verdict - and the warning says so, rather than
    calling it a refusal the appliance never made."""
    m, p, t = _with_file(tmp_path)
    monkeypatch.setattr(M, "catalogue",
                        lambda target: {"models": _rows(runnable=False)})
    m.failed_starts[("tiiny-a", "Qwen/Qwen3.6-35B-A3B")] = {
        "refusal": "no", "timestamp": 1797150000.0}
    result = m.set_keep_resident("tiiny-a", ["Qwen/Qwen3.6-35B-A3B"])
    assert result["ok"] is True
    assert result["not_runnable"] == ["Qwen/Qwen3.6-35B-A3B"]
    assert any("not a verdict" in w for w in result["warnings"]), \
        "the warning must not guess a refusal"


def test_a_list_that_does_not_fit_is_said_so(tmp_path, monkeypatch):
    """The capacity has to be plain BEFORE restore time, or the first
    signal is a failed restore."""
    m, p, t = _with_file(tmp_path)
    # 95% of the NPU for the weights, and the caches need 20% more.
    monkeypatch.setattr(M, "catalogue",
                        lambda target: {"models": _rows(npu=95)})
    result = m.set_keep_resident("tiiny-a", ["Qwen/Qwen3.6-35B-A3B"])
    assert result["ok"] is True
    cap = result["capacity"]
    assert cap["fits"] is False
    assert cap["weights_pct"] == 95.0
    assert cap["headroom_pct"] == M.CACHE_HEADROOM_PCT
    assert any("does not fit" in w for w in result["warnings"])


def test_a_list_that_fits_is_not_warned_about(tmp_path, monkeypatch):
    m, p, t = _with_file(tmp_path)
    monkeypatch.setattr(M, "catalogue",
                        lambda target: {"models": _rows(npu=47)})
    result = m.set_keep_resident("tiiny-a", ["Qwen/Qwen3.6-35B-A3B"])
    assert result["capacity"]["fits"] is True
    assert not any("does not fit" in w for w in result["warnings"])


def test_a_list_that_exactly_fits_is_allowed(tmp_path, monkeypatch):
    """48% weights + 20% headroom is 68%: fine. 80% + 20% is exactly
    100%: the headroom is met, so it fits."""
    m, p, t = _with_file(tmp_path)
    monkeypatch.setattr(M, "catalogue",
                        lambda target: {"models": _rows(npu=100 - M.CACHE_HEADROOM_PCT)})
    result = m.set_keep_resident("tiiny-a", ["Qwen/Qwen3.6-35B-A3B"])
    assert result["capacity"]["fits"] is True


def test_an_appliance_that_cannot_be_asked_is_said_so(tmp_path, monkeypatch):
    """The check could not be made. Say so; do not pretend it passed."""
    def boom(target):
        raise RuntimeError("the appliance is unreachable")
    m, p, t = _with_file(tmp_path)
    monkeypatch.setattr(M, "catalogue", boom)
    result = m.set_keep_resident("tiiny-a", ["Qwen/Qwen3.6-35B-A3B"])
    assert result["ok"] is True
    assert result["capacity"]["known"] is False
    assert any("unverified" in w for w in result["warnings"])


def test_a_clean_list_produces_no_warnings(tmp_path, monkeypatch):
    m, p, t = _with_file(tmp_path)
    monkeypatch.setattr(M, "catalogue",
                        lambda target: {"models": _rows(npu=20)})
    result = m.set_keep_resident("tiiny-a", ["Qwen/Qwen3.6-35B-A3B"])
    assert result["warnings"] == []
    assert result["confirmed"] == ["Qwen/Qwen3.6-35B-A3B"]


# --- the picker ------------------------------------------------------------

def test_the_picker_excludes_unsupported_and_not_runnable():
    src = (Path(__file__).resolve().parent / "gateway.py").read_text()
    assert 'r.get("runnable") is not False' in src
    assert "unsupported_models" in src


# --- the two estate configs ------------------------------------------------

def test_a_mesh_variable_is_written_to_both_configs(tmp_path):
    """Two gateways, two files, one estate. The panel must not answer
    differently depending on which address you opened."""
    m, p, _ = _with_file(tmp_path)
    sibling = tmp_path / "config-lan.json"
    sibling.write_text(json.dumps({"targets": {"tiiny-a": {
        "id": "tiiny-a", "kind": "tiiny", "base_url": "http://198.51.100.198",
        "keep_resident": []}}}, indent=2))
    result = m.set_auto_restore(True)
    assert result["ok"] is True
    assert json.loads(p.read_text())["auto_restore"] is True
    assert json.loads(sibling.read_text())["auto_restore"] is True
    assert len(result["written"]) == 2


def test_the_list_is_written_to_both_configs(tmp_path):
    m, p, _ = _with_file(tmp_path)
    sibling = tmp_path / "config-lan.json"
    sibling.write_text(json.dumps({"targets": {"tiiny-a": {
        "id": "tiiny-a", "kind": "tiiny", "base_url": "http://198.51.100.198",
        "keep_resident": []}}}, indent=2))
    result = m.set_keep_resident("tiiny-a", ["Qwen/Qwen3.6-35B-A3B"])
    assert result["ok"] is True
    assert json.loads(p.read_text())["targets"]["tiiny-a"]["keep_resident"] \
        == ["Qwen/Qwen3.6-35B-A3B"]
    assert json.loads(sibling.read_text())["targets"]["tiiny-a"]["keep_resident"] \
        == ["Qwen/Qwen3.6-35B-A3B"]


def test_a_gateway_with_no_sibling_writes_only_its_own(tmp_path):
    m, p, _ = _with_file(tmp_path)
    result = m.set_auto_restore(True)
    assert result["ok"] is True
    assert len(result["written"]) == 1


# --- the doctor ------------------------------------------------------------

def test_the_doctor_names_every_model_and_what_the_box_says():
    src = (Path(__file__).resolve().parent / "tiiny_doctor.py").read_text()
    assert "NOT ON THIS BOX" in src
    assert "CANNOT RUN HERE" in src
    assert "refused when last tried" in src
    # and it names the REASON, rather than deciding for itself
    assert "_runnable_reason" in src


# --- the panel shows it ----------------------------------------------------

def test_the_panel_shows_the_warnings():
    html = (Path(__file__).resolve().parent / "ui" / "index.html").read_text()
    assert 'id="kr-warn"' in html
    js = (Path(__file__).resolve().parent / "ui" / "mesh-dashboard.js").read_text()
    assert "showKeepWarnings" in js
    assert "payload.warnings" in js
    css = (Path(__file__).resolve().parent / "ui" / "mesh-dashboard.css").read_text()
    assert ".kr-warn" in css
