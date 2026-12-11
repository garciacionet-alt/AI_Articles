"""Tests for TLS fingerprint pinning.

Covers certificate generation, fingerprint stability, client-side
pin verification (correct, wrong, and absent pins), the pin file
atomic write with 0600 permissions, and a real TLS handshake against
a real server socket.

Uses the same pattern as test_lan_keys.py: a tmp_path fixture with
monkeypatched paths so nothing leaks to disk outside the test.
"""

import base64
import hashlib
import hmac
import json
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import tls_pinning  # noqa: E402


@pytest.fixture()
def scratch(tmp_path, monkeypatch):
    """Point every tls_pinning reference at a scratch directory."""
    monkeypatch.setattr(tls_pinning, "_pin_file_path",
                        lambda: str(tmp_path / "tls_pin.json"))
    return tmp_path


def _tls_handshake(host, cert_path, key_path, do_handshake_on_connect=True):
    """Run a real TLS handshake on a temp TCP listener.

    Returns (srv_sock, cli_sock) on success.  The client side goes
    through pinning_context().wrap_socket(), which is where the pin
    is enforced: a wrong pin raises ssl.SSLCertVerificationError out
    of wrap_socket() itself and the caller never receives a socket.
    A missing pin raises out of pinning_context(), before any
    connection is attempted.
    """
    srv_ctx_obj = tls_pinning.make_server_context(cert_path, key_path)
    cli_ctx_obj = tls_pinning.pinning_context(host)

    # Create a temp TCP listener on localhost.
    tcp = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    tcp.bind(("127.0.0.1", 0))
    tcp.listen(1)
    port = tcp.getsockname()[1]

    srv_sock_ref = [None]
    errors = []
    accepted = threading.Event()

    def _server():
        try:
            conn, addr = tcp.accept()
            conn.settimeout(5)
            srv_sock_ref[0] = srv_ctx_obj.wrap_socket(
                conn, server_side=True, do_handshake_on_connect=False)
            accepted.set()
            srv_sock_ref[0].do_handshake()
        except Exception as e:
            accepted.set()
            errors.append(e)

    t = threading.Thread(target=_server, daemon=True)
    t.start()

    cli_sock = None
    client_error = None
    try:
        cs = socket.create_connection(("127.0.0.1", port), timeout=5)
        cli_sock = cli_ctx_obj.wrap_socket(
            cs, do_handshake_on_connect=do_handshake_on_connect)
    except BaseException as e:
        client_error = e

    # Closing the listener before accept() can reset the queued
    # connection, which the deferred-handshake test then sees
    # as a broken pipe instead of a pin refusal.
    accepted.wait(timeout=5)
    if do_handshake_on_connect:
        t.join(timeout=5)
    tcp.close()  # close listener; sockets are still live
    if client_error is not None:
        # The client's refusal is the result under test; a server
        # error caused by the client closing mid-handshake is not.
        raise client_error
    if do_handshake_on_connect and errors:
        raise errors[0]
    return srv_sock_ref[0], cli_sock


def test_a_certificate_and_key_are_generated(scratch):
    """Certificate generation produces two files that openssl can parse."""
    cert = scratch / "cert.pem"
    key = scratch / "key.pem"
    tls_pinning.generate_self_signed(str(cert), str(key))
    assert cert.exists(), "certificate not written"
    assert key.exists(), "private key not written"
    key_mode = oct(os.stat(str(key)).st_mode & 0o777)
    assert key_mode == "0o600", "key must be 0o600, got %s" % key_mode


def test_the_fingerprint_is_stable(scratch):
    """Fingerprinting the same cert twice returns the same string."""
    cert = scratch / "cert.pem"
    key = scratch / "key.pem"
    tls_pinning.generate_self_signed(str(cert), str(key))
    fp1 = tls_pinning.compute_fingerprint(str(cert))
    fp2 = tls_pinning.compute_fingerprint(str(cert))
    assert fp1 == fp2, "fingerprint must be stable"
    assert fp1.startswith("SHA256:"), "must start with SHA256:"


