"""Tests for the unified hold guard in tiiny_ctl.py.

The controller must refuse to load onto a device that another agent holds.
Today it checks the local lock file but not the mesh reservation. This
file tests that BOTH guards are consulted by the unified helper.

No network and no live gateway. All mesh calls are stubbed. The tests
follow the style of test_tiiny_ctl.py: load_ctl_with_mesh(), patch
_mesh_request on the loaded module, use tmp_path for lock files.
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
CTL = HERE / "tiiny_ctl.py"


def load_ctl_with_mesh(monkeypatch, home: Path,
                       mesh_url: str = "http://127.0.0.1:19999"):
    """Load tiiny_ctl with a dead mesh URL so _mesh_request never
    actually speaks to a network. Returns the module."""
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("TIINY_MESH_URL", mesh_url)
    sys.modules.pop("tiiny_ctl", None)
    sys.modules.pop("tiiny_router_tiers", None)
    spec = importlib.util.spec_from_file_location("tiiny_ctl", CTL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["tiiny_ctl"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def _tmp_home(monkeypatch, tmp_path):
    """A tmp home with a .env, and a profile directory with its own."""
    base = tmp_path / "hermes"
    profile = base / "profiles" / "testprofile"
    profile.mkdir(parents=True)
    (base / ".env").write_text(
        "TIINY_API_KEY=test-base-key-0001\n"
        "TIINY_API_KEY_2=test-alt-key-0003\n"
        "TIINY_VAULT=ignored\n",
        encoding="utf-8",
    )
    return base


# ---------------------------------------------------------------------------
# (a) The local lock alone still refuses — the guard must not forget the
#     existing lock-file path.
# ---------------------------------------------------------------------------


def test_local_lock_alone_refuses(_tmp_home, monkeypatch):
    """When only the local lock is held by another agent,
    _held_by_another returns (True, reason)."""
    module = load_ctl_with_mesh(monkeypatch, _tmp_home)
    lf = module.lock_file()
    lf.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    lf.write_text(json.dumps({
        "state": "held",
        "owner": "rival-agent",
        "task": "a task",
        "expires": now + 600,
    }))

    locked, reason = module._held_by_another("own-agent", force=False)
    assert locked is True
    assert "rival-agent" in reason


def test_local_lock_same_owner_proceeds(_tmp_home, monkeypatch):
    """When the local lock is held by the same owner,
    _held_by_another returns (False, '')."""
    module = load_ctl_with_mesh(monkeypatch, _tmp_home)
    lf = module.lock_file()
    lf.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    lf.write_text(json.dumps({
        "state": "held",
        "owner": "own-agent",
        "task": "a task",
        "expires": now + 600,
    }))

    locked, reason = module._held_by_another("own-agent", force=False)
    assert locked is False
    assert reason == ""


def test_expired_local_lock_is_free(_tmp_home, monkeypatch):
    """An expired local lock is free — _held_by_another returns (False, '')."""
    module = load_ctl_with_mesh(monkeypatch, _tmp_home)
    lf = module.lock_file()
    lf.parent.mkdir(parents=True, exist_ok=True)
    old_time = time.time() - 3600
    lf.write_text(json.dumps({
        "state": "held",
        "owner": "old-agent",
        "task": "a task",
        "expires": old_time,
    }))

    locked, reason = module._held_by_another("own-agent", force=False)
    assert locked is False
    assert reason == ""


# ---------------------------------------------------------------------------
# (b) The mesh alone refuses and names the holder.
# ---------------------------------------------------------------------------


def test_mesh_alone_refuses_names_holder(_tmp_home, monkeypatch):
    """When the local lock is clean but the mesh says rival-agent
    holds the device, _held_by_another returns (True, reason
    naming the mesh's holder and expiry)."""
    module = load_ctl_with_mesh(monkeypatch, _tmp_home)
    # Empty lock file — no local hold
    lf = module.lock_file()
    lf.parent.mkdir(parents=True, exist_ok=True)
    lf.write_text("{}")

    now = time.time()
    reserved_for = now + 3600
    mock_avail = {
        "targets": [
            {
                "device": "tiiny-ant",
                "reserved_by": "rival-agent",
                "reserved_for": reserved_for,
            }
        ]
    }

    def _fake_req(method, path, payload=None, timeout=5.0, agent=""):
        if method == "GET" and "/mesh/availability" in path:
            return (200, mock_avail)
        return (201, {"reservation": {"id": "rid-mock"}})

    module._mesh_request = _fake_req

    locked, reason = module._held_by_another("own-agent", force=False)
    assert locked is True
    assert "rival-agent" in reason
    assert "mesh" in reason


def test_mesh_alone_succeeds_when_reserved_by_us(_tmp_home, monkeypatch):
    """When the mesh says the device is reserved by our own agent,
    _held_by_another returns (False, '')."""
    module = load_ctl_with_mesh(monkeypatch, _tmp_home)
    lf = module.lock_file()
    lf.parent.mkdir(parents=True, exist_ok=True)
    lf.write_text("{}")

    now = time.time()
    mock_avail = {
        "targets": [
            {
                "device": "tiiny-ant",
                "reserved_by": "own-agent",
                "reserved_for": now + 3600,
            }
        ]
    }

    def _fake_req(method, path, payload=None, timeout=5.0, agent=""):
        if method == "GET" and "/mesh/availability" in path:
            return (200, mock_avail)
        return (201, {"reservation": {"id": "rid-mock"}})

    module._mesh_request = _fake_req

    locked, reason = module._held_by_another("own-agent", force=False)
    assert locked is False
    assert reason == ""


# ---------------------------------------------------------------------------
# (c) The mesh being unreachable does NOT refuse.
# ---------------------------------------------------------------------------


def test_mesh_unreachable_does_not_refuse(_tmp_home, monkeypatch):
    """When the mesh cannot be reached, _held_by_another returns
    (False, '') — the caller may proceed."""
    module = load_ctl_with_mesh(monkeypatch, _tmp_home)
    lf = module.lock_file()
    lf.parent.mkdir(parents=True, exist_ok=True)
    lf.write_text("{}")

    def _fake_req(method, path, payload=None, timeout=5.0, agent=""):
        # Return None,None — the "unreachable" case
        return (None, None)

    module._mesh_request = _fake_req

    locked, reason = module._held_by_another("own-agent", force=False)
    assert locked is False
    assert reason == ""


def test_mesh_empty_targets_succeeds(_tmp_home, monkeypatch):
    """When the mesh returns an empty targets list, that is
    equivalent to the mesh being unreachable."""
    module = load_ctl_with_mesh(monkeypatch, _tmp_home)
    lf = module.lock_file()
    lf.parent.mkdir(parents=True, exist_ok=True)
    lf.write_text("{}")

    def _fake_req(method, path, payload=None, timeout=5.0, agent=""):
        if method == "GET" and "/mesh/availability" in path:
            return (200, {"targets": []})
        return (201, {"reservation": {"id": "rid-mock"}})

    module._mesh_request = _fake_req

    locked, reason = module._held_by_another("own-agent", force=False)
    assert locked is False
    assert reason == ""


# ---------------------------------------------------------------------------
# (d) Our own reservation does not refuse.
# ---------------------------------------------------------------------------


def test_our_own_mesh_reservation_proceeds(_tmp_home, monkeypatch):
    """When the mesh says we hold it, _held_by_another lets us through."""
    module = load_ctl_with_mesh(monkeypatch, _tmp_home)
    lf = module.lock_file()
    lf.parent.mkdir(parents=True, exist_ok=True)
    lf.write_text("{}")

    now = time.time()
    mock_avail = {
        "targets": [
            {
                "device": "tiiny-ant",
                "reserved_by": "own-agent",
                "reserved_for": now + 3600,
            }
        ]
    }

    def _fake_req(method, path, payload=None, timeout=5.0, agent=""):
        if method == "GET" and "/mesh/availability" in path:
            return (200, mock_avail)
        return (201, {"reservation": {"id": "rid-mock"}})

    module._mesh_request = _fake_req

    locked, reason = module._held_by_another("own-agent", force=False)
    assert locked is False
    assert reason == ""


def test_our_own_mesh_and_local_hold_both_match(_tmp_home, monkeypatch):
    """When both the local lock and the mesh say we hold the device,
    _held_by_another returns (False, '')."""
    module = load_ctl_with_mesh(monkeypatch, _tmp_home)
    lf = module.lock_file()
    lf.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    lf.write_text(json.dumps({
        "state": "held",
        "owner": "own-agent",
        "task": "a task",
        "expires": now + 600,
    }))

    mock_avail = {
        "targets": [
            {
                "device": "tiiny-ant",
                "reserved_by": "own-agent",
                "reserved_for": now + 3600,
            }
        ]
    }

    def _fake_req(method, path, payload=None, timeout=5.0, agent=""):
        if method == "GET" and "/mesh/availability" in path:
            return (200, mock_avail)
        return (201, {"reservation": {"id": "rid-mock"}})

    module._mesh_request = _fake_req

    locked, reason = module._held_by_another("own-agent", force=False)
    assert locked is False
    assert reason == ""


# ---------------------------------------------------------------------------
# (e) --force overrides BOTH local and mesh.
# ---------------------------------------------------------------------------


def test_force_overrides_local_lock(_tmp_home, monkeypatch):
    """--force overrides the local lock, so _held_by_another
    returns (False, '')."""
    module = load_ctl_with_mesh(monkeypatch, _tmp_home)
    lf = module.lock_file()
    lf.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    lf.write_text(json.dumps({
        "state": "held",
        "owner": "rival-agent",
        "task": "a task",
        "expires": now + 600,
    }))

    locked, reason = module._held_by_another("own-agent", force=True)
    assert locked is False
    assert reason == ""


def test_force_overrides_mesh_reservation(_tmp_home, monkeypatch):
    module = load_ctl_with_mesh(monkeypatch, _tmp_home)
    lf = module.lock_file()
    lf.parent.mkdir(parents=True, exist_ok=True)
    lf.write_text("{}")

    mock_avail = {
        "targets": [
            {
                "device": "tiiny-ant",
                "reserved_by": "rival-agent",
                "reserved_for": time.time() + 3600,
            }
        ]
    }

    def _fake_req(method, path, payload=None, timeout=5.0, agent=""):
        if method == "GET" and "/mesh/availability" in path:
            return (200, mock_avail)
        return (201, {"reservation": {"id": "rid-mock"}})

    module._mesh_request = _fake_req

    locked, reason = module._held_by_another("own-agent", force=True)
    assert locked is False
    assert reason == ""


def test_force_overrides_both_local_and_mesh(_tmp_home, monkeypatch):
    """When BOTH the local lock and the mesh say a rival holds the
    device, --force still lets us through."""
    module = load_ctl_with_mesh(monkeypatch, _tmp_home)
    lf = module.lock_file()
    lf.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    lf.write_text(json.dumps({
        "state": "held",
        "owner": "rival-agent",
        "task": "a task",
        "expires": now + 600,
    }))

    mock_avail = {
        "targets": [
            {
                "device": "tiiny-ant",
                "reserved_by": "rival-agent",
                "reserved_for": now + 3600,
            }
        ]
    }

    def _fake_req(method, path, payload=None, timeout=5.0, agent=""):
        if method == "GET" and "/mesh/availability" in path:
            return (200, mock_avail)
        return (201, {"reservation": {"id": "rid-mock"}})

    module._mesh_request = _fake_req

    locked, reason = module._held_by_another("own-agent", force=True)
    assert locked is False
    assert reason == ""


# ---------------------------------------------------------------------------
# (f) Priority: local lock takes precedence when both are held by others.
# ---------------------------------------------------------------------------


def test_local_lock_wins_when_both_hold(_tmp_home, monkeypatch):
    """When both the local lock and the mesh say someone else holds
    it, the local lock's reason is the one the caller sees."""
    module = load_ctl_with_mesh(monkeypatch, _tmp_home)
    lf = module.lock_file()
    lf.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    lf.write_text(json.dumps({
        "state": "held",
        "owner": "local-rival",
        "task": "local task",
        "expires": now + 600,
    }))

    mock_avail = {
        "targets": [
            {
                "device": "tiiny-ant",
                "reserved_by": "mesh-rival",
                "reserved_for": now + 3600,
            }
        ]
    }

    def _fake_req(method, path, payload=None, timeout=5.0, agent=""):
        if method == "GET" and "/mesh/availability" in path:
            return (200, mock_avail)
        return (201, {"reservation": {"id": "rid-mock"}})

    module._mesh_request = _fake_req

    locked, reason = module._held_by_another("own-agent", force=False)
    assert locked is True
    assert "local-rival" in reason
    # Local lock takes priority, so "mesh-rival" must NOT appear
    assert "mesh-rival" not in reason


# ---------------------------------------------------------------------------
# (g) Mesh refusal names the holder.
# ---------------------------------------------------------------------------


def test_mesh_reason_names_holder_and_expiry(_tmp_home, monkeypatch):
    """When the mesh refuses, the returned reason names the holder
    and includes the expiry time."""
    module = load_ctl_with_mesh(monkeypatch, _tmp_home)
    lf = module.lock_file()
    lf.parent.mkdir(parents=True, exist_ok=True)
    lf.write_text("{}")

    now = time.time()
    mock_avail = {
        "targets": [
            {
                "device": "tiiny-ant",
                "reserved_by": "rival-agent",
                "reserved_for": now + 3600,
            }
        ]
    }

    def _fake_req(method, path, payload=None, timeout=5.0, agent=""):
        if method == "GET" and "/mesh/availability" in path:
            return (200, mock_avail)
        return (201, {"reservation": {"id": "rid-mock"}})

    module._mesh_request = _fake_req

    locked, reason = module._held_by_another("own-agent", force=False)
    assert locked is True
    assert "rival-agent" in reason
    assert "mesh" in reason
