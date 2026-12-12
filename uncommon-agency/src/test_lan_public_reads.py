#!/usr/bin/env python3
"""On a LAN bind, there is no public read.

This is the test for a bug that a green tree did not catch.

The gateway's public-read set is readable without a key on loopback:
it is a loopback service, the data is a catalogue, and a browser
cannot put a bearer header on a navigation. That reasoning stops being
true beyond loopback. The public set carries the reservation view -
which names the owner of each box - and the ledger History, which says
who spent what. A panel that names those to anyone on the wire is not
a read-only view; it is an inventory.

So beyond loopback the gate is: **a key on every read.**

The gate was lost in the merge that restored the LAN machinery, and
the tree stayed green. The reason it stayed green is the reason this
file exists: the previous suite checked that the *panel* sends the
key, and nothing checked that the *gateway refuses* without it. A
suite that asserts the client behaves says nothing about the server
enforcing.

**So these tests use the real Handler** - the one the gateway serves
with - **and they ask for every path in the public set with no key at
all, on a LAN bind** ✓✓✓ ✓.

Two properties, and both matter:

- **the refusal** ✓✓✓ ✓ - every public path answers 401 on a LAN
  bind with no key ✓✓✓ ✓;
- **the loopback exception** ✓✓✓ ✓ - the same paths still answer 200
  on loopback with no key ✓✓✓ ✓, because a browser cannot send a
  header and a loopback service is not on the wire ✓✓✓ ✓.

The second one is as important as the first ✓✓✓ ✓: a gate that
refuses everything everywhere would pass the first test and break
the panel ✓✓✓ ✓.
"""

import json
import sys
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import gateway  # noqa: E402
import lan_keys  # noqa: E402


def _scratch_config(tmp_path):
    """A config with NO appliances, and a pointer to it.

    ``/mesh/targets`` health-probes every target it is given, so a
    test that reads the operator's real config makes a NETWORK CALL
    per Tiiny. That is two ways to fail for a reason that has
    nothing to do with what is being tested:

    - a reader who has no Tiiny at all, or has one that is busy, gets
      a failed suite in a package that is supposed to be installable
      and runnable anywhere;
    - on a loaded machine a probe can outlast the client's timeout,
      and the suite goes red for load, not for a defect.

    The suite is about the GATE - does the gateway refuse a public
    read without a key - and the gate does not need an appliance to
    exist to be tested. So the tests read an empty config.
    """
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"appliances": [], "servers": [], "cloud": {}}))
    return path


def _serve(exposed: bool):
    """Run the gateway's REAL handler on a scratch port.

    The real Handler, not a stub: a stub reimplements the route it
    claims to test, and a gate that only exists in the real Handler is
    exactly the gate a stub cannot see.
    """
    server = ThreadingHTTPServer(("127.0.0.1", 0), gateway.Handler)
    port = server.server_address[1]
    # EXPOSED is read at request time, so patching it is enough - and
    # patching it here means the test says which bind it is testing.
    original = gateway.EXPOSED
    gateway.EXPOSED = exposed
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port, original


def _get(port, path, key=None):
    request = Request("http://127.0.0.1:%d%s" % (port, path))
    if key:
        request.add_header("Authorization", "Bearer " + key)
    try:
        with urlopen(request, timeout=10) as response:
            return response.status, response.read()
    except HTTPError as exc:
        return exc.code, exc.read()


@pytest.fixture()
def lan(monkeypatch, tmp_path):
    """A gateway on a LAN bind, with a scratch key store."""
    monkeypatch.setattr(lan_keys, "keys_path",
                        lambda: tmp_path / "device_keys.json")
    monkeypatch.setattr(lan_keys, "audit_path",
                        lambda: tmp_path / "lan_audit.jsonl")
    monkeypatch.setattr(gateway, "CONFIG", str(_scratch_config(tmp_path)))
    server, port, original = _serve(exposed=True)
    try:
        yield port
    finally:
        gateway.EXPOSED = original
        server.shutdown()
        server.server_close()


@pytest.fixture()
def loopback(monkeypatch, tmp_path):
    """A gateway on loopback, with a scratch key store."""
    monkeypatch.setattr(lan_keys, "keys_path",
                        lambda: tmp_path / "device_keys.json")
    monkeypatch.setattr(lan_keys, "audit_path",
                        lambda: tmp_path / "lan_audit.jsonl")
    monkeypatch.setattr(gateway, "CONFIG", str(_scratch_config(tmp_path)))
    server, port, original = _serve(exposed=False)
    try:
        yield port
    finally:
        gateway.EXPOSED = original
        server.shutdown()
        server.server_close()


def test_every_public_read_is_refused_on_a_lan_bind(lan):
    """On a LAN bind, every path in the public set answers 401.

    No key, any path: 401. This is "a key on every read", asserted
    against the real Handler.
    """
    refused = []
    for path in sorted(gateway._PUBLIC_READS):
        status, _ = _get(lan, path)
        if status != 401:
            refused.append("%s -> %s" % (path, status))
    assert not refused, (
        "on a LAN bind these paths answered without a key: %s. The public "
        "set carries the reservation view and the ledger History; beyond "
        "loopback they are an inventory, not a read-only view."
        % ", ".join(refused))


def test_the_public_reads_still_work_on_loopback(loopback):
    """On loopback, the public set is still readable without a key.

    A browser cannot put a bearer header on a navigation, so requiring
    one on loopback would make the panel unusable. The gate has to
    close on the network WITHOUT closing on the desktop.
    """
    for path in ("/mesh/health", "/mesh/targets", "/mesh/ui"):
        status, _ = _get(loopback, path)
        assert status == 200, (
            "%s on loopback answered %s; the panel needs it and a browser "
            "cannot send a key" % (path, status))


def test_a_path_outside_the_public_set_is_refused_on_loopback(loopback):
    """Loopback's exception is the public set, not everything.

    A path that is not public is still refused on loopback, so the
    exception did not become "no key means yes".
    """
    status, _ = _get(loopback, "/mesh/agents")
    assert status == 401, (
        "/mesh/agents is not in the public set and answered %s on "
        "loopback with no key" % status)


def test_a_keyed_read_is_allowed_on_a_lan_bind(lan):
    """With the key, a LAN read works.

    The gate must refuse the unkeyed read without making the keyed
    read impossible - a gate that refuses everything passes the first
    test.

    The key is a REAL one, issued by the real store, so this exercises
    the identity path rather than stubbing it out.
    """
    issued = lan_keys.issue("test-device", scopes=("read",))
    key = issued["key"]
    status, body = _get(lan, "/mesh/health", key=key)
    assert status == 200, (
        "a keyed read on a LAN bind answered %s: %s" % (status, body[:200]))
