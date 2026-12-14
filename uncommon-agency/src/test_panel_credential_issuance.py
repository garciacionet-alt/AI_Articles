"""Tests proving panel credential issuance and scope enforcement.

Proves:
1. An agent_registry key issued with read+panel can POST /mesh/config/keep_resident,
   /mesh/config/auto_restore, and /mesh/manifest/overrides.
2. An agent_registry key issued with only admin cannot mutate panel paths (403 Forbidden).
3. A lan_keys device key issued with admin cannot mutate panel paths (403 Forbidden).
4. Composition: a usable browser credential needs both read and panel (read to fetch
   panel data/models on an exposed gateway, panel to mutate config).
5. Immediate revocation: revoking a panel credential in agent_registry cuts off access.
"""

import json
import sys
import threading
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path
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


@pytest.fixture()
def rig(tmp_path, monkeypatch):
    """A real gateway.Handler with isolated test stores and config."""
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

    cfg_file = tmp_path / "config.json"
    cfg_data = {
        "targets": {
            "tiiny-test": {
                "id": "tiiny-test",
                "kind": "tiiny",
                "base_url": "http://127.0.0.1:9999",
                "keep_resident": [],
            }
        },
        "auto_restore": True,
    }
    cfg_file.write_text(json.dumps(cfg_data, indent=2))
    monkeypatch.setattr(gateway, "CONFIG", str(cfg_file))
    monkeypatch.setattr(M, "catalogue", lambda target: {"models": []})

    server = ThreadingHTTPServer(("127.0.0.1", 0), gateway.Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        yield port, tmp_path
    finally:
        server.shutdown()
        server.server_close()


def _call(port, method, path, key=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": "Bearer %s" % key} if key else {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = Request("http://127.0.0.1:%d%s" % (port, path), data=data,
                  headers=headers, method=method)
    try:
        with urlopen(req, timeout=10) as r:
            content = r.read().decode()
            try:
                return r.status, json.loads(content or "{}")
            except Exception:
                return r.status, {"raw": content}
    except HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:
            return e.code, {}


def test_agent_registry_read_panel_key_can_post_keep_resident(rig):
    """An agent_registry key issued with read+panel can POST /mesh/config/keep_resident."""
    port, _ = rig
    row = agent_registry.issue(
        f"panel-user-{uuid.uuid4().hex[:8]}", "test-owner", ["read", "panel"]
    )
    key = row["key"]

    status, resp = _call(
        port, "POST", "/mesh/config/keep_resident", key,
        {"target": "tiiny-test", "models": []}
    )
    assert status == 200, f"read+panel key must succeed on keep_resident: {resp}"
    assert resp.get("ok") is True

    # Also verify other panel routes
    status, resp = _call(
        port, "POST", "/mesh/config/auto_restore", key, {"enabled": False}
    )
    assert status == 200, f"read+panel key must succeed on auto_restore: {resp}"
    assert resp.get("ok") is True

    status, resp = _call(
        port, "POST", "/mesh/manifest/overrides", key,
        {"action": "save", "overrides": {}}
    )
    assert status == 200, f"read+panel key must succeed on manifest overrides: {resp}"
    assert resp.get("ok") is True


def test_agent_registry_admin_only_cannot_post_keep_resident(rig):
    """An agent_registry key issued with only admin gets 403 Forbidden on panel paths."""
    port, _ = rig
    row = agent_registry.issue(
        f"admin-agent-{uuid.uuid4().hex[:8]}", "test-owner", ["admin"]
    )
    key = row["key"]

    # POST /mesh/config/keep_resident
    status, resp = _call(
        port, "POST", "/mesh/config/keep_resident", key,
        {"target": "tiiny-test", "models": []}
    )
    assert status == 403, (
        f"agent_registry admin key on keep_resident must return 403, got {status}: {resp}"
    )

    # POST /mesh/config/auto_restore
    status, resp = _call(
        port, "POST", "/mesh/config/auto_restore", key, {"enabled": False}
    )
    assert status == 403, (
        f"agent_registry admin key on auto_restore must return 403, got {status}: {resp}"
    )

    # POST /mesh/manifest/overrides
    status, resp = _call(
        port, "POST", "/mesh/manifest/overrides", key,
        {"action": "save", "overrides": {}}
    )
    assert status == 403, (
        f"agent_registry admin key on manifest overrides must return 403, got {status}: {resp}"
    )


def test_lan_keys_device_admin_cannot_post_keep_resident(rig):
    """A lan_keys device key issued with admin gets 403 Forbidden on panel paths.

    Device keys carry 'admin' for hardware lifecycle/vault operations, but
    device keys do NOT have 'panel' scope. Panel configuration routes require
    'panel' scope issued via agent_registry.
    """
    port, _ = rig
    device_name = f"device-admin-{uuid.uuid4().hex[:8]}"
    row = lan_keys.issue(device_name, scopes=["admin"], label="device with admin scope")
    key = row["key"]

    # POST /mesh/config/keep_resident
    status, resp = _call(
        port, "POST", "/mesh/config/keep_resident", key,
        {"target": "tiiny-test", "models": []}
    )
    assert status == 403, (
        f"lan_keys device key with admin on keep_resident must return 403, got {status}: {resp}"
    )

    # POST /mesh/config/auto_restore
    status, resp = _call(
        port, "POST", "/mesh/config/auto_restore", key, {"enabled": False}
    )
    assert status == 403, (
        f"lan_keys device key with admin on auto_restore must return 403, got {status}: {resp}"
    )

    # POST /mesh/manifest/overrides
    status, resp = _call(
        port, "POST", "/mesh/manifest/overrides", key,
        {"action": "save", "overrides": {}}
    )
    assert status == 403, (
        f"lan_keys device key with admin on manifest overrides must return 403, got {status}: {resp}"
    )


def test_browser_credential_requires_read_and_panel_composition(rig, monkeypatch):
    """On an exposed LAN bind, a usable browser credential needs BOTH read and panel.

    - 'panel' alone cannot read panel data / config beyond loopback (GET returns 401).
    - 'read' alone cannot mutate keep-resident or manifest overrides (POST returns 403).
    - 'read+panel' successfully reads panel data AND mutates keep-resident.
    """
    monkeypatch.setattr(gateway, "EXPOSED", True)
    port, _ = rig

    # Key with ONLY panel scope
    panel_only = agent_registry.issue(
        f"panel-only-{uuid.uuid4().hex[:8]}", "test-owner", ["panel"]
    )["key"]
    # GET /mesh/config/keep_resident requires "read" scope beyond loopback -> refused (401)
    status, _ = _call(port, "GET", "/mesh/config/keep_resident", panel_only)
    assert status == 401, f"panel-only key must return 401 on GET /mesh/config/keep_resident when exposed, got {status}"
    # But it CAN mutate panel paths -> 200
    status, resp = _call(
        port, "POST", "/mesh/config/keep_resident", panel_only,
        {"target": "tiiny-test", "models": []}
    )
    assert status == 200, f"panel-only key should succeed on POST keep_resident: {resp}"

    # Key with ONLY read scope
    read_only = agent_registry.issue(
        f"read-only-{uuid.uuid4().hex[:8]}", "test-owner", ["read"]
    )["key"]
    # GET /mesh/config/keep_resident succeeds with read scope -> 200
    status, resp = _call(port, "GET", "/mesh/config/keep_resident", read_only)
    assert status == 200, f"read-only key must succeed on GET /mesh/config/keep_resident, got {status}"
    # But POST /mesh/config/keep_resident requires "panel" -> 403
    status, resp = _call(
        port, "POST", "/mesh/config/keep_resident", read_only,
        {"target": "tiiny-test", "models": []}
    )
    assert status == 403, f"read-only key must return 403 on POST keep_resident, got {status}: {resp}"

    # Key with BOTH read and panel
    composed = agent_registry.issue(
        f"composed-{uuid.uuid4().hex[:8]}", "test-owner", ["read", "panel"]
    )["key"]
    # Both GET and POST succeed
    status, resp = _call(port, "GET", "/mesh/config/keep_resident", composed)
    assert status == 200, f"read+panel key must succeed on GET /mesh/config/keep_resident, got {status}"
    status, resp = _call(
        port, "POST", "/mesh/config/keep_resident", composed,
        {"target": "tiiny-test", "models": []}
    )
    assert status == 200, f"read+panel key must succeed on POST keep_resident: {resp}"


def test_revoked_panel_credential_immediately_refused(rig):
    """Revoking a panel credential in agent_registry cuts off access immediately."""
    port, _ = rig
    agent_id = f"revocable-panel-{uuid.uuid4().hex[:8]}"
    row = agent_registry.issue(agent_id, "test-owner", ["read", "panel"])
    key = row["key"]

    status, resp = _call(
        port, "POST", "/mesh/config/keep_resident", key,
        {"target": "tiiny-test", "models": []}
    )
    assert status == 200

    # Revoke the credential
    agent_registry.revoke(agent_id)

    # Immediately refused
    status, _ = _call(
        port, "POST", "/mesh/config/keep_resident", key,
        {"target": "tiiny-test", "models": []}
    )
    assert status in (401, 403), f"revoked key must be refused, got {status}"