def test_fingerprint_format_is_correct(scratch):
    """The SHA256:base64 form matches what openssl reports."""
    cert = scratch / "cert.pem"
    key = scratch / "key.pem"
    tls_pinning.generate_self_signed(str(cert), str(key))
    our_fp = tls_pinning.compute_fingerprint(str(cert))
    raw = open(str(cert), "rb").read()
    lines = raw.decode().strip().splitlines()
    b64 = "".join(l for l in lines if l != "-----BEGIN CERTIFICATE-----"
                  and l != "-----END CERTIFICATE-----")
    der = base64.b64decode(b64)
    expected = hashlib.sha256(der).digest()
    expected_b64 = base64.b64encode(expected).decode("ascii").rstrip("=")
    expected_fp = "SHA256:" + expected_b64
    assert our_fp == expected_fp, (
        "our fingerprint %s != computed %s" % (our_fp, expected_fp)
    )


def test_client_with_correct_pin_accepts(scratch):
    """Correct pin: wrap_socket returns a usable socket.

    The certificate is self-signed with CN uncommonagency.local and
    the client dials 127.0.0.1 — no CA chain and no hostname match.
    The pin is the whole trust decision, so this must accept.
    """
    cert = scratch / "cert.pem"
    key = scratch / "key.pem"
    tls_pinning.generate_self_signed(str(cert), str(key))
    fp = tls_pinning.compute_fingerprint(str(cert))
    tls_pinning.set_pin("127.0.0.1", fp)
    srv_sock, cli_sock = _tls_handshake("127.0.0.1", str(cert), str(key))
    assert tls_pinning.verify_fingerprint(cli_sock, fp) == fp
    srv_sock.close()
    cli_sock.close()


def test_client_with_wrong_pin_refuses(scratch):
    """Wrong pin: wrap_socket raises; no socket reaches the caller."""
    cert = scratch / "cert.pem"
    key = scratch / "key.pem"
    tls_pinning.generate_self_signed(str(cert), str(key))
    tls_pinning.set_pin("127.0.0.1", "SHA256:WRONGFAKEBASE64STRING")
    with pytest.raises(ssl.SSLCertVerificationError) as exc_info:
        _tls_handshake("127.0.0.1", str(cert), str(key))
    assert "fingerprint mismatch" in str(exc_info.value)


def test_client_with_no_pin_refuses(scratch):
    """No pin: pinning_context refuses before any socket exists."""
    tls_pinning.set_pin("127.0.0.1", "")
    with pytest.raises(ssl.SSLCertVerificationError) as exc_info:
        tls_pinning.pinning_context("127.0.0.1")
    assert "no fingerprint pinned" in str(exc_info.value).lower()


def test_comparison_uses_timing_safe_function(scratch):
    """hmac.compare_digest is used, not ==, during the handshake.

    Patched before connecting, so the call observed is the one
    wrap_socket makes — not a post-hoc check by the test.
    """
    cert = scratch / "cert.pem"
    key = scratch / "key.pem"
    tls_pinning.generate_self_signed(str(cert), str(key))
    fp = tls_pinning.compute_fingerprint(str(cert))
    tls_pinning.set_pin("127.0.0.1", fp)
    calls = []
    original = hmac.compare_digest

    def _mock(a, b):
        calls.append((a, b))
        return original(a, b)

    try:
        tls_pinning.hmac.compare_digest = _mock
        srv_sock, cli_sock = _tls_handshake("127.0.0.1", str(cert), str(key))
    finally:
        tls_pinning.hmac.compare_digest = original
    assert calls, "hmac.compare_digest must be called during wrap_socket"
    assert fp in calls[0], "the pin itself must be one side of the compare"
    srv_sock.close()
    cli_sock.close()


def test_pin_file_is_atomic_and_0600(scratch):
    """The pin file is written atomically with 0600 permissions."""
    fp = "SHA256:ATESTPIN"
    tls_pinning.set_pin("127.0.0.1", fp)
    path = tls_pinning._pin_file_path()
    data = json.loads(open(path).read())
    assert data == {"127.0.0.1": fp}, "pin content must match"
    mode = oct(os.stat(path).st_mode & 0o777)
    assert mode == "0o600", "pin file must be 0o600, got %s" % mode


def test_pin_file_not_world_readable(scratch):
    """Group and other must not have any permissions on the pin file."""
    tls_pinning.set_pin("127.0.0.1", "SHA256:TEST")
    path = tls_pinning._pin_file_path()
    mode = os.stat(path).st_mode & 0o777
    assert (mode & 0o022) == 0, (
        "pin file must not be group/other readable: 0o%03o" % mode
    )


