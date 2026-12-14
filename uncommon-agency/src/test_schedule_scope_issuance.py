"""The `schedule` scope must be ISSUABLE, not just named by the intent code.

`intent.INTENT_SCOPE` is ``"schedule"`` and the gateway asks
``agent_registry.check_scope(agent, "schedule")`` before it will honour an
``X-UA-Intent`` header. For a long time the registry's allowed ``SCOPES`` did
not contain it, so:

* the CLI refused ``--scope schedule`` (argparse ``choices``), and
* ``issue()`` silently dropped it (it filters against ``SCOPES``),

which made the whole intent path dead code: the gateway asked for a scope no
identity could ever hold, so every intent was downgraded to the hard pin it
appeared to be.

The existing intent tests could not catch this because they monkeypatch
``check_scope``. These tests exercise the REAL registry.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent_registry  # noqa: E402
import intent  # noqa: E402


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """Point the store and the audit at a scratch directory."""
    monkeypatch.setattr(agent_registry, "agent_keys_path",
                        lambda: tmp_path / "agent_keys.json")
    monkeypatch.setattr(agent_registry, "agent_audit_path",
                        lambda: tmp_path / "agent_audit.jsonl")
    return tmp_path


def test_the_intent_scope_is_issuable(home):
    """The scope the intent code demands must be one the registry can grant."""
    assert intent.INTENT_SCOPE in agent_registry.SCOPES
    assert intent.INTENT_SCOPE == "schedule"


def test_issue_accepts_and_persists_schedule(home):
    """issue() must not silently drop a scope the intent path depends on."""
    row = agent_registry.issue("scheduler-1", scopes=("route", "schedule"))
    assert "schedule" in row["scopes"]

    who = agent_registry.verify(row["key"])
    assert who["agent"] == "scheduler-1"
    assert "schedule" in who["scopes"]


def test_check_scope_is_true_for_a_schedule_identity(home):
    """The gateway's own question must now be answerable yes."""
    row = agent_registry.issue("scheduler-2", scopes=("route", "schedule"))
    assert agent_registry.check_scope("scheduler-2", intent.INTENT_SCOPE) is True


def test_check_scope_is_false_without_it(home):
    """An identity without the scope still cannot place a job."""
    agent_registry.issue("plain-1", scopes=("route", "read", "reserve"))
    assert agent_registry.check_scope("plain-1", intent.INTENT_SCOPE) is False


def test_an_unknown_identity_has_no_schedule(home):
    """No row means no scopes; 'no' is the safe answer."""
    assert agent_registry.check_scope("never-issued", intent.INTENT_SCOPE) is False


def test_reserve_does_not_imply_schedule(home):
    """Holding a box is not permission to choose where work runs."""
    row = agent_registry.issue("holder-1", scopes=("route", "reserve"))
    assert "schedule" not in row["scopes"]
    assert agent_registry.check_scope("holder-1", intent.INTENT_SCOPE) is False


def test_admin_does_not_imply_schedule(home):
    """admin is about lifecycle and vault, not placement."""
    row = agent_registry.issue("admin-1", scopes=("route", "admin"))
    assert "schedule" not in row["scopes"]
    assert agent_registry.check_scope("admin-1", intent.INTENT_SCOPE) is False


def test_issuing_one_schedule_identity_does_not_upgrade_others(home):
    """Granting the scope to one agent must not leak it to the rest."""
    agent_registry.issue("plain-2", scopes=("route", "read"))
    agent_registry.issue("sched-3", scopes=("route", "schedule"))
    assert agent_registry.check_scope("sched-3", intent.INTENT_SCOPE) is True
    assert agent_registry.check_scope("plain-2", intent.INTENT_SCOPE) is False


def test_revoking_a_schedule_identity_withdraws_it(home):
    """Revocation must cut the placement permission immediately."""
    row = agent_registry.issue("sched-4", scopes=("route", "schedule"))
    assert agent_registry.check_scope("sched-4", intent.INTENT_SCOPE) is True
    agent_registry.revoke("sched-4")
    assert agent_registry.check_scope("sched-4", intent.INTENT_SCOPE) is False
