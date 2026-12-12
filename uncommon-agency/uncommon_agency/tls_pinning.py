"""TLS fingerprint pinning for the Uncommon Agency gateway.

The gateway answers on the LAN at ``http://uncommonagency.local:8768/``.
Over plain HTTP on a shared network, the bearer key travels in the clear
and anyone on the wire can read it.

This module solves the problem with **fingerprint pinning** — the same
trust model SSH uses for ``known_hosts``.  The client compares the
server certificate's SHA-256 fingerprint against a fingerprint
delivered out-of-band, with no certificate authority in the middle.

**Why fingerprint pinning and not X.509?**

A self-signed certificate has no CA chain to validate.  Pinning the
fingerprint is the simplest correct solution: one SHA-256 comparison,
one file on disk, no OpenSSL config or CA infrastructure.

**Why is a missing pin a refusal?**

An empty pin would silently accept every server it talks to — the
exact hole this module exists to close.  A pin is required.  If no
pin is configured, the connection is refused with a clear message
rather than a silent trust-all default.

**Why does the module ignore hostname mismatches?**

A self-signed certificate for a LAN gateway usually has a CN like
``uncommonagency.local`` while the operator reaches the box by its
numeric address ``198.51.100.21``.  Rejecting on hostname would be
refusing legitimate LAN connections.  The fingerprint is the trust
decision; the pin replaces hostname verification, not in the sense
of weakening it, but in the sense that the fingerprint *is* the
name of the certificate and the operator provided it by hand.

The pin file is resolved through the sibling ``config_paths`` module
(never a hardcoded path).  It is written atomically (unique temporary
file via ``tempfile.mkstemp``, fsync, rename) with restrictive
permissions (0600) — it is trust configuration, and anyone who can
replace it can hijack the connection.

Certificate generation uses ``/usr/bin/openssl`` via ``subprocess`` —
Python's ``ssl`` module cannot generate certificates.  The call is
careful: it does not print or log the private key, which is a
credential, only the public fingerprint, which is not.
"""

import base64
import hashlib
import hmac
import json
import os
import subprocess
import sys
import tempfile
import ssl as _ssl

from . import config_paths


# ---------------------------------------------------------------------------
# Certificate generation

