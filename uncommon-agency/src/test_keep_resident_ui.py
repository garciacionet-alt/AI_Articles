#!/usr/bin/env python3
"""`auto_restore` and `keep_resident` are USER variables, set from the UI.

**From the author, 2026-12-12:** *"Regarding Octo's keep_resident model, and
auto_restore... these should be user variables in Uncommon Agency. I should
be able to set these or not through the UI."*

**What is defended here:**

1. **Both halves of the feature are writable by the operator** — the
   switch (`auto_restore`) and the per-appliance lists (`keep_resident`).
2. **They are read together, because they are ONE feature.** A list with
   the switch off restores nothing, and an operator who cannot see that
   will conclude the feature is broken. So the state object carries both,
   and the effect says which case you are in.
3. **The write is narrow.** Changing one appliance's list rewrites that
   target's list and touches nothing else — a whole-config write for that
   would be a foot-gun, because every other key would have to be sent
   back perfectly or it would be lost.
4. **What the operator is told is true.** A model the appliance does not
   have in its store is *reported*, not refused: the restore may be able to
   fetch it, and a 48 GB download is a surprise worth naming.
5. **The panel shows the appliance's own models**, so the operator picks
   from what the box actually offers rather than typing an id from memory.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mesh as M  # noqa: E402


def _mesh(tmp_path, auto_restore=None, keep=None, targets=None):
    """A mesh with a config file on disk, and no appliances on the network."""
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
    m._leases = {}
    m._default_lease = 300
    m._catalogue_cache = None
    m._find_cache = None
    return m, p


def _target(tid, keep=None):
    return M.Target(id=tid, kind="tiiny", base_url="http://198.51.100.198",
                    keep_resident=list(keep or []))


# --- the state object carries both halves -----------------------------------

def test_the_state_carries_the_switch_and_the_lists(tmp_path):
    m, _ = _mesh(tmp_path, auto_restore=False)
    m.targets = [_target("tiiny-a", ["Qwen/Qwen4-35B-A3B"])]
    state = m.keep_resident_state()
    assert state["enabled"] is False
    assert state["switch"] == "auto_restore"
    assert state["targets"]["tiiny-a"]["models"] == ["Qwen/Qwen4-35B-A3B"]
    assert state["description"] == M.KEEP_RESIDENT_DESCRIPTION


def test_with_the_switch_off_the_effect_says_nothing_is_restored(tmp_path):
    m, _ = _mesh(tmp_path, auto_restore=False)
    m.targets = [_target("tiiny-a", ["Qwen/Qwen4-35B-A3B"])]
    effect = m.keep_resident_state()["effect"].lower()
    assert "off" in effect
    assert "nothing is re-loaded" in effect


def test_with_the_switch_on_the_effect_names_what_will_be_restored(tmp_path):
    m, _ = _mesh(tmp_path, auto_restore=True)
    m.targets = [_target("tiiny-a", ["Qwen/Qwen4-35B-A3B"])]
    effect = m.keep_resident_state()["effect"]
    assert "Qwen/Qwen4-35B-A3B" in effect
    assert "tiiny-a" in effect


def test_only_an_appliance_keeps_models_resident(tmp_path):
    """A cloud target has no NPU pool and no reboot, so it has no list."""
    m, _ = _mesh(tmp_path)
    m.targets = [_target("tiiny-a", ["Qwen/Qwen4-35B-A3B"]),
                 M.Target(id="ogad", kind="local", base_url="http://127.0.0.1:7878/v1")]
    targets = m.keep_resident_state()["targets"]
    assert "tiiny-a" in targets
    assert "ogad" not in targets


# --- the write is narrow ----------------------------------------------------

def _with_file(tmp_path, **kw):
    targets = {"tiiny-a": {"id": "tiiny-a", "kind": "tiiny",
                              "base_url": "http://198.51.100.198",
                              "keep_resident": ["Qwen/Qwen4-35B-A3B"]}}
    targets.update(kw.pop("extra_targets", {}))
    m, p = _mesh(tmp_path, targets=targets, **kw)
    built = []
    for name, spec in targets.items():
        spec = dict(spec)
        spec["id"] = name
        built.append(M.Target(**spec))
    m.targets = built
    m.by_id = {t.id: t for t in built}
    return m, p


def test_writing_a_list_changes_that_target_and_nothing_else(tmp_path):
    m, p = _with_file(tmp_path, extra_targets={"tiiny-b": {
        "id": "tiiny-b", "kind": "tiiny", "base_url": "http://198.51.100.192",
        "keep_resident": []}})
    before = json.loads(p.read_text())
    result = m.set_keep_resident("tiiny-a", ["Qwen/Qwen3.6-35B-A3B"])
    assert result["ok"] is True
    after = json.loads(p.read_text())
    assert after["targets"]["tiiny-a"]["keep_resident"] == ["Qwen/Qwen3.6-35B-A3B"]
    assert after["targets"]["tiiny-b"] == before["targets"]["tiiny-b"]
    for key in before:
        if key == "targets":
            continue
        assert after[key] == before[key], key


def test_a_list_can_be_emptied(tmp_path):
    """Setting the list to nothing is a legitimate answer - the operator
    says 'keep nothing resident on this box'."""
    m, p = _with_file(tmp_path)
    result = m.set_keep_resident("tiiny-a", [])
    assert result["ok"] is True
    assert json.loads(p.read_text())["targets"]["tiiny-a"]["keep_resident"] == []


def test_duplicates_are_collapsed(tmp_path):
    """A list is a list, not a bag."""
    m, p = _with_file(tmp_path)
    result = m.set_keep_resident("tiiny-a", ["Qwen/Qwen4-35B-A3B", "Qwen/Qwen4-35B-A3B"])
    assert result["keep_resident"] == ["Qwen/Qwen4-35B-A3B"]


def test_an_unknown_target_is_refused(tmp_path):
    m, p = _with_file(tmp_path)
    result = m.set_keep_resident("tiiny-nope", ["Qwen/Qwen4-35B-A3B"])
    assert result["ok"] is False
    assert "no target named" in result["error"]


def test_a_non_appliance_cannot_keep_models_resident(tmp_path):
    m, p = _with_file(tmp_path, extra_targets={"ogad": {
        "id": "ogad", "kind": "local", "base_url": "http://127.0.0.1:7878/v1"}})
    result = m.set_keep_resident("ogad", ["some/model"])
    assert result["ok"] is False
    assert "not an appliance" in result["error"]


def test_a_bad_model_is_refused(tmp_path):
    m, p = _with_file(tmp_path)
    result = m.set_keep_resident("tiiny-a", [""])
    assert result["ok"] is False
    result2 = m.set_keep_resident("tiiny-a", "not-a-list")
    assert result2["ok"] is False


def test_the_write_keeps_a_backup(tmp_path):
    m, p = _with_file(tmp_path)
    m.set_keep_resident("tiiny-a", ["Qwen/Qwen3.6-35B-A3B"])
    backup = p.with_suffix(p.suffix + ".bak")
    assert backup.exists()
    assert json.loads(backup.read_text())["targets"]["tiiny-a"]["keep_resident"] \
        == ["Qwen/Qwen4-35B-A3B"]


def test_a_model_the_box_does_not_have_is_reported_not_refused(tmp_path):
    """The restore may be able to fetch it, and the restore path reports
    per model anyway. But a 48 GB download is a surprise worth naming."""
    m, p = _with_file(tmp_path)
    result = m.set_keep_resident("tiiny-a", ["Qwen/Qwen4-35B-A3B", "Qwen/Something-Else"])
    assert result["ok"] is True
    assert result["not_in_the_store"], "the unknown model was not reported"


def test_the_write_says_when_the_switch_is_off(tmp_path):
    """A list with the switch off does nothing. The response has to say so,
    or the operator will conclude the feature is broken."""
    m, p = _with_file(tmp_path, auto_restore=False)
    result = m.set_keep_resident("tiiny-a", ["Qwen/Qwen4-35B-A3B"])
    assert result["ok"] is True
    assert "switch is OFF" in result["note"]


# --- the gateway and the panel ----------------------------------------------

def test_the_gateway_exposes_both_halves():
    src = Path(__file__).resolve().parent / "gateway.py"
    text = src.read_text()
    assert 'path == "/mesh/config/keep_resident"' in text
    assert "keep_resident_state()" in text
    assert "set_keep_resident(" in text


def test_the_write_is_panel_scoped():
    """Per the author's 2026-12-14 directive, panel editing uses scoped admin/panel auth,
    not the master break-glass key in the browser."""
    src = Path(__file__).resolve().parent / "gateway.py"
    text = src.read_text()
    panel = text.split("_PANEL_SCOPE_PATHS = frozenset({", 1)[1].split("})", 1)[0]
    assert '"/mesh/config/keep_resident"' in panel


def test_the_panel_shows_the_switch_and_the_lists_together():
    html = (Path(__file__).resolve().parent / "ui" / "index.html").read_text()
    assert 'id="ar-btn-on"' in html
    assert 'id="kr-list"' in html
    assert 'id="kr-desc"' in html
    js = (Path(__file__).resolve().parent / "ui" / "mesh-dashboard.js").read_text()
    assert 'apiWrite("/mesh/config/keep_resident"' in js
    assert "/mesh/config/keep_resident" in js


def test_the_controls_are_in_the_tiiny_tab_not_the_routing_tab():
    """Not every Uncommon Agency deployment has a Tiiny, so the controls
    that only mean something with one belong in the Tiiny tab rather than
    in the routing tab every deployment sees."""
    html = (Path(__file__).resolve().parent / "ui" / "index.html").read_text()
    routing = html.split('id="panel-routing"', 1)[1].split('id="panel-models"', 1)[0]
    tiiny = html.split('id="panel-tiiny"', 1)[1].split('id="panel-week"', 1)[0]
    for marker in ('id="ar-btn-on"', 'id="kr-list"', 'id="kr-desc"',
                   'id="ar-desc-btn"', 'id="kr-desc-btn"'):
        assert marker in tiiny, marker + " is not in the Tiiny tab"
        assert marker not in routing, marker + " is still in the routing tab"


def test_the_explanation_is_behind_a_button():
    """The prose that describes a control is long and it comes from the
    gateway, so it sits behind a description button instead of filling
    the panel."""
    html = (Path(__file__).resolve().parent / "ui" / "index.html").read_text()
    assert 'id="ar-desc-btn"' in html
    assert 'id="kr-desc-btn"' in html
    js = (Path(__file__).resolve().parent / "ui" / "mesh-dashboard.js").read_text()
    # The description comes from the state the gateway sent, not from a
    # copy written into the panel.
    assert 'helpEsc(st.description || "")' in js
    assert 'openRestoreDescription' in js
    assert 'openResidentDescription' in js


def test_a_mesh_with_no_tiiny_is_told_so():
    """A deployment with no Tiiny gets the controls taken away, not a
    switch that cannot do anything."""
    js = (Path(__file__).resolve().parent / "ui" / "mesh-dashboard.js").read_text()
    assert "hasTiinyTarget" in js
    assert "renderTiinyRouting" in js
    assert 'id="tr-empty"' in (Path(__file__).resolve().parent / "ui" / "index.html").read_text()


def test_the_doctor_names_the_models():
    src = (Path(__file__).resolve().parent / "tiiny_doctor.py").read_text()
    assert "keep_resident_state()" in src


def test_the_example_config_documents_it():
    doc = json.loads(
        (Path(__file__).resolve().parent / "config.example.json").read_text())
    flat = []

    def _walk(node):
        if isinstance(node, str):
            flat.append(node)
        elif isinstance(node, (list, tuple)):
            for item in node:
                _walk(item)

    _walk(doc.get("_comment") or [])
    comment = "\n".join(flat)
    assert "keep_resident" in comment
    assert "auto_restore" in comment, "the two halves have to be explained together"
