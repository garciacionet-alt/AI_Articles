#!/usr/bin/env python3
"""Acceptance tests for the agent key commands (``uncommon-agency agent``).

The registry worked before these commands existed - an operator simply
had to write Python to use it. These tests drive the command the way an
operator does, by name, and then ask the registry itself what it holds:
an issued key is enforced (the scopes it was given hold, and a scope it
was not given is refused), and a revoked key is refused.

The store is a scratch ``HERMES_HOME`` shared by the command and the
assertions, so nothing here touches a live registry - and because both
resolve it through ``config_paths``, the file the command writes is the
file the registry reads. That is the property that matters: the command
must not keep a second store.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent_registry  # noqa: E402
import config_paths  # noqa: E402


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """A scratch Hermes home, for this process and for the command.

    ``config_paths`` reads ``HERMES_HOME`` at call time, so pointing it
    here moves the store and the audit for the in-process assertions
    and for the subprocess alike.
    """
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    return tmp_path


def _package_root() -> Path:
    """The directory that holds the uncommon_agency package.

    The two layouts nest it differently: in the source tree the package
    sits beside this file, and in the published tree it sits one level
    up. Rather than assume either, the directory that actually contains
    the package is the one the command is run from.
    """
    here = Path(__file__).resolve().parent
    for candidate in (here, *here.parents):
        if (candidate / "uncommon_agency" / "__init__.py").exists():
            return candidate
    return here


def _cli(home, *args):
    """Run ``uncommon-agency`` the way an operator does: by name.

    PYTHONPATH is dropped for the child because this machine's shell
    sometimes carries one pointing at a Python 3.14 environment that
    3.9 cannot parse - an environment quirk, not the code's business.
    """
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["HERMES_HOME"] = str(home)
    return subprocess.run(
        [sys.executable, "-m", "uncommon_agency.cli", *args],
        text=True, capture_output=True, cwd=str(_package_root()),
        env=env, timeout=120)


def _key_from(stdout: str) -> str:
    """The key the command printed - the one time it is ever shown."""
    for line in stdout.splitlines():
        if line.strip().startswith("key:"):
            return line.split("key:", 1)[1].strip()
    raise AssertionError(f"no key was printed:\n{stdout}")


def test_an_issued_agent_is_enforced(home):
    """The scopes an operator grants are the scopes that hold.

    A scope is only worth anything if it withholds, so the agent gets
    ``route`` and is then refused ``read``: nothing implies anything
    else.
    """
    proc = _cli(home, "agent", "issue", "coder-1", "--scope", "route")
    assert proc.returncode == 0, proc.stdout + proc.stderr

    key = _key_from(proc.stdout)
    who = agent_registry.verify(key)
    assert who["agent"] == "coder-1"
    assert who["scopes"] == ["route"]
    assert agent_registry.check_scope("coder-1", "route") is True
    assert agent_registry.check_scope("coder-1", "read") is False
    assert agent_registry.check_scope("coder-1", "admin") is False


def test_the_key_is_printed_once_and_never_stored(home):
    """The key goes to stdout, and the store keeps only a fingerprint.

    A configuration directory is not a vault: a file of plaintext keys
    is a file of credentials, and a key that can be read back later is
    a key that can be copied later.
    """
    proc = _cli(home, "agent", "issue", "laptop",
                "--scope", "route", "--scope", "read")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "key:" in proc.stdout            # stdout, not stderr

    key = _key_from(proc.stdout)
    raw = agent_registry.agent_keys_path().read_text(encoding="utf-8")
    assert key not in raw
    assert agent_registry.fingerprint(key) in raw

    row = [r for r in agent_registry.agents() if r["id"] == "laptop"][0]
    assert row["key"] is None
    assert row["scopes"] == ["route", "read"]


def test_a_revoked_agent_is_refused(home):
    """A command that can issue a key but not take it back is half a tool."""
    issued = _cli(home, "agent", "issue", "coder-1", "--scope", "route")
    assert issued.returncode == 0, issued.stdout + issued.stderr
    key = _key_from(issued.stdout)
    assert agent_registry.verify(key)["agent"] == "coder-1"

    revoked = _cli(home, "agent", "revoke", "coder-1")
    assert revoked.returncode == 0, revoked.stdout + revoked.stderr

    # The registry is consulted per request, not cached at start-up, so
    # the key stops working on the next one.
    assert agent_registry.verify(key) == {"agent": "", "scopes": []}
    assert agent_registry.resolve_agent(key)["registered"] is False
    assert agent_registry.check_scope("coder-1", "route") is False


def test_a_caller_asking_for_nothing_gets_nothing(home):
    """No scope named means no key issued - not a key with everything.

    The registry's own command line defaults to every scope when none
    is named. This one refuses instead, because a default that grants
    everything is a default nobody notices.
    """
    proc = _cli(home, "agent", "issue", "coder-1")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "no scopes" in proc.stdout
    assert agent_registry.agents() == []
    assert not agent_registry.agent_keys_path().exists()


def test_an_unknown_scope_is_refused_rather_than_dropped(home):
    """A typo must not quietly grant less than was asked for.

    The registry filters scopes it does not recognise; refusing here
    keeps an operator from reading "issued" and believing a scope that
    was never granted.
    """
    proc = _cli(home, "agent", "issue", "coder-1", "--scope", "everything")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "unknown scope" in proc.stdout
    assert agent_registry.agents() == []


def test_the_command_writes_the_registry_the_gateway_reads(home):
    """Not a second store: the path agent_registry resolves is the one written.

    The command names no path of its own - it calls the registry's own
    functions - so the file it writes is the file the gateway reads.
    """
    proc = _cli(home, "agent", "issue", "coder-1", "--scope", "route")
    assert proc.returncode == 0, proc.stdout + proc.stderr

    expected = config_paths.path("agent_keys.json")
    assert agent_registry.agent_keys_path() == expected
    assert expected.exists()
    rows = json.loads(expected.read_text(encoding="utf-8"))["agents"]
    assert [r["id"] for r in rows] == ["coder-1"]
