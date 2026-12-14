"""The Docker packaging must ship, and must be the only thing shipping.

**Why this is a test and not a convention.** The skill's integration
proved the general shape of the trap: a file dropped into the tree
travels nowhere, silently, because nothing imports a document and no
build step mentions it. A Dockerfile has exactly that property — nothing
imports it, and if it is not in a publish list it reaches no reader.

So this test asserts three things:

1. The packaging is PRESENT in the published source tree, with the
   files a reader needs to build the image and to check feasibility
   first.
2. The image's contract holds: the gateway is standard-library only, so
   the Dockerfile's install step needs no network beyond the package
   itself, and the health check uses the product's own endpoint.
3. The package contains nothing estate-shaped: no credential, no real
   address, no host path, no serial. The pilot runs on a stranger's
   appliance, so what it carries has to be generic.

**What this test does NOT do.** It does not build the image and it does
not run a container. Those are the pilot's steps on the appliance, and
they are in the pilot's own proof plan. A test that started Docker
would be a test that needed Docker, and the suite's whole point is that
it passes in a clean environment.
"""
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent

#: The flat tree is the source of truth; the published tree is built
#: from it. Try the flat location first (a clone), then the package
#: location (an installed wheel).
_CANDIDATES = (
    HERE.parent,
    HERE,
    HERE / "src",
)

#: Every file the pilot needs. Named, not globbed: a packaging file
#: that nobody can find is a packaging file that shipped nowhere.
REQUIRED = (
    "docker/Dockerfile",
    "docker/docker-compose.yml",
    "docker/checkpoint0.py",
    "docker/README.md",
)


def _root():
    for candidate in _CANDIDATES:
        if (candidate / "docker" / "Dockerfile").is_file():
            return candidate
    return None


def _read(rel):
    root = _root()
    assert root is not None, (
        "the Docker packaging is not in this tree: no docker/Dockerfile "
        "found beside %s" % HERE)
    path = root / rel
    assert path.is_file(), "the Docker packaging file is missing: %s" % rel
    return path.read_text(encoding="utf-8")


def test_the_docker_packaging_ships_in_full():
    """Every file the pilot needs is present."""
    for rel in REQUIRED:
        text = _read(rel)
        assert text.strip(), "the shipped file is empty: %s" % rel


def test_the_image_installs_the_package_without_a_dependency_wheel():
    """The gateway is standard-library only, so the image needs no wheels.

    If the gateway ever grows a dependency, this test fails - and that
    is the point. A dependency on an appliance means a resolver, a
    wheel index, and a chance the build fails on the device instead of
    on the operator's machine. The test says: if that changes, change
    this deliberately.
    """
    dockerfile = _read("docker/Dockerfile")
    assert "pip install" in dockerfile, "the Dockerfile does not install the package"
    # A requirements.txt or a -r flag would mean a dependency set.
    assert "-r " not in dockerfile, (
        "the Dockerfile installs from a requirements file: the gateway is "
        "standard-library only by design")
    assert "requirements" not in dockerfile.lower(), (
        "the Dockerfile mentions requirements: the gateway is "
        "standard-library only by design")


def test_the_health_check_uses_the_products_own_endpoint():
    """A health check that proves the product serves, not that a process exists."""
    dockerfile = _read("docker/Dockerfile")
    assert "HEALTHCHECK" in dockerfile, "the Dockerfile has no health check"
    assert "/mesh/health" in dockerfile, (
        "the health check does not use the product's own health endpoint")
    # It must not shell out to a tool the base image may not have. The
    # check is on the COMMAND, not on the prose: a comment that says
    # "no curl" is not a curl, and flagging it would be a test that
    # forbids explaining yourself.
    check = ""
    for line in dockerfile.splitlines():
        if line.startswith("HEALTHCHECK"):
            check = line
            break
    assert check, "the health check has no command"
    body = dockerfile.split(check, 1)[1].splitlines()
    command = ""
    for line in body:
        stripped = line.strip()
        if stripped.startswith("CMD "):
            command = stripped
            break
        if stripped and not stripped.startswith("#"):
            command = stripped
            break
    assert command, "the health check has no command"
    assert "curl" not in command, (
        "the health check uses curl: the alpine base has busybox wget")
    assert "wget" in command, (
        "the health check does not use wget: the alpine base has busybox")


