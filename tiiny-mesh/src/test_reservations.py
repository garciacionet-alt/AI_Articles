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
    yield


def test_starts_empty():
    assert R.active() == []


def test_reserve_returns_the_reservation():
    res, err = R.reserve(["tiiny-ant"], "friendly", ttl=600, purpose="build")
    assert err == ""
    assert res is not None
    assert res["device"] == "tiiny-ant"
    assert res["owner"] == "friendly"
    assert res["purpose"] == "build"
    assert res["expires_in"] == 600
    assert res["id"]


def test_a_reservation_blocks_another_agent():
    R.reserve(["tiiny-ant"], "pax", ttl=600)
    res, err = R.reserve(["tiiny-ant"], "friendly", ttl=60)
    assert res is None
    assert "already reserved" in err
    assert "pax" in err


def test_the_holder_may_reserve_its_own_box_again():
    """Re-reserving extends the holder's reservation rather than stacking.

    The same id comes back, because it is the same reservation: the holder
    is extending its claim, not making a second one. A box must not collect
    a stack of reservations from one agent.
    """
    first, _ = R.reserve(["tiiny-ant"], "pax", ttl=600)
    second, err = R.reserve(["tiiny-ant"], "pax", ttl=600, purpose="longer")
    assert second is not None
    assert err == ""
    assert second["id"] == first["id"]
    assert second["purpose"] == "longer"
    # One reservation, not two.
    assert len(R.active()) == 1


def test_reserving_two_boxes_is_all_or_nothing():
    R.reserve(["tiiny-octo"], "pax", ttl=600)
    res, err = R.reserve(["tiiny-ant", "tiiny-octo"], "friendly", ttl=600)
    assert res is None
    assert "already reserved" in err
    # The box that WAS free must not have been taken.
    assert R.for_device("tiiny-ant") is None
    assert R.for_device("tiiny-octo")["owner"] == "pax"


def test_holder_recognises_only_itself():
    R.reserve(["tiiny-ant"], "pax", ttl=600)
    assert R.holder("tiiny-ant", "pax") is True
    assert R.holder("tiiny-ant", "friendly") is False
    assert R.holder("tiiny-ant", "") is False


def test_an_unheld_box_has_no_holder():
    assert R.holder("tiiny-ant", "pax") is False


def test_release_needs_the_owner():
    res, _ = R.reserve(["tiiny-ant"], "pax", ttl=600)
    ok, err = R.release(res["id"], "friendly")
    assert ok is False
    assert "belongs to pax" in err


def test_the_owner_can_release():
    res, _ = R.reserve(["tiiny-ant"], "pax", ttl=600)
    ok, err = R.release(res["id"], "pax")
    assert ok is True
    assert "released" in err
    assert R.active() == []


def test_force_release_takes_it_from_anybody():
    """The operator's path: a crashed agent's box does not wait out its TTL."""
    res, _ = R.reserve(["tiiny-ant"], "pax", ttl=600)
    ok, _ = R.release(res["id"], "friendly", force=True)
    assert ok is True
    assert R.active() == []


def test_an_expired_reservation_is_not_a_reservation():
    R.reserve(["tiiny-ant"], "pax", ttl=600)
    # Age the file past its expiry.
    doc = R._read()
    for entry in doc["reservations"]:
        entry["expires"] = time.time() - 1
    R._write(doc)
    assert R.active() == []
    assert R.for_device("tiiny-ant") is None
    # And the box is available again.
    res, _ = R.reserve(["tiiny-ant"], "friendly", ttl=60)
    assert res is not None


def test_a_reservation_needs_an_owner():
    res, err = R.reserve(["tiiny-ant"], "", ttl=600)
    assert res is None
    assert "owner" in err


def test_a_reservation_needs_a_device():
    res, err = R.reserve([], "friendly", ttl=600)
    assert res is None
    assert "device" in err


def test_ttl_is_bounded():
    """A day at most, half a minute at least."""
    res, _ = R.reserve(["tiiny-ant"], "friendly", ttl=R.MAX_TTL * 10)
    assert res["expires_in"] <= R.MAX_TTL
    res2, _ = R.reserve(["tiiny-octo"], "friendly", ttl=1)
    assert res2["expires_in"] >= R.MIN_TTL


def test_the_state_file_is_private():
    R.reserve(["tiiny-ant"], "friendly", ttl=600)
    mode = R.RESERVATIONS_FILE.stat().st_mode & 0o777
    assert mode == 0o600


def _attempt_reserve(agent, results, index):
    """Worker for the concurrency test. At module level so spawn can pickle it."""
    import importlib

    mod = importlib.import_module("reservations")
    res, err = mod.reserve(["tiiny-ant"], agent, ttl=600)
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
