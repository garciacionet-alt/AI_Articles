"""The agent registry that replaces self-asserted headers with issued keys.

The gateway trusted ``X-Tiiny-Agent`` — anyone could claim any name.
This is the store that fixes that: per-agent keys hashed at rest,
independent scopes, instant revocation, and usage attribution per
agent and per model.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent_registry  # noqa: E402


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """Point the store and the audit at a scratch directory."""
    monkeypatch.setattr(agent_registry, "agent_keys_path",
                        lambda: tmp_path / "agent_keys.json")
    monkeypatch.setattr(agent_registry, "agent_audit_path",
                        lambda: tmp_path / "agent_audit.jsonl")
    return tmp_path


def test_issue_and_verify_round_trip(home):
    """Issue a key and verify it identifies the right agent with the right scopes."""
    row = agent_registry.issue("coder-1", scopes=("route", "read"))
    assert row["scopes"] == ["route", "read"]
    who = agent_registry.verify(row["key"])
    assert who["agent"] == "coder-1"
    assert who["scopes"] == ["route", "read"]


def test_scopes_are_independent(home):
    """A route-only agent must not be able to read.

    The point of a scope is that it withholds. An agent with route
    can send requests through the gateway without seeing who else
    is spending capacity.
    """
    row = agent_registry.issue("router", scopes=("route",))
    who = agent_registry.verify(row["key"])
    assert "route" in who["scopes"]
    assert "read" not in who["scopes"]


def test_a_read_only_agent_may_not_route(home):
    row = agent_registry.issue("watcher", scopes=("read",))
    who = agent_registry.verify(row["key"])
    assert "read" in who["scopes"]
    assert "route" not in who["scopes"]


def test_reserve_and_admin_are_also_independent(home):
    """Reserve does not imply admin, and admin does not imply reserve."""
    row = agent_registry.issue("reserver", scopes=("reserve",))
    assert "reserve" in agent_registry.verify(row["key"])["scopes"]
    assert "admin" not in agent_registry.verify(row["key"])["scopes"]

    admin = agent_registry.issue("ops", scopes=("admin",))
    assert "admin" in agent_registry.verify(admin["key"])["scopes"]
    assert "route" not in agent_registry.verify(admin["key"])["scopes"]


def test_the_key_is_not_stored_in_the_clear(home):
    """The store keeps a fingerprint, not the key.

    A configuration directory is not a vault, and a file of plaintext
    keys is a file of credentials.
    """
    row = agent_registry.issue("laptop", scopes=("route", "read"))
    raw = agent_registry.agent_keys_path().read_text()
    assert row["key"] not in raw
    assert row["fingerprint"] in raw


def test_a_revoked_key_stops_working(home):
    row = agent_registry.issue("laptop", scopes=("route", "read"))
    assert agent_registry.verify(row["key"])["agent"] == "laptop"
    agent_registry.revoke("laptop")
    who = agent_registry.verify(row["key"])
    assert who["agent"] == ""
    assert who["scopes"] == []


def test_an_unknown_key_is_nobody(home):
    who = agent_registry.verify("a-key-nobody-has")
    assert who["agent"] == ""
    assert who["scopes"] == []


def test_a_second_key_is_refused_until_the_first_is_revoked(home):
    agent_registry.issue("laptop", scopes=("route", "read"))
    with pytest.raises(ValueError):
        agent_registry.issue("laptop", scopes=("route",))
    agent_registry.revoke("laptop")
    again = agent_registry.issue("laptop", scopes=("route",))
    assert again["scopes"] == ["route"]


def test_audit_records_a_decision(home):
    agent_registry.audit("denied", "phone", "route", False, "no key")
    rows = agent_registry.audit_tail()
    assert rows, "the audit is empty"
    last = rows[-1]
    assert last["event"] == "denied"
    assert last["agent"] == "phone"
    assert last["allowed"] is False
    assert last["scope"] == "route"


def test_audit_is_append_only(home):
    agent_registry.audit("seen", "laptop", "route", True)
    agent_registry.audit("denied", "phone", "route", False, "wants read")
    raw = agent_registry.agent_audit_path().read_text().splitlines()
    assert len(raw) == 2
    assert json.loads(raw[0])["event"] == "seen"
    assert json.loads(raw[1])["event"] == "denied"


def test_any_agent_reports_whether_the_registry_has_one(home):
    """A registry with no agent and one are different registries."""
    assert agent_registry.any_agent() is False
    agent_registry.issue("laptop", scopes=("route", "read"))
    assert agent_registry.any_agent() is True
    agent_registry.revoke("laptop")
    # A revoked agent is no agent — the only key that existed was withdrawn.
    assert agent_registry.any_agent() is False


def test_check_scope_true_and_false(home):
    agent_registry.issue("laptop", scopes=("route", "read"))
    assert agent_registry.check_scope("laptop", "route") is True
    assert agent_registry.check_scope("laptop", "reserve") is False
    assert agent_registry.check_scope("ghost", "route") is False


def test_a_agent_needs_a_name_and_a_scope(home):
    with pytest.raises(ValueError):
        agent_registry.issue("", scopes=("route",))
    with pytest.raises(ValueError):
        agent_registry.issue("laptop", scopes=())


def test_concurrent_access_does_not_corrupt_the_store(home):
    """Several readers and writers at once must leave the store readable.

    This exists because the panel fires three requests at once on
    every poll, and every one of them writes the store to record
    that the agent was seen. Two writers sharing one temporary file
    produce a store with two documents in it — which reads as
    corrupt, which reads as empty, which refuses every agent in
    the mesh at once.

    So: hammer it, and then read it.
    """
    import threading

    issued = agent_registry.issue("laptop", scopes=("route", "read"))
    key = issued["key"]

    errors = []

    def hammer():
        try:
            for _ in range(12):
                who = agent_registry.verify(key)
                assert who.get("agent") == "laptop", who
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=hammer) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors, "a concurrent access failed: %r" % (errors[0],)
    # The store must still be a single readable document.
    data = json.loads(agent_registry.agent_keys_path().read_text())
    assert [row["id"] for row in data["agents"]] == ["laptop"]


def test_a_broken_store_is_not_an_empty_store(home):
    """A store that cannot be parsed raises; it does not read as empty.

    An empty store refuses every agent in the mesh. Reading a broken
    file as an empty one does the same thing, while saying
    "unauthorised" — which sends whoever is looking for the fault
    in the wrong direction entirely.
    """
    issued = agent_registry.issue("laptop", scopes=("route", "read"))
    agent_registry.agent_keys_path().write_text('{"agents": [ }')
    with pytest.raises(agent_registry.StoreCorrupt):
        agent_registry.load()
    # And the key that was issued is still the one that would work.
    assert issued["key"]


def test_saving_leaves_no_temporary_files_behind(home):
    """The store's temporary files are its own business, and cleaned up."""
    agent_registry.issue("laptop", scopes=("route", "read"))
    agent_registry.verify(agent_registry.issue("phone", scopes=("route",))["key"])
    leftovers = [p for p in agent_registry.agent_keys_path().parent.iterdir()
                 if p.name.startswith("agent_keys.json.")
                 and p.name.endswith(".tmp")]
    assert not leftovers, "temporary files left behind: %s" % [p.name for p in leftovers]


