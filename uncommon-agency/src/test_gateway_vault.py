#!/usr/bin/env python3
"""Exercise the gateway's Vault route over real HTTP.

The route is the part a caller actually touches: the body it accepts, the
flags it honours, and the errors it returns. Testing it by reading the
source proves nothing about the wire, so these tests start the real
handler on a loopback port and talk to it with a real HTTP client.

Nothing here reaches an appliance or the live gateway. The vault client
is replaced with a stub that records what it was asked for, and the mesh
loader is replaced with a stub, so the test is offline and instant.
"""

from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gateway  # noqa: E402


class _Box:
    id = "tiiny-a"


class _StubClient:
    """Records what the route asked the vault to do."""

    def __init__(self):
        self.calls = []

    def box_for_corpus(self, corpus):
        return _Box()

    def default_box(self):
        return _Box()

    def retrieve(self, question, top_k=5, corpus="", floor=None,
                 timeout=None, fast_mode=None):
        self.calls.append({
            "question": question, "top_k": top_k, "corpus": corpus,
            "floor": floor, "fast_mode": fast_mode,
        })
        return {"box": "tiiny-a", "results": []}


class _StubMesh:
    agent = ""


def _serve(monkeypatch, client):
    """Start the real handler on an ephemeral loopback port."""
    monkeypatch.setattr(gateway, "_vault_client", lambda: client)
    monkeypatch.setattr(gateway, "_load_mesh", lambda: _StubMesh())
    # No key, so the loopback request is authorised without one.
    monkeypatch.setattr(gateway, "_key", lambda: "")
    # And no device keys either - otherwise this test would depend on
    # whether the machine it runs on happens to have issued some, which
    # is not a thing a test should care about.
    monkeypatch.setattr(gateway.lan_keys, "load",
                        lambda: {"devices": []})
    monkeypatch.setattr(gateway, "_vault_hold", lambda box_id: None)

    server = ThreadingHTTPServer(("127.0.0.1", 0), gateway.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


def _post(port, path, payload):
    body = json.dumps(payload).encode()
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}", data=body,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, json.loads(response.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def test_the_route_passes_the_callers_fast_mode_through(monkeypatch):
    """A caller that asks for the slow path gets the slow path.

    The flag used to be dropped on the floor: the route always used the
    configured default, so the caller sent ``fast_mode: false`` and got
    the fast path back with no way to tell. A flag that is silently
    ignored is worse than a flag that is absent.
    """
    client = _StubClient()
    server, port = _serve(monkeypatch, client)
    try:
        status, _ = _post(port, "/mesh/vault/retrieve",
                           {"question": "q", "fast_mode": False})
    finally:
        server.shutdown()
        server.server_close()
    assert status == 200
    assert client.calls[0]["fast_mode"] is False


def test_the_route_passes_a_true_fast_mode_through(monkeypatch):
    client = _StubClient()
    server, port = _serve(monkeypatch, client)
    try:
        status, _ = _post(port, "/mesh/vault/retrieve",
                           {"question": "q", "fast_mode": True})
    finally:
        server.shutdown()
        server.server_close()
    assert status == 200
    assert client.calls[0]["fast_mode"] is True


def test_the_route_leaves_the_choice_to_the_config_when_the_caller_is_silent(monkeypatch):
    """No flag from the caller means "use the configured value"."""
    client = _StubClient()
    server, port = _serve(monkeypatch, client)
    try:
        status, _ = _post(port, "/mesh/vault/retrieve", {"question": "q"})
    finally:
        server.shutdown()
        server.server_close()
    assert status == 200
    assert client.calls[0]["fast_mode"] is None


def test_the_route_still_carries_the_other_flags(monkeypatch):
    """The new flag must not have cost the old ones their meaning."""
    client = _StubClient()
    server, port = _serve(monkeypatch, client)
    try:
        status, _ = _post(port, "/mesh/vault/retrieve",
                           {"question": "q", "top_k": 3, "corpus": "owasp",
                            "floor": 0.7})
    finally:
        server.shutdown()
        server.server_close()
    assert status == 200
    call = client.calls[0]
    assert call["top_k"] == 3
    assert call["corpus"] == "owasp"
    assert call["floor"] == 0.7


def test_the_route_still_refuses_a_request_with_no_question(monkeypatch):
    client = _StubClient()
    server, port = _serve(monkeypatch, client)
    try:
        status, payload = _post(port, "/mesh/vault/retrieve", {"question": ""})
    finally:
        server.shutdown()
        server.server_close()
    assert status == 400
    assert payload.get("error") == "question is required"
    assert client.calls == []

# ------------------------------------------------------------ the load route


class _LoadBox:
    id = "tiiny-a"
    host = "tiiny-a.local"
    cli_config = "/tmp/box.json"


