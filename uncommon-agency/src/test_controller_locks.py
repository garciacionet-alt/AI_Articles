"""Tests for controller-lock aggregation in reservations.py.

The controller lock is a separate persistence layer from the mesh's own
reservation store.  This suite verifies that the mesh sees and correctly
enforces controller holds.
"""

import json
import time
from pathlib import Path

import pytest

import sys
from pathlib import Path as _P

sys.path.insert(0, str(_P(__file__).resolve().parent.parent))
import reservations as R  # noqa: E402


@pytest.fixture(autouse=True)
def _setup(tmp_path, monkeypatch):
    """Every test gets a clean empty directory for lock files."""
    locks_dir = tmp_path / "locks"
    locks_dir.mkdir()
    resv_dir = tmp_path / "resv"
    resv_dir.mkdir()
    monkeypatch.setattr(R, "TIINY_LOCKS_DIR", locks_dir)
    monkeypatch.setattr(R, "RESERVATIONS_DIR", resv_dir)
    monkeypatch.setattr(R, "RESERVATIONS_FILE", resv_dir / "reservations.json")
    yield


def _write_lock(dir: Path, name: str, payload: dict) -> None:
    (dir / name).write_text(json.dumps(payload, indent=2))


def _now() -> float:
    return time.time()


# ── test helpers ──────────────────────────────────────────────────────────


FUTURE = lambda: _now() + 600
PAST = lambda: _now() - 100


# ── 9 required tests ────────────────────────────────────────────────────


def test_1_held_lock_makes_for_device_non_empty(tmp_path):
    """A held, unexpired lock on tiiny-a makes
    for_device('tiiny-a') non-empty."""
    _write_lock(
        R.TIINY_LOCKS_DIR, "tiiny-lock-tiiny-a.json",
        {
            "state": "held",
            "owner": "lock-agent",
            "task": "a research job",
            "models": ["Qwen/Qwen3.6-35B-A3B"],
            "created": _now(),
            "expires": _now() + 600,
            "pid": 12345,
        },
    )
    result = R.for_device("tiiny-a")
    assert result is not None
    assert result["owner"] == "lock-agent"
    assert result["purpose"] == "a research job"


def test_2_expired_lock_does_not_hold():
    """An expired lock does NOT hold the device."""
    _write_lock(
        R.TIINY_LOCKS_DIR, "tiiny-lock-tiiny-a.json",
        {
            "state": "held",
            "owner": "dead-agent",
            "task": "old job",
            "models": [],
            "created": _now() - 2000,
            "expires": _now() - 100,
            "pid": 999,
        },
    )
    assert R.for_device("tiiny-a") is None


def test_3_released_lock_does_not_hold():
    """A released lock does NOT hold the device."""
    _write_lock(
        R.TIINY_LOCKS_DIR, "tiiny-lock-tiiny-a.json",
        {
            "state": "released",
            "owner": "former-agent",
            "task": "finished job",
            "models": [],
            "created": _now() - 2000,
            "pid": 777,
        },
    )
    assert R.for_device("tiiny-a") is None


def test_4_device_less_fallback_is_ignored():
    """The device-less 'tiiny-lock.json' is ignored for
    device-level blocking."""
    _write_lock(
        R.TIINY_LOCKS_DIR, "tiiny-lock.json",
        {
            "state": "held",
            "owner": "ghost",
            "task": "fallback",
            "models": [],
            "created": _now(),
            "expires": _now() + 9999,
            "pid": 0,
        },
    )
    # No device can be attributed from this file
    assert R.for_device("ghost") is None


def test_5_mesh_reservation_wins_over_controller_lock():
    """The mesh's own reservation still holds and wins over a
    controller lock on the same device."""
    # Write a controller lock
    _write_lock(
        R.TIINY_LOCKS_DIR, "tiiny-lock-tiiny-a.json",
        {
            "state": "held",
            "owner": "controller-agent",
            "task": "local lock task",
            "models": [],
            "created": _now(),
            "expires": _now() + 600,
            "pid": 1111,
        },
    )
    # Also write a mesh reservation for the same device
    R._write({
        "reservations": [{
            "id": "mesh001",
            "device": "tiiny-a",
            "devices": ["tiiny-a"],
            "owner": "mesh-agent",
            "purpose": "mesh purpose",
            "models": ["M2"],
            "created": _now(),
            "starts_at": _now(),
            "expires": _now() + 600,
        }]
    })
    result = R.for_device("tiiny-a")
    assert result is not None
    assert result["owner"] == "mesh-agent"


def test_6_active_includes_controller_hold():
    """active() includes a controller hold."""
    _write_lock(
        R.TIINY_LOCKS_DIR, "tiiny-lock-tiiny-a.json",
        {
            "state": "held",
            "owner": "lock-agent",
            "task": "a task",
            "models": [],
            "created": _now(),
            "expires": _now() + 600,
            "pid": 5555,
        },
    )
    active_list = R.active()
    devices = [a.get("device") or "" for a in active_list]
    assert "tiiny-a" in devices or any(
        a.get("owner") == "lock-agent" for a in active_list
    ), "active() must include the controller hold"


