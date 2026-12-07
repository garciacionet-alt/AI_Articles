"""Tests for the reservation system.

The reservation is the thing that stops two agents evicting each other's
models, so the tests are mostly about the ways it can fail: two agents
racing for one box, a box whose holder vanished, a request for two boxes
where only one is free, and a request from somebody who does not hold the
reservation.
"""

import json
import os
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("TIINY_RESERVATIONS_DIR", "/tmp/tiiny_resv_test")

import reservations as R  # noqa: E402


@pytest.fixture(autouse=True)
def clean_state(tmp_path, monkeypatch):
    """Every test starts with an empty reservation file."""
    monkeypatch.setattr(R, "RESERVATIONS_DIR", tmp_path)
    monkeypatch.setattr(R, "RESERVATIONS_FILE", tmp_path / "reservations.json")
    monkeypatch.setattr(R, "TIINY_LOCKS_DIR", tmp_path / "locks")
    (tmp_path / "locks").mkdir()
    # Several tests below need a clock they control, and they install one
    # by assigning R._now directly. That assignment outlives the test:
    # in a single pytest process the next suite inherits the frozen
    # clock, and a frozen clock makes an expired reservation look live.
    # Put the real clock back when the test ends.
    real_now = R._now
    yield
    R._now = real_now


def test_starts_empty():
    assert R.active() == []


def test_reserve_returns_the_reservation():
    res, err = R.reserve(["tiiny-a"], "friendly", ttl=600, purpose="build")
    assert err == ""
    assert res is not None
    assert res["device"] == "tiiny-a"
    assert res["owner"] == "friendly"
    assert res["purpose"] == "build"
    assert res["expires_in"] == 600
    assert res["id"]


def test_a_reservation_blocks_another_agent():
    R.reserve(["tiiny-a"], "pax", ttl=600)
    res, err = R.reserve(["tiiny-a"], "friendly", ttl=60)
    assert res is None
    assert "already reserved" in err
    assert "pax" in err


def test_the_holder_may_reserve_its_own_box_again():
    """Re-reserving extends the holder's reservation rather than stacking.

    The same id comes back, because it is the same reservation: the holder
    is extending its claim, not making a second one. A box must not collect
    a stack of reservations from one agent.
    """
    first, _ = R.reserve(["tiiny-a"], "pax", ttl=600)
    second, err = R.reserve(["tiiny-a"], "pax", ttl=600, purpose="longer")
    assert second is not None
    assert err == ""
    assert second["id"] == first["id"]
    assert second["purpose"] == "longer"
    # One reservation, not two.
    assert len(R.active()) == 1


def test_reserving_two_boxes_is_all_or_nothing():
    R.reserve(["tiiny-b"], "pax", ttl=600)
    res, err = R.reserve(["tiiny-a", "tiiny-b"], "friendly", ttl=600)
    assert res is None
    assert "already reserved" in err
    # The box that WAS free must not have been taken.
    assert R.for_device("tiiny-a") is None
    assert R.for_device("tiiny-b")["owner"] == "pax"


def test_holder_recognises_only_itself():
    R.reserve(["tiiny-a"], "pax", ttl=600)
    assert R.holder("tiiny-a", "pax") is True
    assert R.holder("tiiny-a", "friendly") is False
    assert R.holder("tiiny-a", "") is False


def test_an_unheld_box_has_no_holder():
    assert R.holder("tiiny-a", "pax") is False


def test_release_needs_the_owner():
    res, _ = R.reserve(["tiiny-a"], "pax", ttl=600)
    ok, err = R.release(res["id"], "friendly")
    assert ok is False
    assert "belongs to pax" in err


def test_the_owner_can_release():
    res, _ = R.reserve(["tiiny-a"], "pax", ttl=600)
    ok, err = R.release(res["id"], "pax")
    assert ok is True
    assert "released" in err
    assert R.active() == []


def test_force_release_takes_it_from_anybody():
    """The operator's path: a crashed agent's box does not wait out its TTL."""
    res, _ = R.reserve(["tiiny-a"], "pax", ttl=600)
    ok, _ = R.release(res["id"], "friendly", force=True)
    assert ok is True
    assert R.active() == []


def test_an_expired_reservation_is_not_a_reservation():
    R.reserve(["tiiny-a"], "pax", ttl=600)
    # Age the file past its expiry.
    doc = R._read()
    for entry in doc["reservations"]:
        entry["expires"] = time.time() - 1
    R._write(doc)
    assert R.active() == []
    assert R.for_device("tiiny-a") is None
    # And the box is available again.
    res, _ = R.reserve(["tiiny-a"], "friendly", ttl=60)
    assert res is not None


def test_a_reservation_needs_an_owner():
    res, err = R.reserve(["tiiny-a"], "", ttl=600)
    assert res is None
    assert "owner" in err


def test_a_reservation_needs_a_device():
    res, err = R.reserve([], "friendly", ttl=600)
    assert res is None
    assert "device" in err


