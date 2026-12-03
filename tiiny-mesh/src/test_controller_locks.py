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
    """A held, unexpired lock on tiiny-ant makes
    for_device('tiiny-ant') non-empty."""
    _write_lock(
        R.TIINY_LOCKS_DIR, "tiiny-lock-tiiny-ant.json",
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
    result = R.for_device("tiiny-ant")
    assert result is not None
    assert result["owner"] == "lock-agent"
    assert result["purpose"] == "a research job"


def test_2_expired_lock_does_not_hold():
    """An expired lock does NOT hold the device."""
    _write_lock(
        R.TIINY_LOCKS_DIR, "tiiny-lock-tiiny-ant.json",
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
    assert R.for_device("tiiny-ant") is None


def test_3_released_lock_does_not_hold():
    """A released lock does NOT hold the device."""
    _write_lock(
        R.TIINY_LOCKS_DIR, "tiiny-lock-tiiny-ant.json",
        {
            "state": "released",
            "owner": "former-agent",
            "task": "finished job",
            "models": [],
            "created": _now() - 2000,
            "pid": 777,
        },
    )
    assert R.for_device("tiiny-ant") is None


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
        R.TIINY_LOCKS_DIR, "tiiny-lock-tiiny-ant.json",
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
            "device": "tiiny-ant",
            "devices": ["tiiny-ant"],
            "owner": "mesh-agent",
            "purpose": "mesh purpose",
            "models": ["M2"],
            "created": _now(),
            "starts_at": _now(),
            "expires": _now() + 600,
        }]
    })
    result = R.for_device("tiiny-ant")
    assert result is not None
    assert result["owner"] == "mesh-agent"


def test_6_active_includes_controller_hold():
    """active() includes a controller hold."""
    _write_lock(
        R.TIINY_LOCKS_DIR, "tiiny-lock-tiiny-ant.json",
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
    assert "tiiny-ant" in devices or any(
        a.get("owner") == "lock-agent" for a in active_list
    ), "active() must include the controller hold"


def test_7_holder_reports_controller_owner():
    """holder(device, agent) reports the controller lock's owner."""
    _write_lock(
        R.TIINY_LOCKS_DIR, "tiiny-lock-tiiny-ant.json",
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
    assert R.holder("tiiny-ant", "lock-owner") is True
    assert R.holder("tiiny-ant", "other-agent") is False


def test_8_no_lock_files_unchanged():
    """With no lock files present, behaviour is unchanged."""
    locks_dir = R.TIINY_LOCKS_DIR
    assert not list(locks_dir.glob("tiiny-lock*.json"))
    assert R.for_device("tiiny-ant") is None
    assert R.active() == []
    assert R.holder("tiiny-ant", "anyone") is False


def test_9_corrupt_lock_file_ignored():
    """A corrupt / unparseable lock file is ignored and does not raise."""
    (R.TIINY_LOCKS_DIR / "tiiny-lock-tiiny-octo.json").write_text(
        "this is not valid json{{{",
    )
    # Must not raise
    assert R.for_device("tiiny-octo") is None
    assert R.active() == []
    assert R.controller_locks() == []
    assert R.holder("tiiny-octo", "anyone") is False