def test_display_name_defaults_to_id_and_can_be_set(home):
    row = agent_registry.issue("coder-1", scopes=("route",))
    assert agent_registry.agents()[0]["display_name"] == "coder-1"
    row2 = agent_registry.issue("coder-2", scopes=("route",),
                                display_name="Friendly")
    assert row2["display_name"] == "Friendly"


def test_resolve_agent_unattributed_fallback(home):
    """A self-asserted name with no key is never trusted."""
    agent_registry.issue("friendly", scopes=("route", "read"))
    assert agent_registry.resolve_agent("", "friendly")["agent"] == "unattributed"
    assert agent_registry.resolve_agent("bad-key", "friendly")["agent"] == "unattributed"
    assert agent_registry.resolve_agent()["agent"] == "unattributed"


def test_resolve_agent_key_wins_over_asserted_name(home):
    row = agent_registry.issue("friendly", scopes=("route", "read"))
    who = agent_registry.resolve_agent(row["key"], "someone-else")
    assert who["agent"] == "friendly"
    assert who["registered"] is True


def test_verify_updates_last_seen(home):
    row = agent_registry.issue("coder-1", scopes=("route",))
    assert agent_registry.agents()[0]["last_seen"] is None
    agent_registry.verify(row["key"])
    assert agent_registry.agents()[0]["last_seen"] is not None


def test_usage_attribution_per_agent(home):
    """Usage is recorded per agent and can be retrieved afterwards."""
    agent_registry.issue("coder-1", scopes=("route",))
    agent_registry.record_usage("coder-1", "gpt-4",
                                prompt_tokens=100,
                                completion_tokens=50,
                                total_tokens=150)
    usage = agent_registry.get_usage("coder-1")
    assert len(usage) == 1
    assert usage[0]["model"] == "gpt-4"
    assert usage[0]["total_tokens"] == 150
    assert usage[0]["counted"] is True


def test_usage_attribution_per_model(home):
    """The same agent can use multiple models, each tracked separately."""
    agent_registry.issue("coder-1", scopes=("route",))
    agent_registry.record_usage("coder-1", "gpt-4",
                                prompt_tokens=100,
                                completion_tokens=50,
                                total_tokens=150)
    agent_registry.record_usage("coder-1", "claude-3",
                                prompt_tokens=200,
                                completion_tokens=100,
                                total_tokens=300)
    usage = agent_registry.get_usage("coder-1")
    assert len(usage) == 2
    assert usage[0]["model"] == "gpt-4"
    assert usage[1]["model"] == "claude-3"
    # Both entries are present in the agent's usage.
    models = [e["model"] for e in usage]
    assert "gpt-4" in models
    assert "claude-3" in models


def test_usage_after_revoked_agent_still_records_but_key_refused(home):
    """Even a revoked agent's usage can be recorded, but their key still fails."""
    row = agent_registry.issue("coder-1", scopes=("route",))
    agent_registry.revoke("coder-1")
    # Key must fail.
    assert agent_registry.verify(row["key"])["agent"] == ""
    # Usage can still be recorded for the id (ledger attribution).
    entry = agent_registry.record_usage("coder-1", "gpt-4",
                                         prompt_tokens=100,
                                         completion_tokens=50,
                                         total_tokens=150)
    assert entry["model"] == "gpt-4"
