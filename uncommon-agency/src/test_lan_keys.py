"""The device keys a gateway on the network uses.

A gateway bound beyond loopback is only as safe as the keys it accepts,
and a single shared key cannot say who did what or be taken away from
one machine without being taken away from all of them. These are the
tests for the store that fixes that.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import lan_keys  # noqa: E402
import pytest  # noqa: E402


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """Point the store and the audit at a scratch directory."""
    monkeypatch.setattr(lan_keys, "keys_path", lambda: tmp_path / "lan_keys.json")
    monkeypatch.setattr(lan_keys, "audit_path", lambda: tmp_path / "lan_audit.jsonl")
    monkeypatch.setattr(lan_keys, "_master_key", lambda: "the-master-key")
    return tmp_path


def test_an_issued_key_carries_its_scopes(home):
    row = lan_keys.issue("laptop", ("read", "route"))
    assert row["scopes"] == ["read", "route"]
    who = lan_keys.verify(row["key"])
    assert who["device"] == "laptop"
    assert who["scopes"] == ["read", "route"]
    assert not who["master"]


def test_the_scopes_are_independent(home):
    """A device that may route must not thereby be able to read.

    The point of a scope is that it withholds. A phone that routes
    through the gateway and cannot see who else is spending the
    capacity is a different device from one that can.
    """
    row = lan_keys.issue("phone", ("route",))
    who = lan_keys.verify(row["key"])
    assert "route" in who["scopes"]
    assert "read" not in who["scopes"]


def test_a_read_only_device_may_not_route(home):
    row = lan_keys.issue("watcher", ("read",))
    who = lan_keys.verify(row["key"])
    assert "read" in who["scopes"]
    assert "route" not in who["scopes"]


def test_the_key_is_not_stored_in_the_clear(home):
    """The store keeps a fingerprint, not the key.

    A configuration directory is not a vault, and a file of plaintext
    keys is a file of credentials.
    """
    row = lan_keys.issue("laptop", ("read", "route"))
    raw = lan_keys.keys_path().read_text()
    assert row["key"] not in raw
    assert row["fingerprint"] in raw


def test_a_revoked_key_stops_working(home):
    row = lan_keys.issue("laptop", ("read", "route"))
    assert lan_keys.verify(row["key"])["device"] == "laptop"
    lan_keys.revoke("laptop")
    who = lan_keys.verify(row["key"])
    assert who["device"] == ""
    assert who["scopes"] == []


def test_the_master_key_is_the_master(home):
    """The master key is the caller's to name, and it is not a device.

    The gateway knows the master key; this module is told it. Two
    readers of the same secret are two places for it to go stale.
    """
    who = lan_keys.verify("the-master-key", "", "the-master-key")
    assert who["master"] is True
    assert "read" in who["scopes"] and "route" in who["scopes"]
    # Without being named, the same string is nobody's key.
    assert lan_keys.verify("the-master-key")["master"] is False


def test_an_unknown_key_is_nobody(home):
    who = lan_keys.verify("a-key-nobody-has")
    assert who["device"] == ""
    assert who["scopes"] == []


def test_a_second_key_is_refused_until_the_first_is_revoked(home):
    lan_keys.issue("laptop", ("read", "route"))
    with pytest.raises(ValueError):
        lan_keys.issue("laptop", ("read",))
    lan_keys.revoke("laptop")
    again = lan_keys.issue("laptop", ("read",))
    assert again["scopes"] == ["read"]


def test_the_audit_records_a_decision(home):
    lan_keys.audit("denied", "phone", "/mesh/ledger", False, "wants read")
    rows = lan_keys.audit_tail()
    assert rows, "the audit is empty"
    last = rows[-1]
    assert last["event"] == "denied"
    assert last["device"] == "phone"
    assert last["allowed"] is False
    assert last["path"] == "/mesh/ledger"


def test_the_audit_is_append_only(home):
    lan_keys.audit("seen", "laptop", "/mesh/ui", True)
    lan_keys.audit("denied", "phone", "/mesh/ui", False)
    raw = lan_keys.audit_path().read_text().splitlines()
    assert len(raw) == 2
    assert json.loads(raw[0])["event"] == "seen"
    assert json.loads(raw[1])["event"] == "denied"


def test_any_key_reports_whether_the_mesh_has_one(home):
    """A mesh with no key and a mesh with one are different meshes."""
    assert lan_keys.any_key("") is False
    lan_keys.issue("laptop", ("read", "route"))
    assert lan_keys.any_key("") is True
    lan_keys.revoke("laptop")
    # A revoked key is no key: the only key that existed was withdrawn.
    assert lan_keys.any_key("") is False
    # The master key counts, and it is the caller's to say what it is.
    assert lan_keys.any_key("the-master-key") is True


def test_a_device_needs_a_name_and_a_scope(home):
    with pytest.raises(ValueError):
        lan_keys.issue("", ("read",))
    with pytest.raises(ValueError):
        lan_keys.issue("laptop", ())

def test_concurrent_reads_do_not_corrupt_the_store(home):
    """Several readers at once must leave the store readable.

    This is here because the panel fires three requests at once on
    every poll, and every one of them writes the store to record that
    the device was seen. Two writers sharing one temporary file produce
    a store with two documents in it - which reads as corrupt, which
    used to read as empty, which refused every key in the mesh at once.

    So: hammer it, and then read it.
    """
    import threading

    issued = lan_keys.issue("laptop", ("read", "route"))
    key = issued["key"]

    errors = []

    def hammer():
        try:
            for _ in range(12):
                who = lan_keys.verify(key, "198.51.100.37", "the-master-key")
                assert who.get("device") == "laptop", who
        except Exception as exc:  # noqa: BLE001 - the point is to catch it
            errors.append(exc)

    threads = [threading.Thread(target=hammer) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors, "a concurrent read failed: %r" % (errors[0],)
    # The store must still be a single readable document.
    data = json.loads(lan_keys.keys_path().read_text())
    assert [row["device"] for row in data["devices"]] == ["laptop"]


def test_a_broken_store_is_not_an_empty_store(home):
    """A store that cannot be parsed raises; it does not read as empty.

    An empty store refuses every key in the mesh. Reading a broken
    file as an empty one does the same thing, while saying
    "unauthorised" - which sends whoever is looking for the fault in
    the wrong direction entirely.
    """
    issued = lan_keys.issue("laptop", ("read", "route"))
    lan_keys.keys_path().write_text('{"devices": [ }')
    with pytest.raises(lan_keys.StoreCorrupt):
        lan_keys.load()
    # And the key that was issued is still the one that would work.
    assert issued["key"]


def test_saving_leaves_no_temporary_files_behind(home):
    """The store's temporary files are its own business, and cleaned up."""
    lan_keys.issue("laptop", ("read", "route"))
    lan_keys.verify(lan_keys.issue("phone", ("read",))["key"], "127.0.0.1", "")
    leftovers = [p for p in lan_keys.keys_path().parent.iterdir()
                 if p.name.startswith("lan_keys.json.") and p.name.endswith(".tmp")]
    assert not leftovers, "temporary files left behind: %s" % [p.name for p in leftovers]