def test_ttl_is_bounded():
    """A day at most, half a minute at least."""
    res, _ = R.reserve(["tiiny-a"], "friendly", ttl=R.MAX_TTL * 10)
    assert res["expires_in"] <= R.MAX_TTL
    res2, _ = R.reserve(["tiiny-b"], "friendly", ttl=1)
    assert res2["expires_in"] >= R.MIN_TTL


def test_the_state_file_is_private():
    R.reserve(["tiiny-a"], "friendly", ttl=600)
    mode = R.RESERVATIONS_FILE.stat().st_mode & 0o777
    assert mode == 0o600


def _attempt_reserve(agent, results, index):
    """Worker for the concurrency test. At module level so spawn can pickle it."""
    import importlib

    # The module's own name differs between the flat tree, where it is
    # imported bare, and the installed package, where it is dotted.
    # Resolve against __package__ so the worker works in whichever form
    # it happens to be running in.
    name = f"{__package__}.reservations" if __package__ else "reservations"
    mod = importlib.import_module(name)
    res, err = mod.reserve(["tiiny-a"], agent, ttl=600)
    results[index] = bool(res)


def test_concurrent_reservations_do_not_both_win():
    """Two agents, one box, at the same moment: exactly one may have it.

    This is the case the lock exists for. Without it both can read an
    empty file and both write a reservation, and the box is then held by
    two agents who both believe they have it.
    """
    import multiprocessing

    results = multiprocessing.Array("i", 2)
    procs = [
        multiprocessing.Process(target=_attempt_reserve, args=("agent-a", results, 0)),
        multiprocessing.Process(target=_attempt_reserve, args=("agent-b", results, 1)),
    ]
    for p in procs:
        p.start()
    for p in procs:
        p.join(20)
    assert list(results).count(1) == 1, f"exactly one must win, got {list(results)}"


# ── Scheduled-start tests ──────────────────────────────────────────────────

BASE_TIME = 1765000000.0          # a fixed epoch to control all time


def test_holds_now_respects_starts_at():
    """A future reservation does NOT hold the box now; a live one DOES."""
    future = BASE_TIME + 3600       # 1 hour ahead
    past = BASE_TIME                # "now" for the live one
    live = {"created": past, "expires": past + 600, "starts_at": past}
    future_entry = {"created": past, "expires": future + 600,
                    "starts_at": future}
    # Mock _now to return our controlled time
    R._now = lambda: BASE_TIME
    assert R.holds_now(live) is True, "live reservation should hold now"
    assert R.holds_now(future_entry) is False, "future reservation should NOT hold now"


def test_different_devices_overlap_ok():
    """Two reservations on DIFFERENT devices with OVERLAPPING windows both succeed."""
    # Reserve tiiny-a now
    r1, _ = R.reserve(["tiiny-a"], "alice", ttl=600)
    assert r1 is not None
    # Reserve tiiny-a overlapping the same time window — must succeed
    r2, err = R.reserve(["tiiny-b"], "bob", ttl=600)
    assert r2 is not None, f"different devices should not conflict, but got: {err}"
    assert err == ""
    assert len(R.active()) == 2


def test_same_device_nonoverlap_ok():
    """Two reservations on the SAME device with NON-overlapping windows both succeed."""
    # We need to mock _now so we can specify starts_at precisely
    clock = [BASE_TIME]
    R._now = lambda: clock[0]

    # First: now → now+600 (expires at BASE_TIME+600)
    r1, _ = R.reserve(["tiiny-a"], "alice", ttl=600, starts_at=BASE_TIME)
    assert r1 is not None
    # Second: starts exactly where first ends — non-overlapping
    r2, err = R.reserve(
        ["tiiny-a"], "bob", ttl=600, starts_at=BASE_TIME + 600)
    assert r2 is not None, (
        f"non-overlapping windows should not conflict, but got: {err}")
    assert err == ""
    assert len(R.active()) == 2


def test_same_device_overlap_refused():
    """Two reservations on the SAME device with OVERLAPPING windows:
    the second is refused and the message names device + holder + window."""
    clock = [BASE_TIME]
    R._now = lambda: clock[0]

    r1, _ = R.reserve(["tiiny-a"], "alice", ttl=600, starts_at=BASE_TIME)
    assert r1 is not None

    r2, err = R.reserve(
        ["tiiny-a"], "bob", ttl=600,
        starts_at=BASE_TIME + 300)  # overlaps in the middle
    assert r2 is None
    assert "already reserved" in err
    assert "tiiny-a" in err
    assert "alice" in err


def test_scheduled_in_active():
    """A scheduled (future-start) reservation appears in active()."""
    clock = [BASE_TIME]
    R._now = lambda: clock[0]

    future = BASE_TIME + 3600
    r, _ = R.reserve(["tiiny-a"], "alice", ttl=600, starts_at=future)
    assert r is not None
    active = R.active()
    assert len(active) == 1
    assert active[0]["device"] == "tiiny-a"
    assert active[0]["owner"] == "alice"


