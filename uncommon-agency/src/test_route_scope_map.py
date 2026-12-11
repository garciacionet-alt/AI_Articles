#!/usr/bin/env python3
"""The route->scope map: fail-closed, and reservations ownership holds.

Before this file, do_POST gated every POST with a single blanket
`self._authorised()` call defaulting to "read" - so any key that could
read could also load a model, change policy, or revoke another
agent's access, because the specific per-route scope checks (where
they existed at all) were extra belt on top of a loose default, not
the only buckle. do_DELETE had the matching gap: a `reserve`-scoped
agent calling ?force=1 bypassed the reservation's own ownership check
entirely, with no extra scope required to do it.

These tests exercise the real gateway.Handler end to end over a real
socket, with a real agent_registry key issued for each scope under
test - not a stub, and not a monkeypatched _authorised().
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
import reservations  # noqa: E402


@pytest.fixture()
def rig(tmp_path, monkeypatch):
    """A real gateway.Handler, every store scratched, loopback bind."""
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
    """One request to the gateway under test.

    The client timeout is generous (60s) on purpose. Some of these
    routes do real work: /v1/models builds the live catalogue, which
    asks every configured target for its model list with an 8-second
    timeout each, so on a machine with a slow or unreachable target
    the first call legitimately takes a while. A 10-second client
    timeout turned that into a test failure that depended on whether
    a live appliance answered in time - it failed inside the wheel
    verification and passed on the retry. The route is allowed to be
    slow; the test is not allowed to be wrong about it.
    """
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": "Bearer %s" % key} if key else {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = Request("http://127.0.0.1:%d%s" % (port, path), data=data,
                  headers=headers, method=method)
    try:
        with urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:  # noqa: BLE001
            return e.code, {}


def _agent_key(scopes, label=""):
    uid = label or ("agent-%s" % "-".join(scopes))
    row = agent_registry.issue("%s-%s" % (uid, uuid.uuid4().hex[:8]),
                               "test-owner", list(scopes), [])
    return row["key"]


def _a_tiiny_device():
    """One reservable Tiiny id, read from the mesh config - no network.

    Discovered rather than hardcoded for a reason: publishing redacts
    real device aliases (the short form - "a", "b" - names actual
    appliances) wherever they appear literally in a source file,
    including a test's own strings. A hardcoded name would survive
    locally and then mismatch the UNREDACTED id the published
    gateway's bundled config still uses, failing only in a fresh
    clone - so the id is read at runtime and works in either copy.

    Read from the CONFIG FILE rather than from /mesh/targets. That
    route was the obvious way to ask "what appliances are there?", and
    it is a trap: /mesh/targets health-checks EVERY target, each with
    an 8-second timeout, so on a machine with a slow or unreachable
    target the response can take longer than any reasonable client
    will wait. The suite failed inside the wheel verification for
    exactly that reason - a live appliance did not answer in time -
    and passed on the retry. A test whose result depends on the
    weather is not a test. The config says the same thing, instantly,
    and never touches the network.
    """
    with open(gateway.CONFIG, encoding="utf-8") as fh:
        cfg = json.load(fh)
    for name, spec in (cfg.get("targets") or {}).items():
        if isinstance(spec, dict) and spec.get("kind") == "tiiny":
            return name
    raise AssertionError(
        "no tiiny target in the mesh config at %s" % gateway.CONFIG)

def test_a_read_scoped_agent_cannot_load_a_model(rig):
    """The core regression: read alone used to be enough for POST."""
    port, _ = rig
    key = _agent_key(["read"])
    status, _ = _call(port, "POST", "/mesh/lifecycle", key,
                      {"action": "load", "box": "b1", "model": "m1"})
    assert status == 401


def test_a_route_scoped_agent_cannot_load_a_model(rig):
    """Spending capacity is not the same permission as changing it."""
    port, _ = rig
    key = _agent_key(["route"])
    status, _ = _call(port, "POST", "/mesh/lifecycle", key,
                      {"action": "load", "box": "b1", "model": "m1"})
    assert status == 401


def test_an_admin_scoped_agent_cannot_revoke_another_agent(rig):
    """Changing the mesh's models is not the same as changing who may act."""
    port, _ = rig
    key = _agent_key(["admin"])
    victim = agent_registry.issue("victim", "test-owner", ["read"], [])
    status, _ = _call(port, "POST", "/mesh/agents/%s/revoke" % victim["id"], key)
    assert status == 401


