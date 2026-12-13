#!/usr/bin/env python3
"""`auto_restore` is a user-configurable option, and it is readable.

**What the operator asked for:** a switch they can set, with a description
of what it is and does.

**Why that is more than a boolean.** A setting nobody can read the meaning
of is a setting nobody can decide about, and `auto_restore` decides whether
the gateway loads models onto an appliance at startup - which spends NPU
memory somebody else may be using. So the description is not a comment
somewhere: it is served by the API, shown in the panel, and printed by the
doctor, and all three come from ONE place.

What is defended here:

1. **The setting is readable and writable** - by the panel, through the
   config file, without hand-editing a running system's state.
2. **The description is the same in all three places**, because it is one
   string, not three sentences that drift.
3. **Writing it does not damage anything else in the config.** The file is
   rewritten in place, every other key comes through untouched, and the
   previous file is kept as a backup - because a config that cannot be
   parsed takes every target down.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mesh as M  # noqa: E402


# --- the description exists, and it is one thing ---------------------------

def test_the_description_is_a_single_string_in_one_place():
    """Not three sentences in three files. One string, served to all of
    them."""
    assert isinstance(M.AUTO_RESTORE_DESCRIPTION, str)
    assert len(M.AUTO_RESTORE_DESCRIPTION) > 80, "a description this short explains nothing"


def test_the_description_says_what_the_switch_does():
    d = M.AUTO_RESTORE_DESCRIPTION.lower()
    for word in ("resident", "reboot", "load"):
        assert word in d, ("the description never mentions " + word)


def test_the_default_is_on():
    """A Tiiny unloads everything on reboot. Without the restore the routes
    404 until somebody loads a model, so the default has to be the useful
    answer."""
    assert M.AUTO_RESTORE_DEFAULT is True


# --- the setting is readable ------------------------------------------------

def _mesh(tmp_path, auto_restore=None, keep_resident=None):
    doc = {"targets": {}}
    if auto_restore is not None:
        doc["auto_restore"] = auto_restore
    if keep_resident:
        doc["targets"]["tiiny-a"] = {
            "id": "tiiny-a", "kind": "tiiny", "base_url": "http://198.51.100.198",
            "keep_resident": keep_resident}
    p = tmp_path / "config.json"
    p.write_text(json.dumps(doc, indent=2))
    m = M.Mesh.__new__(M.Mesh)
    m.config_path = str(p)
    m.raw = json.loads(p.read_text())
    m.targets = []
    m.by_id = {}
    m.policy = {}
    m.disabled_targets = set()
    m.agent = ""
    m.failed_starts = {}
    m._leases = {}
    m._default_lease = 300
    return m, p


def test_the_state_reports_the_setting_as_it_is_set(tmp_path):
    m, _ = _mesh(tmp_path, auto_restore=False)
    state = m.auto_restore_state()
    assert state["enabled"] is False
    assert state["default"] is True


def test_an_unset_setting_reads_as_the_default(tmp_path):
    """An older config must keep working exactly as it did."""
    m, _ = _mesh(tmp_path, auto_restore=None)
    assert m.auto_restore_state()["enabled"] is M.AUTO_RESTORE_DEFAULT


def test_the_state_carries_the_description(tmp_path):
    m, _ = _mesh(tmp_path)
    assert m.auto_restore_state()["description"] == M.AUTO_RESTORE_DESCRIPTION


def test_the_state_names_the_targets_it_would_restore(tmp_path):
    m, p = _mesh(tmp_path, keep_resident=["Qwen/Qwen4-35B-A3B"])
    t = M.Target(id="tiiny-a", kind="tiiny", base_url="http://x",
                 keep_resident=["Qwen/Qwen4-35B-A3B"])
    m.targets = [t]
    state = m.auto_restore_state()
    assert state["targets"] == ["tiiny-a"]
    assert "tiiny-a" in state["effect"]


def test_the_effect_says_what_off_means(tmp_path):
    """The off state is not "nothing". It is "after a reboot the routes 404
    until a model is loaded"."""
    m, _ = _mesh(tmp_path, auto_restore=False)
    effect = m.auto_restore_state()["effect"].lower()
    assert "404" in effect or "until a model is loaded" in effect


# --- the setting is writable ------------------------------------------------

def test_writing_the_setting_persists_it(tmp_path):
    m, p = _mesh(tmp_path, auto_restore=False)
    result = m.set_auto_restore(True)
    assert result["ok"] is True
    on_disk = json.loads(p.read_text())
    assert on_disk["auto_restore"] is True


def test_writing_the_setting_survives_a_restart(tmp_path):
    """A change made in the panel has to come back after a restart, or the
    panel is lying."""
    m, p = _mesh(tmp_path, auto_restore=False)
    m.set_auto_restore(True)
    m2, _ = _mesh(tmp_path, auto_restore=None)
    m2.raw = json.loads(p.read_text())
    assert m2.auto_restore_state()["enabled"] is True