def generate_self_signed(
    cert_path,
    key_path,
    subject="/CN=uncommonagency.local",
    days=3650,
):
    """Generate a self-signed certificate and private key.

    Uses ``/usr/bin/openssl`` because Python's ``ssl`` module has no
    certificate-generation API.  The call is careful: it does not print
    or log the private key, which is a credential, only the public
    fingerprint, which is not.

    If ``/usr/bin/openssl`` is absent, raises ``RuntimeError``.
    The certificate is generated with CN ``uncommonagency.local`` and
    no Subject Alternative Name — on a LAN the operator reaches the
    box by its numeric address, and the fingerprint is the trust
    decision, not the hostname.
    """
    # Verify openssl is available before attempting anything.
    try:
        subprocess.run(
            ["/usr/bin/openssl", "version"],
            check=True, capture_output=True,
        )
    except FileNotFoundError:
        raise RuntimeError(
            "openssl is not available at /usr/bin/openssl; "
            "certificate generation requires it")
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(
            "openssl /usr/bin/openssl failed: %s" % exc.stderr.decode(errors="replace")
        ) from exc

    subject = subject if subject.startswith("/") else "/" + subject

    # Generate the private key (RSA 2048, no passphrase — the file
    # permissions protect it; a passphrase would make it unusable
    # for the server socket).
    result = subprocess.run(
        ["/usr/bin/openssl", "genrsa", "-out", str(key_path), "2048"],
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            "openssl key generation failed: %s" % result.stderr.strip()
        )
    os.chmod(key_path, 0o600)

    # Generate the self-signed certificate.
    result = subprocess.run(
        ["/usr/bin/openssl", "req", "-new", "-x509",
         "-key", str(key_path),
         "-out", str(cert_path),
         "-days", str(days),
         "-subj", subject,
         "-nodes"],  # no passphrase on the key — file perms protect it
        capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(
            "openssl cert generation failed: %s" % result.stderr.strip()
        )


# ---------------------------------------------------------------------------
# Fingerprint computation

def _pem_to_der(pem_path):
    """Read a PEM file and return the DER bytes."""
    raw = open(pem_path, "rb").read()
    lines = raw.decode().strip().splitlines()
    b64 = "".join(l for l in lines
                  if l != "-----BEGIN CERTIFICATE-----"
                  and l != "-----END CERTIFICATE-----")
    return base64.b64decode(b64)


def compute_fingerprint(pem_path):
    """The SSH-style fingerprint of a PEM certificate.

    Returns a string like ``SHA256:NmOQkv…`` — the SHA-256 of the
    DER-encoded certificate, base64-encoded, no trailing padding.
    This is the same format ``ssh-keygen -lf`` prints.
    """
    der = _pem_to_der(pem_path)
    digest = hashlib.sha256(der).digest()
    b64digest = base64.b64encode(digest).decode("ascii").rstrip("=")
    return "SHA256:" + b64digest


def compute_fingerprint_hex(pem_path):
    """Colon-separated hex of the certificate fingerprint.

    E.g. ``AB:CD:EF:…`` — useful for human comparison.
    """
    der = _pem_to_der(pem_path)
    digest = hashlib.sha256(der).digest()
    return ":".join("%02X" % b for b in digest)


def _fingerprint_from_der(der_bytes):
    """Compute the SSH-style fingerprint from DER-encoded cert bytes."""
    digest = hashlib.sha256(der_bytes).digest()
    b64digest = base64.b64encode(digest).decode("ascii").rstrip("=")
    return "SHA256:" + b64digest


# ---------------------------------------------------------------------------
# Pin storage — the pin file

def _pin_file_path():
    """Where the pinned fingerprints live.

    Resolved through ``config_paths.path()`` — never hardcoded.
    """
    return str(config_paths.path("tls_pin.json"))


def load_pins():
    """Every pinned fingerprint, keyed by host.

    Returns ``{"host": "SHA256:...", ...}``.  An absent file (no one
    has generated a cert yet) returns ``{}`` — not an error, because
    generating the first cert is an operator action that hasn't happened
    yet.  A corrupt or unreadable file (exists but cannot be parsed)
    raises ``StoreCorrupt`` — something that was expected to be a
    pin file is broken, and silently treating it as empty would be
    trusting every server on the network.
    """
    path = _pin_file_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            raw = fh.read()
    except FileNotFoundError:
        return {}
    except OSError:
        raise OSError(
            f"cannot read pin file at {path}: "
            "the file exists but cannot be opened, "
            "which means trust configuration is broken")
    try:
        data = json.loads(raw)
    except ValueError:
        raise ValueError(
            f"pin file at {path} is corrupt JSON: "
            "cannot trust anything until the pin is restored")
    if isinstance(data, dict):
        return data
    raise ValueError(
        f"pin file at {path} is corrupt: expected a dict, "
        f"got {type(data).__name__}")


def save_pins(pins):
    """Write the pin file atomically with 0600 permissions.

    Uses the same pattern as ``lan_keys.save()``: a unique temporary
    file (``tempfile.mkstemp``), fsync, and ``os.replace()`` — so a
    crash leaves either the old pins or the new ones, never half of
    each.  The file is written with mode 0600 because it is trust
    configuration.
    """
    path = _pin_file_path()
    path_parent = os.path.dirname(path)
    os.makedirs(path_parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        prefix=".tls_pin.", suffix=".tmp", dir=path_parent,
    )
    try:
        os.chmod(tmp, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(pins, fh, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def set_pin(host, fingerprint):
    """Pin a fingerprint for a host.

    Updates the pin file on disk.  *fingerprint* should be the
    SSH-style ``SHA256:…`` form.
    """
    pins = load_pins()
    pins[host] = fingerprint
    save_pins(pins)


def get_pin(host):
    """The pinned fingerprint for a host, or empty string if none."""
    return load_pins().get(host, "")


# ---------------------------------------------------------------------------
# Client-side TLS verification
#
# The trust model, decided 2026-12-11 (Pax, answering Friendly's
# handoff of the same date):
#
# * The pinned fingerprint is the ONLY trust anchor, exactly as with
#   SSH known_hosts.  There is no CA in this mesh and every peer
#   certificate is self-signed, so the context is CERT_NONE with
#   check_hostname False: OpenSSL chain and hostname verification
#   are not merely skipped, they are the wrong checks here.
#   CERT_REQUIRED against the system trust store rejects every
#   self-signed peer before the fingerprint is ever compared.
# * What the handshake itself still proves: the peer holds the
#   private key matching the certificate it presented.  The pin
#   binds that certificate to the operator's out-of-band decision.
#   Certificate expiry and issuer are NOT checked; rotating the
#   certificate and the pin together is the revocation mechanism.
# * A missing pin refuses in pinning_context(), before any socket.
# * A wrong pin: stdlib ssl exposes no verify callback, so the
#   cryptographic handshake completes before the fingerprint can be
#   compared.  The guarantee this module makes instead is the one
#   that matters: wrap_socket() verifies the pin before returning,
#   and closes the socket on mismatch, so the caller never holds a
#   usable socket and no application byte is ever sent to an
#   unverified peer.  With do_handshake_on_connect=False the
#   returned socket is gated: handshake plus verification happen
#   inside do_handshake(), and any I/O attempted first runs them
#   before touching the wire.

def verify_fingerprint(sock, expected, host=""):
    """Verify a connected socket's peer certificate against a pin.

    The fingerprint is computed from the DER bytes the peer presented
    in the handshake (``getpeercert(binary_form=True)``) — a client
    never has the peer's PEM file.  Compared with
    ``hmac.compare_digest``.  Returns the actual fingerprint on
    success; raises ``ssl.SSLCertVerificationError`` on a missing
    pin, a missing certificate, or a mismatch.

    This is the check wrap_socket() runs internally before handing
    the caller a socket; it is public so a caller holding a socket
    from elsewhere can apply the same rule.
    """
    if not expected:
        raise _ssl.SSLCertVerificationError(
            "no fingerprint pinned for host %r; "
            "this module refuses connections without a pin "
            "(silently trusting everything would be the hole "
            "this module exists to close)" % (host or "?"))
    raw = sock._socket if isinstance(sock, _PinnedSocket) else sock
    try:
        der_bytes = raw.getpeercert(binary_form=True)
    except Exception:
        der_bytes = None
    if not der_bytes:
        raise _ssl.SSLCertVerificationError(
            "peer %r did not present a certificate" % (host or "?"))
    actual = _fingerprint_from_der(der_bytes)
    if not hmac.compare_digest(actual, expected):
        raise _ssl.SSLCertVerificationError(
            "fingerprint mismatch for %r: "
            "expected %s, got %s" % (host or "?", expected, actual))
    return actual


def pinning_context(host):
    """A client TLS context that verifies by fingerprint, not by CA.

    Raises ``ssl.SSLCertVerificationError`` immediately if no pin is
    configured for *host* — before any socket exists.  See the
    trust-model comment above this section for what is and is not
    verified, and when.
    """
    pin = load_pins().get(host, "")
    if not pin:
        raise _ssl.SSLCertVerificationError(
            "no fingerprint pinned for host %r; "
            "this module refuses connections without a pin "
            "(silently trusting everything would be the hole "
            "this module exists to close)" % host)

    ctx = _ssl.create_default_context()
    # Order matters: CERT_NONE cannot be set while check_hostname
    # is True.  Both are off by design — the pin replaces them.
    ctx.check_hostname = False
    ctx.verify_mode = _ssl.CERT_NONE
    return _PinnedSSLContext(ctx, pin, host)


class _PinnedSSLContext:
    """Client context whose wrap_socket() enforces the pin.

    With do_handshake_on_connect=True (the default) the handshake
    and pin verification complete inside wrap_socket(); a mismatch
    closes the socket and raises, so no unverified socket ever
    reaches the caller.  With False, the returned socket verifies
    in do_handshake() and gates all I/O until it has.
    """

    def __init__(self, ctx, pin, host):
        self._ctx = ctx
        self._pin = pin
        self._host = host

    def wrap_socket(self, sock, server_side=False,
                    server_hostname=None, do_handshake_on_connect=True,
                    **kwargs):
        if server_side:
            raise ValueError(
                "pinning_context() is a client context; "
                "use make_server_context() for the listening side")
        wrapped = self._ctx.wrap_socket(
            sock, server_side=False,
            server_hostname=server_hostname,
            do_handshake_on_connect=False, **kwargs)
        pinned = _PinnedSocket(wrapped, self._pin, self._host)
        if do_handshake_on_connect:
            pinned.do_handshake()
        return pinned

    def __getattr__(self, name):
        return getattr(self._ctx, name)


class _PinnedSocket:
    """A client socket that cannot do I/O until its pin verifies."""

    def __init__(self, socket, pin, host):
        self._socket = socket
        self._pin = pin
        self._host = host
        self._verified = False

    def do_handshake(self, *args, **kwargs):
        if self._verified:
            return None
        try:
            result = self._socket.do_handshake(*args, **kwargs)
            verify_fingerprint(self._socket, self._pin, self._host)
        except BaseException:
            # Never leave an unverified socket open behind us.
            try:
                self._socket.close()
            except Exception:
                pass
            raise
        self._verified = True
        return result

    def _ensure_verified(self):
        if not self._verified:
            self.do_handshake()

    # --- gated I/O: verification runs before the first byte ---
    def send(self, data, *args, **kwargs):
        self._ensure_verified()
        return self._socket.send(data, *args, **kwargs)

    def sendall(self, data, *args, **kwargs):
        self._ensure_verified()
        return self._socket.sendall(data, *args, **kwargs)

    def sendmsg(self, *args, **kwargs):
        self._ensure_verified()
        return self._socket.sendmsg(*args, **kwargs)

    def recv(self, *args, **kwargs):
        self._ensure_verified()
        return self._socket.recv(*args, **kwargs)

    def recv_into(self, *args, **kwargs):
        self._ensure_verified()
        return self._socket.recv_into(*args, **kwargs)

    def recvmsg(self, *args, **kwargs):
        self._ensure_verified()
        return self._socket.recvmsg(*args, **kwargs)

    def makefile(self, *args, **kwargs):
        self._ensure_verified()
        return self._socket.makefile(*args, **kwargs)

    def unwrap(self, *args, **kwargs):
        self._ensure_verified()
        return self._socket.unwrap(*args, **kwargs)

    # --- ungated: no application data moves through these ---
    def close(self):
        return self._socket.close()

    def settimeout(self, value):
        return self._socket.settimeout(value)

    def fileno(self):
        return self._socket.fileno()

    def getpeercert(self, *args, **kwargs):
        return self._socket.getpeercert(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._socket, name)


# ---------------------------------------------------------------------------
# Server-side TLS context

def make_server_context(cert_path, key_path):
    """Build a server TLS context from a certificate and key pair.

    Returns an ``ssl.SSLContext`` configured for the gateway's listening
    socket.  The certificate and key are read from disk; the key file
    must have restrictive permissions (0600) because it is a credential.
    """
    ctx = _ssl.create_default_context(_ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    ctx.do_handshake_on_connect = False  # handshake happens explicitly
    return ctx


# ---------------------------------------------------------------------------
# Convenience: print the fingerprint for an operator to pin

def print_fingerprint(pem_path):
    """Print the fingerprint for the operator to pin.

    Prints both the SSH-style and colon-separated hex forms, so the
    operator can use whichever is easier to compare.  Returns the
    SSH-style string so a caller can capture it if needed.
    """
    ssh_fp = compute_fingerprint(pem_path)
    hex_fp = compute_fingerprint_hex(pem_path)
    print("Fingerprint (SSH style):  %s" % ssh_fp)
    print("Fingerprint (hex):        %s" % hex_fp)
    return ssh_fp


if __name__ == "__main__":
    # Standalone CLI helper: `python3 tls_pinning.py --fingerprint <cert.pem>`
    # Prints the colon-hex fingerprint — the exact string that belongs in
    # README / handoffs.  Never hand-transcribe a SHA-256 fingerprint.
    import argparse
    parser = argparse.ArgumentParser(description="Print the SHA-256 fingerprint of a PEM certificate")
    parser.add_argument("cert", help="Path to the certificate .pem file")
    parser.add_argument("--ssh", action="store_true", help="Print SSH-style (SHA256:base64) instead of hex")
    args = parser.parse_args()
    if args.ssh:
        print(compute_fingerprint(args.cert))
    else:
        print(compute_fingerprint_hex(args.cert))