def test_an_unmapped_post_path_fails_closed_to_master(rig):
    """A route with no entry in the map gets the strictest gate.

    This is the property that matters most: the old bug was a route
    with no SPECIFIC check inheriting the loose "read" default. A
    path that genuinely does not exist proves the opposite default -
    read and route scopes are refused, only master gets through
    (to a 404, because the path is make-believe; the point is it is
    not a 401 for master and IS a 401 for everything weaker).
    """
    port, tmp_path = rig
    made_up = "/mesh/this-route-does-not-exist"
    for scopes in (["read"], ["route"], ["reserve"], ["admin"]):
        key = _agent_key(scopes)
        status, _ = _call(port, "POST", made_up, key, {})
        assert status == 401, "scope %s must not reach an unmapped route" % scopes
    master_key = gateway._key()
    status, _ = _call(port, "POST", made_up, master_key, {})
    assert status == 404, "master must reach dispatch, which then 404s"


def test_reserve_scope_can_take_a_reservation(rig):
    port, _ = rig
    device = _a_tiiny_device()
    key = _agent_key(["reserve"])
    status, body = _call(port, "POST", "/mesh/reservations", key,
                         {"device": device, "agent": "a1", "ttl": 60})
    assert status == 201, body
    assert "reservation" in body, "expected {'reservation': {...}}"
    assert body["reservation"]["device"] == device


def test_reserve_scope_alone_cannot_force_release_someone_elses(rig):
    """The ownership-bypass gap: force used to need no extra scope.

    A reserve-scoped agent may release its OWN reservation (ownership,
    checked by RESV.release itself) but force-releasing a reservation
    it does not hold needs admin, because force is what bypasses the
    ownership check - a scope gate that let any `reserve` key force
    past ownership made the ownership check decorative.
    """
    port, tmp_path = rig
    device = _a_tiiny_device()
    holder_key = _agent_key(["reserve"])
    status, body = _call(port, "POST", "/mesh/reservations", holder_key,
                         {"device": device, "agent": "holder", "ttl": 60})
    assert status == 201, body
    rid = body["reservation"]["id"]

    other_key = _agent_key(["reserve"])
    status, _ = _call(port, "DELETE",
                      "/mesh/reservations/%s?force=1" % rid, other_key)
    assert status == 401, "force must need admin, not just reserve"

    # The non-force path still enforces ownership at the RESV layer:
    # a reserve-scoped agent that is not the holder gets a 409, not a
    # 401 - it has the SCOPE, the module refuses the ACTION.
    status, body = _call(port, "DELETE", "/mesh/reservations/%s" % rid, other_key)
    assert status == 409, body


def test_admin_scope_can_force_release_anyones_reservation(rig):
    port, _ = rig
    device = _a_tiiny_device()
    holder_key = _agent_key(["reserve"])
    status, body = _call(port, "POST", "/mesh/reservations", holder_key,
                         {"device": device, "agent": "holder", "ttl": 60})
    rid = body["reservation"]["id"]
    admin_key = _agent_key(["admin"])
    status, body = _call(port, "DELETE",
                         "/mesh/reservations/%s?force=1" % rid, admin_key)
    assert status == 200, body


def test_vault_refresh_plan_only_needs_read(rig):
    port, _ = rig
    key = _agent_key(["read"])
    status, _ = _call(port, "POST", "/mesh/vault/refresh", key, {"apply": False})
    assert status != 401, "a plan-only refresh must not need more than read"