def test_writing_the_setting_leaves_the_rest_of_the_config_alone(tmp_path):
    m, p = _mesh(tmp_path, auto_restore=False, keep_resident=["Qwen/Qwen4-35B-A3B"])
    before = json.loads(p.read_text())
    m.set_auto_restore(True)
    after = json.loads(p.read_text())
    for key in before:
        if key == "auto_restore":
            continue
        assert after[key] == before[key], key


def test_writing_the_setting_keeps_a_backup(tmp_path):
    """A config that cannot be parsed takes every target down. The previous
    file is kept so it can be put back."""
    m, p = _mesh(tmp_path, auto_restore=False)
    m.set_auto_restore(True)
    backup = p.with_suffix(p.suffix + ".bak")
    assert backup.exists()
    assert json.loads(backup.read_text())["auto_restore"] is False


def test_a_config_that_cannot_be_parsed_is_refused_not_written(tmp_path):
    m, p = _mesh(tmp_path)
    p.write_text("{ this is not json")
    result = m.set_auto_restore(True)
    assert result["ok"] is False
    assert "cannot read" in result["error"]
    assert p.read_text() == "{ this is not json", "the broken file was overwritten"


# --- the gateway serves it --------------------------------------------------

def test_the_gateway_exposes_the_setting_and_its_description():
    """The panel reads it from the dashboard payload, and the panel needs
    the description from the same place."""
    src = Path(__file__).resolve().parent / "gateway.py"
    text = src.read_text()
    assert '"auto_restore": m.auto_restore_state(),' in text
    assert 'path == "/mesh/config/auto_restore"' in text


def test_the_gateway_route_is_a_master_scoped_write():
    """Turning the restore on spends NPU memory on an appliance. That is a
    master-level change, for the same reason the cloud fallback is."""
    src = Path(__file__).resolve().parent / "gateway.py"
    text = src.read_text()
    master = text.split("_MASTER_SCOPE_PATHS = frozenset({", 1)[1].split("})", 1)[0]
    assert '"/mesh/config/auto_restore"' in master


def test_the_panel_shows_the_switch():
    html = (Path(__file__).resolve().parent / "ui" / "index.html").read_text()
    assert 'id="ar-btn-on"' in html
    assert 'id="ar-desc"' in html
    js = (Path(__file__).resolve().parent / "ui" / "mesh-dashboard.js").read_text()
    assert 'apiWrite("/mesh/config/auto_restore"' in js


def test_the_doctor_reports_the_setting():
    """The doctor is where an operator looks. A setting that is invisible
    there is invisible."""
    src = (Path(__file__).resolve().parent / "tiiny_doctor.py").read_text()
    assert "auto_restore_state()" in src
    assert "auto_restore:" in src


def test_the_example_config_documents_it():
    """A user who reads the example config has to find the option there."""
    import json as _json
    doc = _json.loads(
        (Path(__file__).resolve().parent / "config.example.json").read_text())
    assert "auto_restore" in doc
    assert doc["auto_restore"] is True
    # The existing _comment holds a nested list in places, so flatten it.
    flat = []

    def _walk(node):
        if isinstance(node, str):
            flat.append(node)
        elif isinstance(node, (list, tuple)):
            for item in node:
                _walk(item)

    _walk(doc.get("_comment") or [])
    comment = "\n".join(flat)
    assert "auto_restore" in comment
    assert "keep_resident" in comment, "the description must point at what it restores"


# --- the two drifts Pax found on Dec 12 (15:08) ---------------------------

def test_the_doctor_prints_the_description_and_not_a_second_wording():
    """Pax's point: the doctor printed `effect`, which is a second, separately
    worded string. So the description was one string for the API and the
    panel, and a paraphrase for the doctor - and the doctor is where an
    operator deciding about the switch actually reads it.

    So the doctor has to print THE description. Not a second phrasing of it.
    """
    src = (Path(__file__).resolve().parent / "tiiny_doctor.py").read_text()
    assert '"description"' in src, "the doctor never prints the description"
    assert '_state["description"]' in src, "the doctor prints something else"
    # and it must not be the only place the description lives: the mesh
    # module is the single source.
    mesh_src = (Path(__file__).resolve().parent / "mesh.py").read_text()
    assert "AUTO_RESTORE_DESCRIPTION" in mesh_src


def test_the_example_config_does_not_promise_more_than_the_product_keeps():
    """Pax's second point: the example config said the routes answer again
    "after a power cut or a restart" and never mentioned that a box
    rebooting while the gateway stays up is not covered. A reader of the
    example config was getting a broader promise than the product keeps.
    """
    import json as _json
    doc = _json.loads(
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
    assert "after a power cut" not in comment, "the example config overpromises"
    assert "does NOT do yet" in comment, "the example config must state the limitation"
    assert "keep_resident" in comment


def test_the_limitation_is_in_the_description_itself():
    """The one string the panel, the API and the doctor all serve has to
    carry the limitation - because it is the one place a reader is
    guaranteed to meet it."""
    d = M.AUTO_RESTORE_DESCRIPTION.lower()
    assert "does not yet restore" in d, M.AUTO_RESTORE_DESCRIPTION
    assert "gateway stays up" in d, M.AUTO_RESTORE_DESCRIPTION
