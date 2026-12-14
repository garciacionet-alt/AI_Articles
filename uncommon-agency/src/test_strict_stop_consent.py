#!/usr/bin/env python3
"""Tests for Strict Keep-Resident direct-stop refusal and consent verification.

Covers:
1. Direct stop of strict keep-resident model without consent returns 409 strict_keep_resident.
2. Direct stop of strict keep-resident model with consent=True and agent admin scope returns 403.
3. Direct stop of strict keep-resident model with consent=True and panel/master scope succeeds.
4. Stop of convenience or none model does not require consent.
"""

import json
import threading
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

import agent_registry
import gateway
import lan_keys
import mesh as M
import reservations


@pytest.fixture()
def rig(tmp_path, monkeypatch):
    """Real gateway.Handler with temporary stores and mocked mesh."""
    monkeypatch.setattr(gateway, "EXPOSED", False)
    master_key = "master-secret-key-12345"
    key_file = tmp_path / "gateway_key"
    key_file.write_text(master_key + "\n")
    monkeypatch.setattr(gateway, "KEY_FILE", str(key_file))

    monkeypatch.setattr(lan_keys, "keys_path", lambda: tmp_path / "device_keys.json")
    monkeypatch.setattr(lan_keys, "audit_path", lambda: tmp_path / "lan_audit.jsonl")
    monkeypatch.setattr(agent_registry, "agent_keys_path", lambda: tmp_path / "agent_keys.json")
    monkeypatch.setattr(agent_registry, "agent_audit_path", lambda: tmp_path / "agent_audit.jsonl")

    (tmp_path / "locks").mkdir(exist_ok=True)
    monkeypatch.setattr(reservations, "RESERVATIONS_DIR", tmp_path)
    monkeypatch.setattr(reservations, "RESERVATIONS_FILE", tmp_path / "reservations.json")
    monkeypatch.setattr(reservations, "TIINY_LOCKS_DIR", tmp_path / "locks")

    # Build targets with different keep_resident modes
    t_strict = M.Target(
        id="tiiny-strict",
        kind="tiiny",
        base_url="http://198.51.100.100/v1",
        admin_url="http://198.51.100.100",
        keep_resident=["Qwen/Qwen4-35B-A3B"],
        keep_resident_mode="strict",
    )
    t_conv = M.Target(
        id="tiiny-conv",
        kind="tiiny",
        base_url="http://198.51.100.101/v1",
        admin_url="http://198.51.100.101",
        keep_resident=["Qwen/Qwen3.6-35B-A3B"],
        keep_resident_mode="convenience",
    )
    t_none = M.Target(
        id="tiiny-none",
        kind="tiiny",
        base_url="http://198.51.100.102/v1",
        admin_url="http://198.51.100.102",
        keep_resident=[],
        keep_resident_mode="none",
    )

    mesh_obj = M.Mesh.__new__(M.Mesh)
    mesh_obj.config_path = str(tmp_path / "config.json")
    mesh_obj.raw = {"targets": {}}
    mesh_obj.targets = [t_strict, t_conv, t_none]
    mesh_obj.by_id = {t.id: t for t in mesh_obj.targets}
    mesh_obj.policy = {}
    mesh_obj.defaults = {}
    mesh_obj.disabled_targets = []
    mesh_obj.agent = ""
    mesh_obj._leases = {}
    mesh_obj._default_lease = 300
    mesh_obj._catalogue_cache = None
    mesh_obj._find_cache = None

    monkeypatch.setattr(gateway, "_load_mesh", lambda: mesh_obj)

    # Stub appliance HTTP calls
    calls = []
    def _fake_request(url, *args, **kwargs):
        calls.append(url)
        return (200, {"ok": True, "status": "stopped"}, {})

    monkeypatch.setattr(M, "_request", _fake_request)

    server = ThreadingHTTPServer(("127.0.0.1", 0), gateway.Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        yield {
            "port": port,
            "master_key": master_key,
            "mesh": mesh_obj,
            "calls": calls,
            "tmp_path": tmp_path,
        }
    finally:
        server.shutdown()
        server.server_close()


def _call(port, method, path, key=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = Request(f"http://127.0.0.1:{port}{path}", data=data,
                  headers=headers, method=method)
    try:
        with urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}


def _agent_key(scopes, label=""):
    uid = label or ("agent-%s" % "-".join(scopes))
    row = agent_registry.issue(f"{uid}-{uuid.uuid4().hex[:8]}",
                               "test-owner", list(scopes), [])
    return row["key"]


# --- Direct mesh.lifecycle unit tests ---

def test_direct_stop_strict_keep_resident_without_consent_returns_409(rig):
    m = rig["mesh"]
    res = m.lifecycle("tiiny-strict", "Qwen/Qwen4-35B-A3B", "stop", consent=False)
    assert res["ok"] is False
    assert res["status"] == 409
    assert res["reason"] == "strict_keep_resident"
    assert res["target"] == "tiiny-strict"
    assert res["model"] == "Qwen/Qwen4-35B-A3B"
    assert res["error"] == (
        "cannot stop 'Qwen/Qwen4-35B-A3B' on tiiny-strict: it is configured as "
        "Strict Keep Resident and cannot be stopped without explicit user consent"
    )
    assert res["hint"] == (
        "explicit user consent (consent=true with panel or master credential) is "
        "required to stop a strict keep-resident model"
    )


def test_direct_stop_strict_keep_resident_with_consent_succeeds(rig):
    m = rig["mesh"]
    res = m.lifecycle("tiiny-strict", "Qwen/Qwen4-35B-A3B", "stop", consent=True)
    assert res["ok"] is True
    assert res["status"] == 200
    assert res["target"] == "tiiny-strict"
    assert res["model"] == "Qwen/Qwen4-35B-A3B"


def test_direct_stop_convenience_or_none_model_does_not_require_consent(rig):
    m = rig["mesh"]

    # Convenience mode target with keep_resident model: stop without consent succeeds
    res_conv = m.lifecycle("tiiny-conv", "Qwen/Qwen3.6-35B-A3B", "stop", consent=False)
    assert res_conv["ok"] is True
    assert res_conv["status"] == 200

    # None mode target: stop without consent succeeds
    res_none = m.lifecycle("tiiny-none", "any-model", "stop", consent=False)
    assert res_none["ok"] is True
    assert res_none["status"] == 200

    # Strict mode target, but stopping a model NOT in keep_resident: succeeds without consent
    res_non_keep = m.lifecycle("tiiny-strict", "some-other-model", "stop", consent=False)
    assert res_non_keep["ok"] is True
    assert res_non_keep["status"] == 200


# --- Gateway HTTP endpoint tests ---

def test_gateway_stop_strict_without_consent_returns_409(rig):
    port = rig["port"]
    master_key = rig["master_key"]

    # Master calling stop without consent returns 409 strict_keep_resident
    status, body = _call(
        port, "POST", "/mesh/lifecycle", master_key,
        {"action": "stop", "target": "tiiny-strict", "model": "Qwen/Qwen4-35B-A3B"}
    )
    assert status == 409
    assert body["ok"] is False
    assert body["reason"] == "strict_keep_resident"
    assert body["target"] == "tiiny-strict"
    assert body["model"] == "Qwen/Qwen4-35B-A3B"
    assert "Strict Keep Resident and cannot be stopped without explicit user consent" in body["error"]


def test_gateway_stop_strict_agent_admin_with_consent_returns_403(rig):
    port = rig["port"]
    # Agent token with only admin scope (cannot supply user consent)
    agent_key = _agent_key(["admin"], label="admin-agent")

    status, body = _call(
        port, "POST", "/mesh/lifecycle", agent_key,
        {
            "action": "stop",
            "target": "tiiny-strict",
            "model": "Qwen/Qwen4-35B-A3B",
            "consent": True,
        }
    )
    assert status == 403
    assert "forbidden" in str(body).lower() or "cannot consent" in str(body).lower()


def test_gateway_stop_strict_master_with_consent_succeeds(rig):
    port = rig["port"]
    master_key = rig["master_key"]

    status, body = _call(
        port, "POST", "/mesh/lifecycle", master_key,
        {
            "action": "stop",
            "target": "tiiny-strict",
            "model": "Qwen/Qwen4-35B-A3B",
            "consent": True,
        }
    )
    assert status == 200
    assert body["ok"] is True
    assert body["target"] == "tiiny-strict"
    assert body["model"] == "Qwen/Qwen4-35B-A3B"


def test_gateway_stop_strict_panel_scope_with_consent_succeeds(rig):
    port = rig["port"]
    # Token with both admin (required to call /mesh/lifecycle) and panel scope
    panel_key = _agent_key(["admin", "panel"], label="panel-user")

    status, body = _call(
        port, "POST", "/mesh/lifecycle", panel_key,
        {
            "action": "stop",
            "target": "tiiny-strict",
            "model": "Qwen/Qwen4-35B-A3B",
            "consent": True,
        }
    )
    assert status == 200
    assert body["ok"] is True
    assert body["target"] == "tiiny-strict"
    assert body["model"] == "Qwen/Qwen4-35B-A3B"


def test_gateway_stop_convenience_or_none_does_not_require_consent(rig):
    port = rig["port"]
    agent_key = _agent_key(["admin"], label="agent-admin")

    # Stop convenience model without consent -> 200
    status, body = _call(
        port, "POST", "/mesh/lifecycle", agent_key,
        {
            "action": "stop",
            "target": "tiiny-conv",
            "model": "Qwen/Qwen3.6-35B-A3B",
        }
    )
    assert status == 200
    assert body["ok"] is True


    # Stop model on none-mode target without consent -> 200
    status, body = _call(
        port, "POST", "/mesh/lifecycle", agent_key,
        {
            "action": "stop",
            "target": "tiiny-none",
            "model": "any-model",
        }
    )
    assert status == 200
    assert body["ok"] is True