def test_vault_refresh_apply_needs_admin(rig):
    port, _ = rig
    key = _agent_key(["read"])
    status, _ = _call(port, "POST", "/mesh/vault/refresh", key, {"apply": True})
    assert status == 401, "applying a refresh mutates and needs admin"


def test_master_passes_every_scope_implicitly(rig):
    """Master is not a holder of each named scope - it is all of them."""
    port, _ = rig
    master_key = gateway._key()
    device = _a_tiiny_device()
    for path, body in (
        ("/mesh/lifecycle", {"action": "load", "box": "b1", "model": "m1"}),
        ("/mesh/reservations", {"device": device, "agent": "a1", "ttl": 60}),
    ):
        status, resp = _call(port, "POST", path, master_key, body)
        assert status != 401, "master must pass every scope: %s -> %s" % (path, resp)


def test_a_route_scoped_client_can_list_models(rig):
    """Pax's first gap: a route-only OpenAI client could not list models.

    Reading the GET entry gate before this fix required `read`; a
    client that only has `route` (it spends capacity, it does not
    watch who else does) was locked out of the one list it needs to
    pick a model id from.
    """
    port, _ = rig
    key = _agent_key(["route"])
    for path in ("/v1/models", "/models", "/"):
        status, body = _call(port, "GET", path, key)
        assert status == 200, "%s must be reachable with route alone: %s" % (path, body)
    for path in ("/mesh/ledger", "/mesh/agents"):
        status, _ = _call(port, "GET", path, key)
        assert status == 401, "%s must still need its own scope, not route" % path


def test_a_read_scoped_client_can_still_list_models(rig):
    """The fix is additive (route OR read), not a replacement of read."""
    port, _ = rig
    key = _agent_key(["read"])
    status, _ = _call(port, "GET", "/v1/models", key)
    assert status == 200, "a read-scoped client must still list models"


def test_a_reservation_cannot_be_claimed_under_someone_elses_name(rig):
    """Pax's second gap: ownership was spoofable via the agent header.

    A verified agent key's OWN registry identity decides ownership now
    - the X-Tiiny-Agent header/body agent field is ignored for a
    registered agent, so agent-b cannot take a reservation AS agent-a
    just by claiming the name, nor release agent-a's reservation by the
    same claim.
    """
    port, _ = rig
    attacker_key = _agent_key(["reserve"])
    device = _a_tiiny_device()

    status, body = _call(port, "POST", "/mesh/reservations", attacker_key,
                         {"device": device, "agent": "victim", "ttl": 60})
    assert status == 201, body
    # The reservation records the VERIFIED caller, not the claimed name.
    assert body["reservation"]["owner"] != "victim", (
        "a claimed agent name in the body must not become the holder: %s" % body)

    victim_key = _agent_key(["reserve"])
    rid = body["reservation"]["id"]
    # The real victim (a different verified identity) still cannot
    # release a reservation it does not hold, even naming itself
    # correctly - it was never the holder.
    status, _ = _call(port, "DELETE", "/mesh/reservations/%s" % rid, victim_key)
    assert status == 409


def test_the_master_key_may_still_claim_a_name_legacy(rig):
    """The fallback for an unverified identity (master) still works.

    The master key has no registry identity to check against, so it
    keeps claiming a name via the header/body - that claim was never
    what this fix closes; only a verified agent's OWN identity
    overriding its own claim was.

    A device key cannot reach this path at all: lan_keys.SCOPES is
    only ("read", "route") - a device key can never hold "reserve",
    so it never gets past the entry gate to test this fallback.
    """
    port, _ = rig
    master_key = gateway._key()
    device = _a_tiiny_device()
    status, body = _call(port, "POST", "/mesh/reservations", master_key,
                         {"device": device, "agent": "whoever", "ttl": 60})
    assert status == 201, body
    assert body["reservation"]["owner"] == "whoever"

