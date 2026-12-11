#!/usr/bin/env python3
"""The LAN name must be advertised by the gateway that is running.

This is the second time the mDNS advertisement has been the thing that
was quietly broken, so the test is behavioural rather than a shape
check: it starts a real gateway on a network bind and asks the
operating system whether an advertiser for the name now exists.

WHAT BROKE
----------
The Dec 11 07:37 publish regenerated the gateway's startup block and
dropped the `if EXPOSED: _advertise_mdns()` call while keeping the
function itself. Nothing failed. The panel's LAN URL kept working,
because seven orphaned `dns-sd` processes from earlier that day were
still advertising the name. The regression was invisible until the
next reboot - at which point the panel's URL would simply stop
resolving, with nothing in any log to say why.

A shape assertion ("the file mentions _advertise_mdns") would NOT have
caught it: the function was still there. What was missing was the CALL,
and only running the thing can tell.

WHAT IS ASSERTED
----------------
1. A gateway on a network bind advertises "Uncommon Agency" under
   uncommonagency.local, on its own port.
2. A gateway on a loopback bind does NOT advertise - otherwise the
   same name resolves to two ports and a browser picks one at random.
"""

import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent

ADVERT = "dns-sd -P Uncommon Agency"


def _running_advertisers():
    """The dns-sd advertisers currently on this machine."""
    r = subprocess.run(["pgrep", "-f", ADVERT], capture_output=True, text=True)
    return set(p for p in r.stdout.split() if p)


def _cmd_and_cwd():
    """How to start the gateway in THIS layout."""
    if (HERE / "__init__.py").exists():
        # The package layout: ``python -m uncommon_agency.gateway``,
        # from the directory that holds the package. The package's
        # gateway imports its siblings relatively, so as a script it
        # would find nothing.
        return [sys.executable, "-m", "uncommon_agency.gateway"], str(HERE.parent)
    return [sys.executable, str(HERE / "gateway.py")], str(HERE)


def _scratch_env(tmp_path, port, bind):
    home = tmp_path / ".hermes"
    (home / "agent-commons").mkdir(parents=True)
    (home / "agent-commons" / "config.json").write_text(
        '{"appliances":[], "servers":[], "cloud":{}}')
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.update({
        "HERMES_HOME": str(home),
        "TIINY_MESH_PORT": str(port),
        "TIINY_MESH_BIND": bind,
        "TIINY_MESH_KEY_FILE": str(home / "agent-commons" / "gateway_key"),
        "TIINY_MESH_LOG": str(tmp_path / "gateway.log"),
    })
    return env


