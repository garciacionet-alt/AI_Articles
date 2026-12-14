"""Tests for the panel upgrade endpoints and safety contract.

All external dependencies (PyPI, pip/pipx, launchctl, backups) are mocked.
Exercises the real gateway.Handler over a real loopback socket with real
scoped keys from agent_registry.
"""

from __future__ import annotations

import importlib
import json
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import agent_registry  # noqa: E402
import gateway  # noqa: E402
import lan_keys  # noqa: E402
import mesh as M  # noqa: E402
import reservations  # noqa: E402


def _upgrade_mod():
    return gateway._load_upgrade()


@pytest.fixture()
def rig(tmp_path, monkeypatch):
    """Live gateway.Handler bound to ephemeral loopback port with scratch stores."""
    monkeypatch.setattr(gateway, "EXPOSED", False)
    monkeypatch.setattr(gateway, "KEY_FILE", str(tmp_path / "gateway_key"))
    monkeypatch.setattr(lan_keys, "keys_path", lambda: tmp_path / "device_keys.json")
    monkeypatch.setattr(lan_keys, "audit_path", lambda: tmp_path / "lan_audit.jsonl")
    monkeypatch.setattr(agent_registry, "agent_keys_path", lambda: tmp_path / "agent_keys.json")
    monkeypatch.setattr(agent_registry, "agent_audit_path", lambda: tmp_path / "agent_audit.jsonl")
    (tmp_path / "locks").mkdir()
    monkeypatch.setattr(reservations, "RESERVATIONS_DIR", tmp_path)
    monkeypatch.setattr(reservations, "RESERVATIONS_FILE", tmp_path / "reservations.json")
    monkeypatch.setattr(reservations, "TIINY_LOCKS_DIR", tmp_path / "locks")

    # The upgrade module resolves the PACKAGE reservations module
    # (``from . import reservations``), so patching the flat-tree module alone
    # left the busy-check reading this machine's LIVE reservation store. The
    # upgrade endpoint then refused with 409 whenever any cron reservation was
    # unexpired — the suite failed on a busy box and passed on an idle one.
    # Patch the package module too, so the rig is hermetic.
    for mod_name in ("uncommon_agency.reservations",):
        try:
            pkg_res = importlib.import_module(mod_name)
        except Exception:  # noqa: BLE001
            pkg_res = None
        if pkg_res is not None:
            monkeypatch.setattr(pkg_res, "RESERVATIONS_DIR", tmp_path)
            monkeypatch.setattr(pkg_res, "RESERVATIONS_FILE", tmp_path / "reservations.json")
            monkeypatch.setattr(pkg_res, "TIINY_LOCKS_DIR", tmp_path / "locks")

    # Ensure no ambient in-flight slots leak into busy checks. The check reads
    # BOTH the flat-tree module and the package module, so both are cleared.
    with M._INFLIGHT_GUARD:
        M._INFLIGHT.clear()
    try:
        pkg_mesh = importlib.import_module("uncommon_agency.mesh")
    except Exception:  # noqa: BLE001
        pkg_mesh = None
    if pkg_mesh is not None:
        with pkg_mesh._INFLIGHT_GUARD:
            pkg_mesh._INFLIGHT.clear()

    server = ThreadingHTTPServer(("127.0.0.1", 0), gateway.Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        yield port, tmp_path
    finally:
        server.shutdown()
        server.server_close()


def _call(port: int, method: str, path: str, key: str | None = None, body=None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as err:
        raw = err.read().decode("utf-8", "replace")
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {"raw": raw}
        return err.code, payload


def _issue(scopes: list[str]) -> str:
    import uuid
    uid = f"upg-test-{'-'.join(scopes)}-{uuid.uuid4().hex[:8]}"
    return agent_registry.issue(uid, "test-owner", list(scopes), [])["key"]


def test_upgrade_status_is_local_only_and_never_hits_pypi(rig, monkeypatch):
    port, _ = rig
    upg = _upgrade_mod()

    def _boom(*_a, **_kw):
        raise AssertionError("GET /mesh/upgrade/status must never contact PyPI")

    monkeypatch.setattr(upg, "_read_pypi", _boom)
    status, data = _call(port, "GET", "/mesh/upgrade/status")
    assert status == 200
    assert data["ok"] is True
    assert data["current_version"] == gateway._version()
    assert data["auto_upgrade"] is False
    assert data["telemetry"] is False
    assert data["busy"]["allowed"] is True


def test_upgrade_check_requires_panel_or_master_scope(rig, monkeypatch):
    port, _ = rig
    upg = _upgrade_mod()
    monkeypatch.setattr(upg, "_read_pypi", lambda v=None: {
        "info": {"version": "9.9.9", "project_urls": {}}
    })
    monkeypatch.setattr(upg, "_url_contains_version", lambda url, ver: False)

    # Non-panel agent scopes are refused with 403.
    for scopes in (["read"], ["route"], ["admin"], ["reserve"]):
        key = _issue(scopes)
        st, _ = _call(port, "POST", "/mesh/upgrade/check", key=key, body={})
        assert st == 403, f"scopes {scopes} must be forbidden on /mesh/upgrade/check (got {st})"

    # Panel scope succeeds.
    panel_key = _issue(["read", "panel"])
    st, data = _call(port, "POST", "/mesh/upgrade/check", key=panel_key, body={})
    assert st == 200
    assert data["ok"] is True
    assert data["available"] is True
    assert data["latest"] == "9.9.9"
    assert data["release_notes"]["verified"] is False
    assert data["release_notes"]["url"] is None
    assert "9.9.9" in data["rollback_preview"] or gateway._version() in data["rollback_preview"]
    assert data["auto_upgrade"] is False


def test_release_notes_link_only_returned_when_verified(rig, monkeypatch):
    port, _ = rig
    upg = _upgrade_mod()
    url = "https://github.com/example/uncommon-agency/releases/tag/v9.9.9"
    monkeypatch.setattr(upg, "_read_pypi", lambda v=None: {
        "info": {
            "version": "9.9.9",
            "project_urls": {"Release Notes": url},
        }
    })
    monkeypatch.setattr(upg, "_url_contains_version", lambda u, ver: u == url and ver == "9.9.9")

    panel_key = _issue(["read", "panel"])
    st, data = _call(port, "POST", "/mesh/upgrade/check", key=panel_key, body={})
    assert st == 200
    assert data["release_notes"]["verified"] is True
    assert data["release_notes"]["url"] == url


def test_upgrade_apply_requires_explicit_confirmation_and_panel_scope(rig):
    port, _ = rig
    admin_key = _issue(["admin"])
    st, _ = _call(port, "POST", "/mesh/upgrade/apply", key=admin_key,
                  body={"target": "9.9.9", "confirm": True})
    assert st == 403

    panel_key = _issue(["read", "panel"])
    st, data = _call(port, "POST", "/mesh/upgrade/apply", key=panel_key,
                     body={"target": "9.9.9", "confirm": False})
    assert st == 400
    assert "confirm" in data["error"].lower()

    st, data = _call(port, "POST", "/mesh/upgrade/apply", key=panel_key,
                     body={"target": "9.9.9; rm -rf /", "confirm": True})
    assert st == 400
    assert "invalid target version" in data["error"].lower()


def test_upgrade_apply_refuses_when_reservation_or_inflight_active(rig, monkeypatch):
    port, _ = rig
    upg = _upgrade_mod()
    panel_key = _issue(["read", "panel"])

    # Active reservation -> 409 naming owner and device.
    monkeypatch.setattr(upg, "_get_active", lambda: [
        {"owner": "agent-alpha", "device": "box-1", "expires": time.time() + 300}
    ])
    st, data = _call(port, "POST", "/mesh/upgrade/apply", key=panel_key,
                     body={"target": "9.9.9", "confirm": True})
    assert st == 409
    assert data["reason"] == "busy"
    assert any("agent-alpha" in a and "box-1" in a for a in data["active"])

    # Clear reservations, inject an active in-flight request -> 409.
    monkeypatch.setattr(upg, "_get_active", lambda: [])
    with M._INFLIGHT_GUARD:
        M._INFLIGHT["box-1/chat-model"] = 2
    try:
        st, data = _call(port, "POST", "/mesh/upgrade/apply", key=panel_key,
                         body={"target": "9.9.9", "confirm": True})
        assert st == 409
        assert any("in-flight" in a and "box-1/chat-model" in a for a in data["active"])
    finally:
        with M._INFLIGHT_GUARD:
            M._INFLIGHT.clear()


def test_upgrade_apply_aborts_if_backup_fails(rig, monkeypatch):
    port, _ = rig
    upg = _upgrade_mod()
    panel_key = _issue(["read", "panel"])

    def _fail_backup():
        raise OSError("disk full")

    monkeypatch.setattr(upg, "backup_metadata", _fail_backup)
    st, data = _call(port, "POST", "/mesh/upgrade/apply", key=panel_key,
                     body={"target": "9.9.9", "confirm": True})
    assert st == 500
    assert data["reason"] == "backup_failed"
    assert "disk full" in data["error"]


def test_upgrade_apply_deployed_gateway_returns_honest_exact_command_and_no_secrets(rig, tmp_path, monkeypatch):
    port, _ = rig
    upg = _upgrade_mod()
    panel_key = _issue(["read", "panel"])
    master_key = gateway._key()
    bdir = tmp_path / "backup-snap"
    bdir.mkdir()

    monkeypatch.setattr(upg, "backup_metadata", lambda: {
        "backup_path": str(bdir), "files": ["config.json"], "files_count": 1
    })
    monkeypatch.setattr(upg, "detect_install_method", lambda: {
        "method": "venv", "pipx_path": None, "venv_path": "/opt/ua-venv"
    })
    monkeypatch.setattr(upg, "gateway_restart_plan", lambda target, cur: {
        "mode": "deployed",
        "jobs": [{"label": "ai.tiiny.mesh.gateway", "plist": "/tmp/p.plist", "command": []}],
        "package_dir": "/opt/ua-venv/lib/python3.11/site-packages",
        "restart_labels": [],
    })

    st, data = _call(port, "POST", "/mesh/upgrade/apply", key=panel_key,
                     body={"target": "9.9.9", "confirm": True})
    assert st == 200
    assert data["ok"] is True
    assert data["mode"] == "exact_command"
    assert "9.9.9" in data["command"]
    assert data["backup"]["backup_path"] == str(bdir)
    assert data["previous_version"] == gateway._version()
    assert gateway._version() in data["rollback"]
    assert str(bdir) in data["rollback"]
    assert "launchctl kickstart" in data["restart_step"]
    # Zero key material in response payload.
    blob = json.dumps(data)
    assert panel_key not in blob
    assert master_key not in blob


def test_execute_panel_upgrade_package_managed_verifies_version_and_surfaces_rollback_on_mismatch(tmp_path):
    upg = _upgrade_mod()
    bdir = tmp_path / "backup-pkg"
    bdir.mkdir()
    ran_cmds = []
    restarted = []

    res_ok = upg.execute_panel_upgrade(
        "0.11.0",
        current="0.10.28",
        reservations_fn=lambda: [],
        locks_fn=lambda: [],
        inflight_fn=lambda: [],
        backup_fn=lambda: {"backup_path": str(bdir), "files_count": 3},
        method_fn=lambda: {"method": "pipx", "pipx_path": "/usr/local/bin/pipx", "venv_path": None},
        plan_fn=lambda t, c: {"mode": "package", "jobs": [], "package_dir": "/p",
                              "restart_labels": ["ai.tiiny.mesh.gateway"]},
        run_fn=lambda cmd: (ran_cmds.append(cmd) or SimpleNamespace(returncode=0, stdout="ok", stderr="")),
        restart_fn=lambda lbl: (restarted.append(lbl) or (True, f"restarted {lbl}")),
        verify_fn=lambda url, ver: (True, {"ok": True, "version": ver}),
    )
    assert res_ok["ok"] is True
    assert res_ok["mode"] == "upgraded"
    assert res_ok["running_version"] == "0.11.0"
    assert ran_cmds == [["pipx", "upgrade", "uncommon-agency==0.11.0"]]
    assert restarted == ["ai.tiiny.mesh.gateway"]
    assert "0.10.28" in res_ok["rollback"]

    # If health reports old version, must report failure and surface rollback immediately.
    res_bad = upg.execute_panel_upgrade(
        "0.11.0",
        current="0.10.28",
        reservations_fn=lambda: [],
        locks_fn=lambda: [],
        inflight_fn=lambda: [],
        backup_fn=lambda: {"backup_path": str(bdir), "files_count": 3},
        method_fn=lambda: {"method": "venv", "pipx_path": None, "venv_path": "/opt/venv"},
        plan_fn=lambda t, c: {"mode": "package", "jobs": [], "package_dir": "/p",
                              "restart_labels": ["ai.tiiny.mesh.gateway"]},
        run_fn=lambda cmd: SimpleNamespace(returncode=0, stdout="ok", stderr=""),
        restart_fn=lambda lbl: (True, f"restarted {lbl}"),
        verify_fn=lambda url, ver: (False, {"error": "the running gateway is 0.10.28, not 0.11.0"}),
    )
    assert res_bad["ok"] is False
    assert res_bad["mode"] == "verify_failed"
    assert "0.10.28" in res_bad["rollback"]
    assert str(bdir) in res_bad["rollback"]
