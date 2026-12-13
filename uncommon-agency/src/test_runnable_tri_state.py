#!/usr/bin/env python3
"""Every catalogue row says whether the model can run there.

The gap this defends against was measured live on 2026-12-12: 254
catalogue rows, ``runnable`` missing on 209, ``null`` on 44, ``true``
on 1 and ``false`` on none. The rows missing the field were exactly
the ones it exists for - a model a box has not downloaded, including
models its operating system cannot run at all. Silence reads as
"nobody said no", and a router that trusts silence will offer the box.

The tri-state, on every row:

* ``true``  - running here. Proven.
* ``false`` - declared unsupported, refused by the appliance before,
  or not on the box. It cannot run here now, and the row says so.
* ``null``  - on disk (or listed by a non-appliance target) and never
  proven here. Unknown - never started. A candidate, not a capability.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mesh as M  # noqa: E402
import tiiny_doctor as D  # noqa: E402


def _mesh(monkeypatch):
    box = M.Target(id="box-a", kind="tiiny", base_url="http://box-a.invalid/v1",
                   unsupported_models=["Org/Unsupported", "Org/Absent-Unsupported"])
    cloud = M.Target(id="cloud", kind="openai", base_url="http://cloud.invalid/v1")
    rows = {
        "box-a": [
            {"model_id": "Org/Running", "status": "running", "type": "Text Generation"},
            {"model_id": "Org/Downloaded", "status": "downloaded", "type": "Text Generation"},
            {"model_id": "Org/Absent", "status": "not_downloaded", "type": "Text Generation"},
            {"model_id": "Org/Unsupported", "status": "downloaded", "type": "Text Generation"},
            {"model_id": "Org/Absent-Unsupported", "status": "not_downloaded",
             "type": "Text Generation"},
            {"model_id": "Org/Refused", "status": "downloaded", "type": "Text Generation"},
            {"model_id": "Org/Embed", "status": "not_downloaded", "type": "Text Embedding"},
        ],
        "cloud": [
            {"model_id": "Org/Cloud", "status": "available", "type": "Text Generation"},
        ],
    }
    monkeypatch.setattr(
        M, "catalogue",
        lambda target, full=False: {"target": target.id, "ok": True,
                                    "models": [dict(r) for r in rows[target.id]],
                                    "source": "fake"})
    mesh = M.Mesh([box, cloud])
    mesh.failed_starts[("box-a", "Org/Refused")] = {"refusal": "no", "timestamp": 0}
    return mesh


def test_every_catalogue_row_carries_runnable(monkeypatch):
    rows = _mesh(monkeypatch).catalogue()
    assert rows
    assert all("runnable" in row for row in rows), (
        "rows without runnable: %s"
        % [r["model_id"] for r in rows if "runnable" not in r])


def test_not_downloaded_rows_are_false_not_silence(monkeypatch):
    by_id = {r["model_id"]: r for r in _mesh(monkeypatch).catalogue()}
    assert by_id["Org/Absent"]["runnable"] is False
    assert by_id["Org/Absent-Unsupported"]["runnable"] is False
    # Non-chat rows too: the full catalogue is the one panel and doctor read.
    assert by_id["Org/Embed"]["runnable"] is False


def test_the_tri_state_means_what_it_says(monkeypatch):
    by_id = {r["model_id"]: r for r in _mesh(monkeypatch).catalogue()}
    assert by_id["Org/Running"]["runnable"] is True
    assert by_id["Org/Downloaded"]["runnable"] is None
    assert by_id["Org/Unsupported"]["runnable"] is False
    assert by_id["Org/Refused"]["runnable"] is False
    # A cloud listing is not proof the mesh has run it.
    assert by_id["Org/Cloud"]["runnable"] is None


def test_chat_catalogue_agrees_with_the_full_catalogue(monkeypatch):
    mesh = _mesh(monkeypatch)
    full = {(r["target"], r["model_id"]): r["runnable"] for r in mesh.catalogue()}
    for row in mesh.chat_catalogue():
        assert row["runnable"] == full[(row["target"], row["model_id"])]


def test_the_doctor_names_every_model_and_never_ticks_unknown(monkeypatch, capsys):
    mesh = _mesh(monkeypatch)
    report = D._runnable_report(mesh)
    assert len(report) == 1
    models = {m["model_id"]: m for m in report[0]["models"]}
    assert models["Org/Absent"]["runnable"] is False
    assert models["Org/Downloaded"]["runnable"] is None

    D._print_runnable(report)
    out = capsys.readouterr().out
    assert "Org/Running" in out and "runnable: true" in out
    assert "Org/Absent" in out and "runnable: false" in out
    downloaded = [line for line in out.splitlines() if "Org/Downloaded" in line]
    assert downloaded and "unknown — never started" in downloaded[0]
    assert "✓" not in downloaded[0] and "✔" not in downloaded[0]