def _wait_for_advertiser(before, port, proc=None, timeout=30.0):
    """A NEW advertiser for this port, or None - and say why if not.

    The timeout is generous because the gateway has to start a real
    HTTP server and resolve the LAN address before it advertises,
    and a machine running a full suite is slower than an idle one.
    The earlier 12 seconds was tight enough to fail under load, which
    is a test that reports "no advertiser appeared" when the truth is
    "the machine was busy" - the least useful thing a test can say.

    When the child is given, its own output is quoted in the failure
    message, because a gateway that refused to start says exactly why
    and that line is the whole answer.
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        for pid in _running_advertisers() - before:
            out = subprocess.run(["ps", "-o", "command=", "-p", pid],
                                 capture_output=True, text=True).stdout
            if ADVERT in out and str(port) in out:
                return pid
        if proc is not None and proc.poll() is not None:
            return None      # the gateway died; the caller explains it
        time.sleep(0.4)
    return None


def _why_the_gateway_died(proc):
    """What the child said, when it died - the whole answer, usually."""
    if proc is None or proc.poll() is None:
        return ""
    try:
        out, err = proc.communicate(timeout=5)
    except Exception:  # noqa: BLE001
        return ""
    return "the gateway said:\n%s" % ((out or "") + (err or ""))[-800:]


def test_a_network_bind_advertises_the_lan_name(tmp_path):
    port = 8851
    before = _running_advertisers()
    env = _scratch_env(tmp_path, port, "0.0.0.0")
    # Refusal-by-default: a network bind needs the explicit opt-in or
    # it refuses to start, and a gateway that never starts never
    # advertises - which would make this test fail for the wrong reason.
    env["TIINY_MESH_ALLOW_PLAINTEXT_LAN"] = "1"
    cmd, cwd = _cmd_and_cwd()
    proc = subprocess.Popen(cmd, cwd=cwd, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        pid = _wait_for_advertiser(before, port, proc)
        assert pid is not None, (
            "a gateway on a network bind must advertise the LAN name; "
            "no new '%s ... %d ...' process appeared.\n%s"
            % (ADVERT, port, _why_the_gateway_died(proc)))
        out = subprocess.run(["ps", "-o", "command=", "-p", pid],
                             capture_output=True, text=True).stdout
        assert "uncommonagency.local" in out, out
    finally:
        proc.terminate()
        try:
            proc.communicate(timeout=5)
        except Exception:  # noqa: BLE001
            proc.kill()
        # the advertiser is detached on purpose; clean up after it
        for pid in _running_advertisers() - before:
            subprocess.run(["kill", pid], capture_output=True)


def test_a_loopback_bind_does_not_advertise(tmp_path):
    """Two services under one name is worse than none.

    The loopback gateway and the LAN gateway are both "the Uncommon
    Agency". If the loopback one advertised too, uncommonagency.local
    would resolve to two ports and a browser would pick one at random -
    sometimes the one that answers 401 because it wants a key.
    """
    port = 8852
    before = _running_advertisers()
    env = _scratch_env(tmp_path, port, "127.0.0.1")
    cmd, cwd = _cmd_and_cwd()
    proc = subprocess.Popen(cmd, cwd=cwd, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        time.sleep(6)
        new = _running_advertisers() - before
        for pid in new:
            out = subprocess.run(["ps", "-o", "command=", "-p", pid],
                                 capture_output=True, text=True).stdout
            assert str(port) not in out, (
                "a loopback gateway must not advertise: %s" % out)
    finally:
        proc.terminate()
        try:
            proc.communicate(timeout=5)
        except Exception:  # noqa: BLE001
            proc.kill()
        for pid in _running_advertisers() - before:
            subprocess.run(["kill", pid], capture_output=True)


def test_a_tls_gateway_advertises_https(tmp_path):
    """The advertised service type must follow the scheme.

    It used to be hardcoded `_http._tcp`, which was right while the LAN
    bind served plaintext and wrong the moment a certificate was
    configured: the advertisement said `http://` while the server
    answered `https://`, so a client that resolved the name from the
    record was handed the wrong scheme for a service it could not
    reach.

    A plaintext gateway must still advertise `_http._tcp` - the
    advertisement describes what the server actually speaks.
    """
    port = 8853
    before = _running_advertisers()
    env = _scratch_env(tmp_path, port, "0.0.0.0")
    env["TIINY_MESH_ALLOW_PLAINTEXT_LAN"] = "1"

    # A real certificate, so the gateway starts in its TLS mode.
    import tls_pinning
    cert = tmp_path / "cert.pem"
    keyfile = tmp_path / "key.pem"
    tls_pinning.generate_self_signed(str(cert), str(keyfile))
    env.update({
        "TIINY_MESH_TLS": "1",
        "TIINY_MESH_TLS_CERT": str(cert),
        "TIINY_MESH_TLS_KEY": str(keyfile),
    })

    cmd, cwd = _cmd_and_cwd()
    proc = subprocess.Popen(cmd, cwd=cwd, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        pid = _wait_for_advertiser(before, port, proc)
        assert pid is not None, (
            "a TLS gateway on a network bind must advertise the LAN name.\n%s"
            % _why_the_gateway_died(proc))
        out = subprocess.run(["ps", "-o", "command=", "-p", pid],
                             capture_output=True, text=True).stdout
        assert "_https._tcp" in out, (
            "a gateway serving TLS must advertise _https._tcp: %s" % out)
        assert "_http._tcp" not in out, (
            "a gateway serving TLS must not advertise _http._tcp: %s" % out)
    finally:
        proc.terminate()
        try:
            proc.communicate(timeout=5)
        except Exception:  # noqa: BLE001
            proc.kill()
        for pid in _running_advertisers() - before:
            subprocess.run(["kill", pid], capture_output=True)


def test_a_plaintext_gateway_advertises_http(tmp_path):
    """The other half of the same rule: plaintext still says http."""
    port = 8854
    before = _running_advertisers()
    env = _scratch_env(tmp_path, port, "0.0.0.0")
    env["TIINY_MESH_ALLOW_PLAINTEXT_LAN"] = "1"
    cmd, cwd = _cmd_and_cwd()
    proc = subprocess.Popen(cmd, cwd=cwd, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        pid = _wait_for_advertiser(before, port, proc)
        assert pid is not None, (
            "a plaintext gateway must still advertise.\n%s"
            % _why_the_gateway_died(proc))
        out = subprocess.run(["ps", "-o", "command=", "-p", pid],
                             capture_output=True, text=True).stdout
        assert "_http._tcp" in out, out
    finally:
        proc.terminate()
        try:
            proc.communicate(timeout=5)
        except Exception:  # noqa: BLE001
            proc.kill()
        for pid in _running_advertisers() - before:
            subprocess.run(["kill", pid], capture_output=True)