def test_7_holder_reports_controller_owner():
    """holder(device, agent) reports the controller lock's owner."""
    _write_lock(
        R.TIINY_LOCKS_DIR, "tiiny-lock-tiiny-a.json",
        {
            "state": "held",
            "owner": "lock-owner",
            "task": "test",
            "models": [],
            "created": _now(),
            "expires": _now() + 600,
            "pid": 8888,
        },
    )
    assert R.holder("tiiny-a", "lock-owner") is True
    assert R.holder("tiiny-a", "other-agent") is False


def test_8_no_lock_files_unchanged():
    """With no lock files present, behaviour is unchanged."""
    locks_dir = R.TIINY_LOCKS_DIR
    assert not list(locks_dir.glob("tiiny-lock*.json"))
    assert R.for_device("tiiny-a") is None
    assert R.active() == []
    assert R.holder("tiiny-a", "anyone") is False


def test_9_corrupt_lock_file_ignored():
    """A corrupt / unparseable lock file is ignored and does not raise."""
    (R.TIINY_LOCKS_DIR / "tiiny-lock-tiiny-b.json").write_text(
        "this is not valid json{{{",
    )
    # Must not raise
    assert R.for_device("tiiny-b") is None
    assert R.active() == []
    assert R.controller_locks() == []
    assert R.holder("tiiny-b", "anyone") is False


# ── the lock must also BLOCK a new mesh reservation ─────────────────────
# The mesh's own store and the controller's lock files are ONE reservation
# store. A box another agent has locked cannot be reserved out from under
# it, or the mesh double-books a box that is already in use -- the exact
# collision the whole mechanism exists to prevent.


def _held_lock(device: str = "tiiny-a", owner: str = "screener-1") -> None:
    _write_lock(
        R.TIINY_LOCKS_DIR, f"tiiny-lock-{device}.json",
        {
            "state": "held",
            "owner": owner,
            "task": "screen pool.json",
            "models": ["Qwen/Qwen3.6-35B-A3B"],
            "created": _now(),
            "expires": FUTURE(),
        },
    )


def test_10_reserve_refuses_a_box_held_by_a_controller_lock():
    """A live controller lock blocks a reservation by another agent."""
    _held_lock()
    res, err = R.reserve(["tiiny-a"], "someone-else", ttl=600)
    assert res is None
    assert "locked" in err
    assert "screener-1" in err


def test_11_reserve_may_take_a_box_its_own_lock_holds():
    """An agent may reserve a box it already holds the lock on."""
    _held_lock(owner="screener-1")
    res, err = R.reserve(["tiiny-a"], "screener-1", ttl=600)
    assert res is not None, err


def test_12_reserve_ignores_an_expired_controller_lock():
    """A crashed agent's lock does not hold the box for ever."""
    _write_lock(
        R.TIINY_LOCKS_DIR, "tiiny-lock-tiiny-a.json",
        {
            "state": "held",
            "owner": "dead-agent",
            "task": "old job",
            "models": [],
            "created": PAST(),
            "expires": PAST(),
        },
    )
    res, err = R.reserve(["tiiny-a"], "someone-else", ttl=600)
    assert res is not None, err


def test_13_reserve_ignores_a_released_controller_lock():
    """A released lock holds nothing."""
    _write_lock(
        R.TIINY_LOCKS_DIR, "tiiny-lock-tiiny-a.json",
        {
            "state": "released",
            "owner": "former-agent",
            "task": "finished job",
            "models": [],
            "created": PAST(),
            "expires": FUTURE(),
            "released": _now(),
        },
    )
    res, err = R.reserve(["tiiny-a"], "someone-else", ttl=600)
    assert res is not None, err


def test_14_reserve_ignores_a_lock_on_another_box():
    """A lock on one box does not block a reservation for a different box."""
    _held_lock(device="tiiny-a", owner="screener-1")
    res, err = R.reserve(["tiiny-b"], "someone-else", ttl=600)
    assert res is not None, err


def test_15_reserve_may_renew_a_box_its_own_pid_suffixed_lock_holds():
    """A job may renew its own claim while its lock is live.

    The controller lock records the run as ``identity:pid`` and the mesh's
    own reservation records the stable identity alone, so the SAME job
    appears under two names in the one store. A plain equality test would
    refuse the renewal, the reservation would stop being refreshed, and it
    would lapse in the middle of the work it was taken for.
    """
    _held_lock(device="tiiny-a", owner="screener-1:4242")
    res, err = R.reserve(["tiiny-a"], "screener-1", ttl=600)
    assert res is not None, err
    assert res["owner"] == "screener-1"


def test_16_reserve_renewal_extends_the_existing_reservation():
    """A renewal extends the reservation it already holds, in place."""
    _held_lock(device="tiiny-a", owner="screener-1:4242")
    first, err = R.reserve(["tiiny-a"], "screener-1", ttl=600)
    assert first is not None, err
    second, err = R.reserve(["tiiny-a"], "screener-1", ttl=900)
    assert second is not None, err
    assert second["id"] == first["id"]
    assert second["expires"] >= first["expires"]
    assert len(R.active()) == 1


def test_17_reserve_still_refuses_another_agent_on_a_pid_suffixed_lock():
    """The pid suffix relaxes identity, it does not open the box up."""
    _held_lock(device="tiiny-a", owner="screener-1:4242")
    res, err = R.reserve(["tiiny-a"], "screener-2", ttl=600)
    assert res is None
    assert "locked" in err