class _LoadClient:
    """A vault client that can name a box."""

    def __init__(self):
        self.calls = []

    def box_by_id(self, box_id):
        return _LoadBox() if box_id == _LoadBox.id else None

    def box_for_corpus(self, corpus):
        return _LoadBox()

    def default_box(self):
        return _LoadBox()

    def boxes(self):
        return [_LoadBox()]

    def retrieve(self, question, top_k=5, corpus="", floor=None,
                 timeout=None, fast_mode=None):
        return {"box": _LoadBox.id, "results": []}


class _StubRunner:
    """Records what the route asked the loader to do."""

    def __init__(self, error=None):
        self.calls = []
        self._error = error

    def start(self, subject, corpus, bundle_path, box_id="", token="",
              data_type="", corpus_key="", route=""):
        self.calls.append({
            "subject": subject,
            "corpus": corpus,
            "bundle": bundle_path,
            "box_id": box_id,
            "data_type": data_type,
            "corpus_key": corpus_key,
            "route": route,
        })
        if self._error is not None:
            raise self._error
        return {"job_id": "load-abc123", "state": "running", "route": route}


def _serve_load(monkeypatch, runner):
    """Start the real handler with a stub loader behind it."""
    monkeypatch.setattr(gateway, "_vault_client", lambda: _LoadClient())
    monkeypatch.setattr(gateway, "_load_mesh", lambda: _StubMesh())
    monkeypatch.setattr(gateway, "_key", lambda: "")
    monkeypatch.setattr(gateway.lan_keys, "load",
                        lambda: {"devices": []})
    monkeypatch.setattr(gateway, "_vault_hold", lambda box_id: None)
    monkeypatch.setattr(gateway, "_load_runner", lambda client, box_id: runner)

    server = ThreadingHTTPServer(("127.0.0.1", 0), gateway.Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


def _load_payload(**overrides):
    payload = {
        "bundle": "/tmp/bundle.json",
        "subject": "test-subject",
        "corpus": "test-corpus",
    }
    payload.update(overrides)
    return payload


def test_the_load_route_defaults_to_the_typed_route(monkeypatch):
    """The mesh owns the chunk shape, so the mesh chunks.

    A load with no route asked for takes the typed route, and the
    appliance is never asked to chunk anything.
    """
    runner = _StubRunner()
    server, port = _serve_load(monkeypatch, runner)
    try:
        status, payload = _post(port, "/mesh/vault/load", _load_payload())
    finally:
        server.shutdown()
        server.server_close()
    assert status == 202
    assert runner.calls[0]["route"] == ""


def test_the_load_route_passes_the_route_through(monkeypatch):
    """A caller may keep a corpus a file source on the appliance."""
    runner = _StubRunner()
    server, port = _serve_load(monkeypatch, runner)
    try:
        status, _ = _post(port, "/mesh/vault/load",
                          _load_payload(route="legacy"))
    finally:
        server.shutdown()
        server.server_close()
    assert status == 202
    assert runner.calls[0]["route"] == "legacy"


def test_the_load_route_passes_the_data_type_through(monkeypatch):
    """The declared type travels with the job: it decides the chunk
    shape, so it cannot be looked up again later."""
    runner = _StubRunner()
    server, port = _serve_load(monkeypatch, runner)
    try:
        status, _ = _post(port, "/mesh/vault/load",
                          _load_payload(data_type="conversations"))
    finally:
        server.shutdown()
        server.server_close()
    assert status == 202
    assert runner.calls[0]["data_type"] == "conversations"


def test_the_load_route_refuses_an_unknown_data_type(monkeypatch):
    runner = _StubRunner()
    server, port = _serve_load(monkeypatch, runner)
    try:
        status, payload = _post(port, "/mesh/vault/load",
                                _load_payload(data_type="not-a-type"))
    finally:
        server.shutdown()
        server.server_close()
    assert status == 400
    assert "not-a-type" in payload["error"]
    assert runner.calls == []


def test_the_load_route_refuses_an_unknown_route(monkeypatch):
    """A route that does not exist is refused, not quietly turned into
    another one."""
    runner = _StubRunner()
    server, port = _serve_load(monkeypatch, runner)
    try:
        status, payload = _post(port, "/mesh/vault/load",
                                _load_payload(route="sideways"))
    finally:
        server.shutdown()
        server.server_close()
    assert status == 400
    assert "sideways" in payload["error"]
    assert runner.calls == []


def test_the_load_route_still_needs_a_bundle(monkeypatch):
    runner = _StubRunner()
    server, port = _serve_load(monkeypatch, runner)
    try:
        status, payload = _post(port, "/mesh/vault/load",
                                {"subject": "s", "corpus": "c"})
    finally:
        server.shutdown()
        server.server_close()
    assert status == 400
    assert payload["error"] == "bundle is required"
    assert runner.calls == []

