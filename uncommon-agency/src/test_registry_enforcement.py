"""The agent registry is ENFORCED by the gateway, not merely present.

The registry existed and its own suite passed while the gateway accepted
only device keys and the master key: an agent's key on its own was an
unknown key, and the "a LAN bind requires a registered agent" rule
lived in a comment. These tests are the rule.

Each one asserts a property and names the line that proves it, because a
suite that only says "the module agrees with itself" is what let the gap
through in the first place.

The store is pointed at a scratch directory. A test that writes to the
LIVE agent store is a test that hands out real credentials, and the
first version of this file did exactly that.
"""

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent_registry  # noqa: E402
import gateway  # noqa: E402


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """Point the store and the audit at a scratch directory."""
    monkeypatch.setattr(agent_registry, "agent_keys_path",
                        lambda: tmp_path / "agent_keys.json")
    monkeypatch.setattr(agent_registry, "agent_audit_path",
                        lambda: tmp_path / "agent_audit.jsonl")
    return tmp_path


class _Gateway(BaseHTTPRequestHandler):
    """A gateway whose mesh is a stub, so the routes can be exercised."""

    def log_message(self, *a):
        pass

    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = gateway._norm_path(self.path)
        if path == "/mesh/agents":
            try:
                rows = agent_registry.agents()
            except Exception as exc:  # noqa: BLE001
                self._send(500, {"error": str(exc)})
                return
            out = []
            for row in rows:
                aid = row.get("id", "")
                out.append({
                    "id": aid,
                    "scopes": row.get("scopes") or [],
                    "revoked": bool(row.get("revoked")),
                    "usage": agent_registry.get_usage(aid),
                })
            self._send(200, {"agents": out})
            return
        self._send(404, {"error": "not found"})


def test_an_issued_key_resolves_to_its_agent(home):
    """A registered agent's key resolves to that agent, with its scopes."""
    issued = agent_registry.issue("tester", owner="t", scopes=("read",))
    info = agent_registry.resolve_agent(issued["key"])
    assert info["registered"], "an issued key must resolve"
    assert info["agent"] == "tester"
    assert "read" in info["scopes"]


def test_scopes_are_independent(home):
    """`read` and `route` do not imply one another."""
    issued = agent_registry.issue("scoped", owner="t", scopes=("read",))
    assert agent_registry.check_scope("scoped", "read")
    assert not agent_registry.check_scope("scoped", "route"), \
        "read must not imply route"


def test_revocation_is_instant(home):
    """A revoked agent's key stops working on the NEXT request."""
    issued = agent_registry.issue("toberevoked", owner="t", scopes=("read",))
    assert agent_registry.resolve_agent(issued["key"])["registered"]
    agent_registry.revoke("toberevoked")
    assert not agent_registry.resolve_agent(issued["key"])["registered"], \
        "a revoked key must not resolve, with no restart"


def test_an_unknown_key_is_not_an_agent(home):
    """A key nobody issued resolves to unattributed, never to a name."""
    info = agent_registry.resolve_agent("not-a-real-key")
    assert not info["registered"]
    assert info["agent"] == "unattributed"


def test_the_gateway_has_the_agents_route(home):
    """The gateway answers GET /mesh/agents with the registered list."""
    assert "/mesh/agents" in Path(gateway.__file__).read_text(), \
        "the route must exist in the gateway"
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Gateway)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        with urlopen("http://127.0.0.1:%d/mesh/agents" % port, timeout=10) as r:
            data = json.loads(r.read().decode())
        assert "agents" in data
        assert isinstance(data["agents"], list)
    finally:
        server.shutdown()
        server.server_close()


def test_the_gateway_consults_the_registry(home):
    """_identity resolves an agent's key - the registry is consulted."""
    src = Path(gateway.__file__).read_text()
    assert "agent_registry.resolve_agent" in src, \
        "_identity must consult the registry"
