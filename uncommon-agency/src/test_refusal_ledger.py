#!/usr/bin/env python3
"""A refusal is one attempt, not a verdict — and it has to survive the request.

**Pax's list, 2026-12-13:** *"`failed_starts` has no expiry and no
operator clear, and is per-`Mesh`."*

All three halves of that sentence were true, and the **per-Mesh** half
was the worst one, because it made the other two moot:

* The gateway builds a **fresh Mesh per request** (`Mesh.load` reads the
  config and constructs a new object). A ledger on the instance is a
  new ledger every request, so **a refusal was forgotten the instant it
  was recorded** — the latch that exists to stop the mesh re-downloading
  48 GB to learn the same thing twice never actually latched.
* There was **no expiry**. The docstring called the entries
  "permanent failures", and a permanent failure is a verdict that never
  expires. The appliance said no *once*; an hour later the answer may
  be different — a transient that looked permanent, an OS that was
  upgraded, a model that was swapped.
* There was **no operator clear**, so an operator who knew the answer
  had changed had no way back.

So: the ledger is **module-level** (shared by every Mesh in the
process, for the same reason the lock is), entries **expire**, and
`uncommon-agency doctor --clear-refusal TARGET/MODEL` forgets one.
"""

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mesh as M  # noqa: E402

Q36 = "Qwen/Qwen3.6-35B-A3B"


def _mesh(tmp_path, name="config.json"):
    m = M.Mesh.__new__(M.Mesh)
    p = tmp_path / name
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
    return m


def test_a_refusal_survives_the_next_request(tmp_path):
    """The gateway builds a fresh Mesh per request. A ledger on the
    instance is a new ledger every time, so the refusal was forgotten the
    instant it was recorded."""
    a = _mesh(tmp_path)
    b = _mesh(tmp_path)
    a._record_failed_start("tiiny-a", Q36, "HTTP 400: not supported")
    assert b._failed_start("tiiny-a", Q36) is not None, \
        "the next request must still know"
    assert b._failed_start("tiiny-a", Q36)["refusal"] == "HTTP 400: not supported"


def test_a_refusal_does_not_leak_across_configs(tmp_path):
    a = _mesh(tmp_path, "one.json")
    b = _mesh(tmp_path, "two.json")
    a._record_failed_start("tiiny-a", Q36, "no")
    assert b._failed_start("tiiny-a", Q36) is None


def test_a_refusal_expires(tmp_path):
    """One attempt is not a verdict."""
    m = _mesh(tmp_path)
    m._record_failed_start("tiiny-a", Q36, "no")
    assert m._failed_start("tiiny-a", Q36) is not None
    # pretend it was recorded long ago
    key = (str(m.config_path), "tiiny-a", Q36)
    with M._FAILED_STARTS_GUARD:
        M._FAILED_STARTS[key]["timestamp"] = time.time() - (M.FAILED_START_TTL_S + 60)
    assert m._failed_start("tiiny-a", Q36) is None, "an expired refusal is dropped"


def test_an_expired_refusal_is_swept_from_the_view(tmp_path):
    m = _mesh(tmp_path)
    m._record_failed_start("tiiny-a", Q36, "no")
    key = (str(m.config_path), "tiiny-a", Q36)
    with M._FAILED_STARTS_GUARD:
        M._FAILED_STARTS[key]["timestamp"] = time.time() - (M.FAILED_START_TTL_S + 60)
    assert m.failed_starts_view() == []
    with M._FAILED_STARTS_GUARD:
        assert key not in M._FAILED_STARTS, "and it is dropped, not just hidden"


def test_the_operator_can_forget_one(tmp_path):
    m = _mesh(tmp_path)
    m._record_failed_start("tiiny-a", Q36, "no")
    cleared = m.clear_failed_start("tiiny-a", Q36)
    assert cleared == ["tiiny-a/%s" % Q36]
    assert m._failed_start("tiiny-a", Q36) is None


def test_the_operator_can_forget_a_whole_appliance(tmp_path):
    m = _mesh(tmp_path)
    m._record_failed_start("tiiny-a", Q36, "no")
    m._record_failed_start("tiiny-oct", Q36, "no")
    cleared = m.clear_failed_start("tiiny-a")
    assert cleared == ["tiiny-a/%s" % Q36]
    assert m._failed_start("tiiny-oct", Q36) is not None, "only that one"


def test_the_doctor_has_the_flag_and_prints_the_refusals():
    src = (Path(__file__).resolve().parent / "tiiny_doctor.py").read_text()
    assert "--clear-refusal" in src
    assert "clear_failed_start" in src
    assert "_print_refusals" in src
    assert "failed_starts_view" in src


def test_the_ledger_is_shared_not_per_instance():
    """The whole point: the gateway's fresh Mesh must see the refusal."""
    src = (Path(__file__).resolve().parent / "mesh.py").read_text()
    assert "_FAILED_STARTS: dict = {}" in src
    assert "FAILED_START_TTL_S" in src
    # and nothing writes the old per-instance dict any more
    assert "self.failed_starts[(" not in src
