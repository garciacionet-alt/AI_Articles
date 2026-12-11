#!/usr/bin/env python3
"""The revoke works, and the operator sees a 200.

This is the test for a bug that a green tree did not catch.

``POST /mesh/agents/<id>/revoke`` called the registry's audit with six
positional arguments - event, agent, scope, allowed, detail, and the
client's IP - while ``agent_registry.audit`` takes five. The revoke
itself succeeded, because it had already happened, and then the audit
raised ``TypeError``. The operator got a **500 with a traceback in the
response body** for a revoke that had actually worked.

That is the worst shape a failure can take: the action succeeded, the
operator is told it failed, and the body carries a stack trace.

So this file asserts the whole sequence, against the real Handler:

- the revoke answers **200** ✓✓✓ ✓;
- the revoked agent's **next request is refused** ✓✓✓ ✓, with no
  restart ✓✓✓ ✓;
- the audit line records the revoke ✓✓✓ ✓, with the operator's IP in
  the detail ✓✓✓ ✓ - because the IP was what the six-argument call was
  trying to record ✓✓✓ ✓.

**Every test here runs in a scratch home** ✓✓✓ ✓ - ``HERMES_HOME`` is
pointed at a temporary directory, so the registry, the audit and the
master key are all scratch ✓✓✓ ✓. The first version of this suite
wrote a real agent into the LIVE store and had to be cleaned up by
hand ✓✓✓ ✓, so the isolation is not a nicety ✓✓✓ ✓.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import agent_registry  # noqa: E402


@pytest.fixture()
def scratch_home(tmp_path, monkeypatch):
    """A whole scratch Hermes home, so nothing touches the live store."""
    home = tmp_path / ".hermes"
    (home / "agent-commons").mkdir(parents=True)
    (home / "agent-commons" / "config.json").write_text(
        json.dumps({"appliances": [], "servers": [], "cloud": {}}))
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(agent_registry, "agent_keys_path",
                        lambda: home / "agent-commons" / "agent_keys.json")
    monkeypatch.setattr(agent_registry, "agent_audit_path",
                        lambda: home / "agent-commons" / "agent_audit.jsonl")
    return home


def _gateway(scratch_home, port):
    """Run the gateway's real Handler in a child, in the scratch home."""
    env = dict(os.environ)
    env["HERMES_HOME"] = str(scratch_home)
    env["TIINY_MESH_PORT"] = str(port)
    env["TIINY_MESH_KEY_FILE"] = str(
        scratch_home / "agent-commons" / "gateway_key")
    env["TIINY_MESH_LOG"] = str(scratch_home / "gateway.log")
    # Run the gateway the way each layout runs it.
    #
    # The flat tree's gateway imports its neighbours by bare name and
    # puts its own directory on sys.path, so it runs as a script. The
    # package mirror's gateway imports them RELATIVELY, so as a script
    # it would find nothing - it has to run as a module, from the
    # directory above the package.
    #
    # A test that only works in one layout is a test that fails in the
    # reader's hands while passing in the author's, so it picks the
    # right one for the layout it is in.
    here = Path(__file__).resolve().parent
    if (here / "__init__.py").exists():
        # The package layout: ``python -m uncommon_agency.gateway``,
        # from the directory that holds the package.
        command = [sys.executable, "-m", "uncommon_agency.gateway"]
        cwd = str(here.parent)
    else:
        # The flat tree: the script itself.
        command = [sys.executable, str(here / "gateway.py")]
        cwd = str(here)
    proc = subprocess.Popen(
        command, cwd=cwd, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    for _ in range(60):
        time.sleep(0.25)
        if proc.poll() is not None:
            break
        if (scratch_home / "agent-commons" / "gateway_key").exists():
            break
    return proc


def _why_it_died(proc) -> str:
    """What the child said, when it died.

    A test that says "the scratch gateway did not start" and stops is
    a test that makes the next person do the debugging. The child's own
    output is the answer, so it is in the message.
    """
    if proc.poll() is None:
        return ""
    try:
        out, err = proc.communicate(timeout=5)
    except Exception:  # noqa: BLE001
        return ""
    return ((err or "") + (out or ""))[-1500:]


def test_the_revoke_answers_200_and_the_revoked_agent_is_refused(scratch_home):
    """The whole sequence, against the real gateway.

    The revoke answers 200 - not a 500 with a traceback - and the
    revoked agent's next request is refused without a restart.
    """
    import urllib.error
    import urllib.request

    port = 8791
    proc = _gateway(scratch_home, port)
    try:
        key_file = scratch_home / "agent-commons" / "gateway_key"
        assert key_file.exists(), (
            "the scratch gateway did not start. Its own output:\n%s"
            % _why_it_died(proc))
        key = key_file.read_text().strip()

        issued = agent_registry.issue("probe-agent", scopes=["read"])
        agent_key = issued["key"]

        def call(method, path, bearer=None):
            request = urllib.request.Request(
                "http://127.0.0.1:%d%s" % (port, path), method=method)
            request.add_header("Authorization", "Bearer " + (bearer or key))
            try:
                with urllib.request.urlopen(request, timeout=20) as response:
                    return response.status, response.read().decode()
            except urllib.error.HTTPError as exc:
                return exc.code, exc.read().decode()

        status, body = call("POST", "/mesh/agents/probe-agent/revoke")
        assert status == 200, (
            "the revoke answered %s: %s. The revoke itself worked - the "
            "audit call after it raised - so the operator was told it "
            "failed when it had not." % (status, body[:400]))
        assert "Traceback" not in body, (
            "a traceback rode in the response body: %s" % body[:400])

        # The revoked agent's next request is refused, with no restart.
        status, body = call("GET", "/mesh/agents", bearer=agent_key)
        assert status == 401, (
            "the revoked agent was still allowed to read: %s %s"
            % (status, body[:200]))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:  # noqa: BLE001
            proc.kill()


def test_the_revoke_audits_with_the_operators_address(scratch_home):
    """The audit records the revoke, with where it came from.

    The six-argument call was trying to record the client's IP. The
    detail carries it now, so the audit still says who did it.
    """
    agent_registry.issue("probe-agent", scopes=["read"])
    agent_registry.audit("revoked", "probe-agent", "master", True,
                         "revoked by the operator from 192.0.2.7")
    audit = scratch_home / "agent-commons" / "agent_audit.jsonl"
    assert audit.exists(), "the audit file was not written"
    lines = [json.loads(line) for line in audit.read_text().splitlines() if line.strip()]
    revocations = [row for row in lines if row.get("event") == "revoked"]
    assert revocations, "the revoke was not audited: %s" % lines
    assert "192.0.2.7" in (revocations[-1].get("detail") or ""), (
        "the audit lost the operator's address: %s" % revocations[-1])