def test_the_compose_file_bounds_the_container():
    """A pilot must not be able to starve the appliance it lives on."""
    compose = _read("docker/docker-compose.yml")
    assert "cpus:" in compose, "the compose file sets no CPU limit"
    assert "memory:" in compose, "the compose file sets no memory limit"
    assert "no-new-privileges" in compose, (
        "the container is not told not to gain privileges")
    # The pilot's port must not be the product default: on the appliance
    # the gateway's own default could already be in use.
    assert "8770" in compose, (
        "the pilot port is not 8770: it must collide with neither the "
        "product default nor the Mac's LAN gateway")


def test_the_pilot_ships_nothing_estate_shaped():
    """What the pilot carries has to be generic.

    The pilot runs on an appliance, and the appliance is not the
    operator's laptop. A credential, a real address, a host path or a
    serial in a shipped file is a leak that the install guide cannot
    undo.
    """
    for rel in REQUIRED:
        text = _read(rel)
        # Credentials and keys.
        for pattern in (r"sk-[A-Za-z0-9]{20,}", r"pypi-AgEIcHlwaS5vcmc",
                        r"AKIA[0-9A-Z]{16}",
                        r"(?i)\b(api[_-]?key|password|secret|token)\s*[:=]\s*"
                        r"['\"][^'\"]{8,}['\"]"):
            match = re.search(pattern, text)
            assert not match, (
                "%s ships a credential-shaped value: %s"
                % (rel, match.group(0)[:40] if match else ""))
        # Real addresses. 192.0.2.0/24 is the documentation range; so is
        # 127.0.0.1 for loopback.
        for match in re.finditer(r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b", text):
            addr = match.group(0)
            assert addr.startswith("192.0.2.") or addr.startswith("127.") \
                or addr.startswith("0.0.0.0"), (
                "%s ships a non-placeholder address: %s" % (rel, addr))
        # Host paths and tilde paths.
        for pattern in (r"(?:/Users/|/home/)[^\s/`'\"]+", r"~/(?:\.|\w+/)"):
            match = re.search(pattern, text)
            assert not match, (
                "%s ships a host path: %s"
                % (rel, match.group(0) if match else ""))
        # Device serial shapes.
        match = re.search(r"\b[A-Z]{2,}\d{8,}[A-Z0-9]*\b", text)
        assert not match, "%s ships a serial-shaped value" % rel


def test_the_pilot_does_not_claim_a_cloud_fallback():
    """The pilot governs ONE local appliance.

    With a policy.chat.secondary configured, an upstream 429 sends the
    prompt to that provider. In a pilot whose point is governing one
    local box, that is a prompt leaving the building. The compose file
    and the pilot's guide must not set one up.
    """
    compose = _read("docker/docker-compose.yml")
    assert "secondary" not in compose.lower(), (
        "the pilot configures a secondary: an upstream 429 would send the "
        "prompt off the appliance")
    guide = _read("docker/README.md")
    # The guide MAY mention the word, to warn against it. What it must
    # not do is set one up in the example config.
    example = re.search(r"```json\n(.*?)```", guide, re.S)
    if example:
        assert "secondary" not in example.group(1), (
            "the pilot's example config sets a secondary: an upstream 429 "
            "would send the prompt off the appliance")


def test_the_checkpoint_script_is_read_only():
    """The feasibility check must not change the appliance.

    It runs on someone else's device before anyone has decided anything.
    A checkpoint that starts a container or binds a port has already
    made the decision it was supposed to inform.
    """
    text = _read("docker/checkpoint0.py")
    # No mutating docker verbs, no systemctl, no writes outside /tmp.
    for pattern in (r"docker\s+(?:run|rm|rmi|pull|build|stop|kill|create|"
                    r"start|restart|compose)\b",
                    r"\bsystemctl\b",
                    r"\bshutil\.rmtree\b",
                    r"\bos\.remove\b",
                    r"\bopen\([^)]*['\"]w['\"]"):
        match = re.search(pattern, text)
        assert not match, (
            "the checkpoint script performs a mutating action: %s"
            % (match.group(0) if match else ""))
    assert "read_only" in text, (
        "the checkpoint script does not declare itself read-only")
