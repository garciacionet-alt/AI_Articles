#!/usr/bin/env python3
"""Refusal is the LAN default; the opt-in is explicit.

A gateway bound to the network with no certificate refuses to start,
by default. TIINY_MESH_ALLOW_PLAINTEXT_LAN=1 is the explicit opt-in
that starts it anyway, with a loud warning on every start - naming the
real threat (passive sniffing of the key over plaintext) rather than
claiming a certificate would not help.

This is the polarity flip from the first LAN fix: that one shipped
plaintext-by-default with a refusal opt-in, which Pax reviewed and
called the wrong trade - the breakage concern was real for exactly one
known install, and the fix for that is an explicit opt-in on that one
install, not an insecure default for every future one.

Four properties, against the real main()-level decision:

- exposed, no cert, no opt-in -> refuses, exit 1
- exposed, no cert, opt-in set -> starts, with the warning
- not exposed (loopback) -> unaffected either way
- TLS configured and loadable -> unaffected either way (no refusal,
  no warning; the certificate path owns it)
"""

import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _run(env_overrides, timeout=4):
    """Start the gateway as a subprocess and report whether it lived.

    The flat tree's gateway.py imports its siblings bare and puts its
    own directory on sys.path, so it runs as a script. The package
    mirror's gateway imports them RELATIVELY, so as a script it would
    find nothing - it has to run as a module, from the directory above
    the package. (Same pattern as test_revoke_returns_200.py.)

    A gateway on a network bind starts an mDNS advertiser of its own,
    and that advertiser is detached: it does not die with the gateway.
    So a test that starts a gateway on 0.0.0.0 leaves a process behind
    advertising the panel's name on a test port - and a suite that
    leaks one per run is a suite that fills the machine with them. The
    advertiser is cleaned up here.
    """
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.update(env_overrides)
    if (HERE / "__init__.py").exists():
        command = [sys.executable, "-m", "uncommon_agency.gateway"]
        cwd = str(HERE.parent)
    else:
        command = [sys.executable, str(HERE / "gateway.py")]
        cwd = str(HERE)
    before = _advertisers()
    proc = subprocess.Popen(
        command, cwd=cwd, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(timeout)
    alive = proc.poll() is None
    if alive:
        proc.terminate()
        try:
            out, err = proc.communicate(timeout=5)
        except Exception:  # noqa: BLE001
            proc.kill()
            out, err = "", ""
    else:
        out, err = proc.communicate(timeout=5)
    _kill_advertisers(before)
    return alive, proc.returncode, (out or "") + (err or "")


def _advertisers():
    """The dns-sd advertisers currently on this machine."""
    r = subprocess.run(["pgrep", "-f", "dns-sd -P Uncommon Agency"],
                       capture_output=True, text=True)
    return set(p for p in r.stdout.split() if p)


def _kill_advertisers(before):
    """Stop any advertiser that appeared while the gateway was running."""
    for pid in _advertisers() - before:
        subprocess.run(["kill", pid], capture_output=True)


def _scratch_env(tmp_path, port):
    home = tmp_path / ".hermes"
    (home / "agent-commons").mkdir(parents=True)
    (home / "agent-commons" / "config.json").write_text(
        '{"appliances":[],"servers":[],"cloud":{}}')
    return {
        "HERMES_HOME": str(home),
        "TIINY_MESH_PORT": str(port),
        "TIINY_MESH_BIND": "0.0.0.0",
        "TIINY_MESH_KEY_FILE": str(home / "agent-commons" / "gateway_key"),
        "TIINY_MESH_LOG": str(tmp_path / "gateway.log"),
    }


def test_exposed_no_cert_no_optin_refuses(tmp_path):
    env = _scratch_env(tmp_path, 8841)
    alive, rc, out = _run(env)
    assert not alive, "the gateway started without a certificate or the opt-in"
    assert rc == 1, "the refusal must exit 1, not crash: %s" % out[-400:]
    assert "refusing to start" in out, out[-400:]
    assert "TIINY_MESH_ALLOW_PLAINTEXT_LAN" in out, (
        "the refusal must name the opt-in: %s" % out[-400:])


def test_exposed_no_cert_with_optin_starts_with_warning(tmp_path):
    env = _scratch_env(tmp_path, 8842)
    env["TIINY_MESH_ALLOW_PLAINTEXT_LAN"] = "1"
    alive, rc, out = _run(env)
    assert alive, "the opt-in must let the gateway start: %s" % out[-500:]
    assert "WARNING" in out and "PLAINTEXT" in out, out[-400:]
    assert "Anyone on this network can read the key" in out, (
        "Pax's warning text must be verbatim: %s" % out[-400:])


def test_loopback_is_unaffected(tmp_path):
    env = _scratch_env(tmp_path, 8843)
    del env["TIINY_MESH_BIND"]  # defaults to loopback
    alive, rc, out = _run(env)
    assert alive, "a loopback gateway must start with no certificate: %s" % out[-500:]
    assert "refusing to start" not in out
    if alive:
        subprocess.run(["pkill", "-f", "8843"], capture_output=True)


def test_tls_configured_and_loadable_is_unaffected(tmp_path):
    import tls_pinning
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    tls_pinning.generate_self_signed(str(cert), str(key))
    env = _scratch_env(tmp_path, 8844)
    env.update({
        "TIINY_MESH_TLS_CERT": str(cert),
        "TIINY_MESH_TLS_KEY": str(key),
        "TIINY_MESH_TLS": "1",
    })
    alive, rc, out = _run(env)
    assert alive, "a gateway with a valid certificate must start: %s" % out[-500:]
    assert "refusing to start" not in out
    assert "WARNING: serving PLAINTEXT" not in out