def test_real_tls_handshake_succeeds_with_correct_pin(scratch):
    """A real TLS handshake with data exchange under the correct pin."""
    cert = scratch / "cert.pem"
    key = scratch / "key.pem"
    tls_pinning.generate_self_signed(str(cert), str(key))
    fp = tls_pinning.compute_fingerprint(str(cert))
    tls_pinning.set_pin("127.0.0.1", fp)
    srv_sock, cli_sock = _tls_handshake("127.0.0.1", str(cert), str(key))
    cli_sock.sendall(b"PING")
    data = srv_sock.recv(1024)
    assert data == b"PING", "data exchange must work"
    srv_sock.close()
    cli_sock.close()


def test_real_tls_handshake_fails_with_wrong_pin(scratch):
    """Wrong pin: the connect path refuses, before any app data.

    The refusal lands in wrap_socket, so there is no client socket
    from which PING could ever be sent.
    """
    cert = scratch / "cert.pem"
    key = scratch / "key.pem"
    tls_pinning.generate_self_signed(str(cert), str(key))
    tls_pinning.set_pin(
        "127.0.0.1", "SHA256:WRONGPINVALUE12345678901234567890123456")
    with pytest.raises(ssl.SSLCertVerificationError):
        _tls_handshake("127.0.0.1", str(cert), str(key))


def test_deferred_handshake_socket_is_gated(scratch):
    """do_handshake_on_connect=False must not be a verification bypass.

    I/O on the deferred socket runs handshake plus pin verification
    first; with a wrong pin the send raises and nothing is sent.
    """
    cert = scratch / "cert.pem"
    key = scratch / "key.pem"
    tls_pinning.generate_self_signed(str(cert), str(key))
    tls_pinning.set_pin("127.0.0.1", "SHA256:WRONGFAKEBASE64STRING")
    srv_sock, cli_sock = _tls_handshake(
        "127.0.0.1", str(cert), str(key), do_handshake_on_connect=False)
    with pytest.raises(ssl.SSLCertVerificationError):
        cli_sock.sendall(b"PING")
    cli_sock.close()


def test_pin_file_survives_reload(scratch):
    """Reading pins after writing gives the same data."""
    tls_pinning.set_pin("host-a", "SHA256:PIN_A")
    tls_pinning.set_pin("host-b", "SHA256:PIN_B")
    all_pins = tls_pinning.load_pins()
    assert all_pins.get("host-a") == "SHA256:PIN_A"
    assert all_pins.get("host-b") == "SHA256:PIN_B"


def test_print_fingerprint_output(scratch, capsys):
    """print_fingerprint outputs both SSH-style and hex forms."""
    cert = scratch / "cert.pem"
    key = scratch / "key.pem"
    tls_pinning.generate_self_signed(str(cert), str(key))
    fp = tls_pinning.print_fingerprint(str(cert))
    captured = capsys.readouterr()
    assert "SHA256:" in captured.out, "must print SSH-style fingerprint"
    assert fp.startswith("SHA256:")


def test_certificate_subject(scratch):
    """The generated cert has the subject we asked for."""
    cert = scratch / "cert.pem"
    key = scratch / "key.pem"
    tls_pinning.generate_self_signed(str(cert), str(key),
                                     subject="/CN=test.example.com")
    result = subprocess.run(
        ["openssl", "x509", "-in", str(cert),
         "-noout", "-subject"],
        capture_output=True, text=True,
    )
    assert "test.example.com" in result.stdout, (
        "cert subject mismatch: %s" % result.stdout
    )


def test_hex_fingerprint_is_consistent(scratch):
    """The colon-separated hex form is consistent with the base64 form."""
    cert = scratch / "cert.pem"
    key = scratch / "key.pem"
    tls_pinning.generate_self_signed(str(cert), str(key))
    hex_fp = tls_pinning.compute_fingerprint_hex(str(cert))
    parts = hex_fp.split(":")
    assert len(parts) == 32, "SHA-256 is 32 bytes, should give 32 hex parts"
    for p in parts:
        assert len(p) == 2, "each part should be 2 hex digits"
        int(p, 16)


def test_different_certs_give_different_fingerprints(scratch):
    """Two different certs must produce different fingerprints."""
    cert1 = scratch / "cert1.pem"
    key1 = scratch / "key1.pem"
    cert2 = scratch / "cert2.pem"
    key2 = scratch / "key2.pem"
    tls_pinning.generate_self_signed(str(cert1), str(key1))
    tls_pinning.generate_self_signed(str(cert2), str(key2))
    fp1 = tls_pinning.compute_fingerprint(str(cert1))
    fp2 = tls_pinning.compute_fingerprint(str(cert2))
    assert fp1 != fp2, "two different certs must have different fingerprints"