def test_holder_extends_scheduled_expiry():
    """The holder may extend its own scheduled reservation and its expiry moves."""
    clock = [BASE_TIME]
    R._now = lambda: clock[0]

    future = BASE_TIME + 3600
    r1, _ = R.reserve(["tiiny-a"], "alice", ttl=600,
                       starts_at=future, purpose="first")
    assert r1 is not None
    assert r1["id"]

    # Extend with a new expiry window
    r2, err = R.reserve(
        ["tiiny-a"], "alice", ttl=1200,
        starts_at=future, purpose="extended")
    assert r2 is not None
    assert err == ""
    assert r2["id"] == r1["id"]  # same reservation, extended
    assert r2["purpose"] == "extended"
    # Expiry should be future + 1200
    assert r2["expires"] == future + 1200
    # Still only one live reservation
    assert len(R.active()) == 1


def test_public_state_scheduled_active_expired():
    """_public() reports scheduled / active / expired correctly."""
    clock = [BASE_TIME]
    R._now = lambda: clock[0]

    future = BASE_TIME + 3600
    r, _ = R.reserve(["tiiny-a"], "alice", ttl=600, starts_at=future)
    assert r is not None
    assert r["state"] == "scheduled"
    assert "starts_at" in r

    # Advance time past starts_at but before expires → active
    clock[0] = future + 1
    r = R.active()[0]
    assert r["state"] == "active"

    # Advance past expiry → expired
    clock[0] = r["expires"] + 1
    r = R.active()  # expired entries are not in active()
    assert len(r) == 0
    # Check via _read to get the raw entry
    doc = R._read()
    entry = doc["reservations"][0]
    p = R._public(entry)
    assert p["state"] == "expired"


def test_legacy_entry_no_starts_at():
    """An entry with no "starts_at" key (legacy shape) is treated as
    starting at "created" and still conflicts correctly."""
    clock = [BASE_TIME]
    R._now = lambda: clock[0]

    # Manually insert a legacy entry (no starts_at key)
    legacy = {
        "id": "legacy1",
        "device": "tiiny-a",
        "owner": "ancient",
        "purpose": "old job",
        "models": [],
        "created": BASE_TIME,
        "expires": BASE_TIME + 600,
    }
    doc = {"reservations": [legacy]}
    R._write(doc)

    # holds_now should treat it as starting at created (=now)
    assert R.holds_now(legacy) is True

    # A future reservation overlapping this window should be refused
    r, err = R.reserve(
        ["tiiny-a"], "newone", ttl=300,
        starts_at=BASE_TIME + 100)
    assert r is None
    assert "already reserved" in err
    assert "ancient" in err


def test_touching_windows_no_conflict():
    """Two touching windows (one ends exactly when the other starts) do NOT conflict."""
    clock = [BASE_TIME]
    R._now = lambda: clock[0]

    # First: BASE_TIME to BASE_TIME+600 (expires at +600)
    r1, _ = R.reserve(["tiiny-a"], "alice", ttl=600,
                       starts_at=BASE_TIME)
    assert r1 is not None

    # Second starts exactly where first expires — touching, NOT overlapping
    r2, err = R.reserve(
        ["tiiny-a"], "bob", ttl=600,
        starts_at=BASE_TIME + 600)
    assert r2 is not None, (
        f"touching windows should not conflict, got: {err}")
    assert err == ""
    assert len(R.active()) == 2


def test_a_multi_box_reservation_holds_every_box():
    """A reservation for two boxes must hold BOTH of them.

    The record stores `device` as a LIST for a multi-box booking, so any
    code that assumes a single string gets a list where it expected a
    name - and a list is unhashable, which is how the control panel
    started returning HTTP 500 the moment a multi-box reservation
    existed.
    """
    r, err = R.reserve(["tiiny-a", "tiiny-b"], "multi-agent", ttl=300)
    assert r is not None, err
    assert R.for_device("tiiny-a") is not None, "the ant must be held"
    assert R.for_device("tiiny-b") is not None, "the octo must be held"
    assert R.for_device("tiiny-other") is None, "an unrelated box must be free"
    pub = [e for e in R.active() if e["id"] == r["id"]][0]
    assert pub["devices"] == ["tiiny-a", "tiiny-b"], pub
    assert R.entry_devices(pub) == ["tiiny-a", "tiiny-b"], pub


def test_entry_devices_handles_both_shapes():
    """One normalizer, so every caller sees the same list."""
    assert R.entry_devices({"device": "tiiny-a"}) == ["tiiny-a"]
    assert R.entry_devices({"device": ["tiiny-a", "tiiny-b"]}) == ["tiiny-a", "tiiny-b"]
    assert R.entry_devices({"devices": ["tiiny-b"], "device": "tiiny-b"}) == ["tiiny-b"]
    assert R.entry_devices({}) == []
    assert R.entry_devices({"device": None}) == []
