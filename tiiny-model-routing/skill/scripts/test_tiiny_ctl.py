"""Tests for the model-router controller.

There was no test suite here before. `tiiny_ctl.py` had three separate
instances of the same class of bug - a credential or a state file read
from the PROFILE's directory when it should have been read from the
BASE home - and each one failed silently, in a way that looked like
the device was down.

THE BUG THIS FILE EXISTS FOR
----------------------------
`device_key()` read `HERMES_HOME / ".env"`. When a profile runs,
`HERMES_HOME` points at `~/.hermes/profiles/<name>/`, and that
directory has its OWN `.env` - a stale one, written on a different
day, holding a key for a DIFFERENT device.

So a profile-driven controller asked Ant for its model store with
Octo's key, and got:

    HTTP 401 from http://198.51.100.198/api/v1/models/online_models:
    {"error":"auth_failed"}

which reads exactly like an unreachable appliance.

A 401 is a wrong bearer. An unreachable device is a different failure.
They must never be confused.
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
CTL = HERE / "tiiny_ctl.py"


def load_devices():
    """Load devices.py by path and register it under its own name.

    The controller imports it as `import devices`, which is a bare name, so
    without this it can pick up any same-named module earlier on the path -
    and the published tree has one: the mesh ships its own devices.py.
    """
    sys.modules.pop("devices", None)
    spec = importlib.util.spec_from_file_location("devices", HERE / "devices.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["devices"] = module
    spec.loader.exec_module(module)
    return module


def load_ctl(monkeypatch, home: Path):
    """Load tiiny_ctl with HERMES_HOME pointed at `home`."""
    monkeypatch.setenv("HERMES_HOME", str(home))
    # The registry directory has to point into the estate too. Left alone it
    # resolves from Path.home(), so the suite reads the OPERATOR's real
    # device registry - which on the operator's machine holds the real LAN
    # addresses, and on anyone else's holds nothing. The same test then
    # passes in one place and fails in the other, and the published copy
    # fails twice over because its expectations are redacted.
    monkeypatch.setenv(
        "TIINY_DEVICES_DIR",
        os.environ.get("TIINY_DEVICES_DIR", str(home / "tiiny-devices")),
    )
    monkeypatch.setenv(
        "TIINY_MESH_ENV",
        os.environ.get("TIINY_MESH_ENV", str(home / ".env")),
    )
    sys.modules.pop("tiiny_ctl", None)
    # devices.py reads the registry directory into a module-level constant
    # when it is imported. Left cached, whichever test imports it first
    # fixes that path for the whole session - so the estate's registry is
    # ignored and the operator's own one is read instead. Loading it by
    # path also settles WHICH devices.py is used.
    load_devices()
    spec = importlib.util.spec_from_file_location("tiiny_ctl", CTL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["tiiny_ctl"] = module
    spec.loader.exec_module(module)
    return module


def write_env(path: Path, name: str, value: str) -> None:
    path.write_text(f"{name}={value}\n", encoding="utf-8")


BASE_KEY = "test-base-key-0001"
PROFILE_KEY = "test-profile-key-0002"


@pytest.fixture
def ambient_credentials(monkeypatch):
    """Credentials exported in the operator's shell.

    The estate takes these names away again, so the suite always runs
    under the hostile condition: an environment that already holds
    somebody's keys. A suite that only passes on a machine with a clean
    environment is a suite that will fail on somebody else's - and the
    mesh library puts one there by itself, because reading a mesh config
    loads the operator's whole .env into the environment.
    """
    monkeypatch.setenv("TIINY_API_KEY", "key-exported-in-the-operator-shell")
    monkeypatch.setenv("TIINY_API_KEY_2", "other-key-exported-in-the-shell")
    monkeypatch.setenv("TIINY_VAULT", "/somewhere/the-operator/keeps/a/vault")


@pytest.fixture
def estate(tmp_path, monkeypatch, ambient_credentials):
    """A base home with a .env, and a profile directory with its own.

    base/.env          -> TIINY_API_KEY = BASE_KEY     (the shared one)
    base/profiles/x/.env -> TIINY_API_KEY = PROFILE_KEY (the stale one)
    """
    base = tmp_path / "hermes"
    profile = base / "profiles" / "testprofile"
    profile.mkdir(parents=True)
    # The registry the controller reads. Two descriptors, so the suite
    # exercises the real registry path rather than the built-in inventory,
    # and so it cannot be swayed by whatever the operator has on their own
    # machine.
    registry = base / "tiiny-devices"
    registry.mkdir(parents=True, exist_ok=True)
    # Point the registry and the credential file at the estate. Left alone
    # they resolve from Path.home(), so the suite reads the OPERATOR's real
    # device registry and the operator's real .env - on the operator's machine
    # that holds the real LAN addresses, and on anyone else's it holds
    # nothing. The same test then passes in one place and fails in the
    # other.
    monkeypatch.setenv("TIINY_DEVICES_DIR", str(registry))
    monkeypatch.setenv("TIINY_MESH_ENV", str(base / ".env"))
    # The machine's own credentials must not answer for the estate. The
    # controller reads the ENVIRONMENT before the env file, so an exported
    # TIINY_API_KEY silently replaces the key this suite is about - and on
    # a Tiiny owner's machine that export is the normal case. Two other
    # files leak the same way: the vault override points the controller at
    # the operator's real vault, and the mesh library loads the whole
    # ~/.hermes/.env into os.environ when it reads a config.
    for name in (
        "TIINY_API_KEY", "TIINY_API_KEY_2", "TIINY_API_KEY_3",
        "TIINY_DEVICE_ADDRESS", "TIINY_DEVICE_NAME", "TIINY_HOST",
        "TIINY_MESH_URL", "TIINY_MESH_BASE_URL",
        "TIINY_LOCK_FILE", "TIINY_HOLD_FILE", "TIINY_PLAN_FILE",
        "OPENROUTER_API_KEY", "OPENROUTER_MANAGEMENT_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TIINY_VAULT", str(base))
    # The control CLI's own config is the last fallback for the device
    # address, and it is read from HOME. The estate gets its own HOME and
    # its own config, so the fallback is a known value instead of whatever
    # the operator's machine happens to hold.
    monkeypatch.setenv("HOME", str(base))
    cli_dir = base / ".local" / "tiiny"
    cli_dir.mkdir(parents=True, exist_ok=True)
    (cli_dir / "config.json").write_text(
        json.dumps({"deviceAddress": "198.51.100.198"}), encoding="utf-8"
    )
    for name, address, key_env, cli in (
        ("tiiny-ant", "198.51.100.198", "TIINY_API_KEY", "cli-ant.json"),
        ("tiiny-octo", "198.51.100.192", "TIINY_API_KEY_2", "cli-octo.json"),
    ):
        (registry / f"{name}.json").write_text(
            json.dumps({
                "name": name,
                "address": address,
                "key_env": key_env,
                "cli_config": cli,
                "device_id": f"TEST-{name.upper()}-001",
            }),
            encoding="utf-8",
        )
    (base / ".env").write_text(
        f"TIINY_API_KEY={BASE_KEY}\n"
        f"TIINY_API_KEY_2=test-alt-key-0003\n"
        f"TIINY_VAULT={base}\n",
        encoding="utf-8",
    )
    profile.joinpath(".env").write_text(
        f"TIINY_API_KEY={PROFILE_KEY}\n", encoding="utf-8"
    )
    # The per-device CLI configs are generated by the registry itself, so
    # the suite proves the real code path instead of finding a config left
    # behind on the operator's machine. cli_config_path() only answers when
    # the file is there, which is why this has to happen here.
    load_devices().ensure_registry(registry_dir=registry, env_file=base / ".env")
    return base, profile


def test_an_ambient_credential_does_not_answer_for_the_estate(estate, monkeypatch):
    """An exported key must not become the device key.

    device_key() reads the environment before it reads the env file, so
    an ambient TIINY_API_KEY wins - and the mesh library, which loads the
    operator's whole .env when it reads a config, puts one there without
    anybody exporting anything. The estate deletes the names the
    controller reads, so the file wins.

    This is the test that keeps the order of a suite run from deciding
    whether it passes.
    """
    base, _profile = estate
    module = load_ctl(monkeypatch, base)

    assert module.device_key() == BASE_KEY, (
        "device_key() answered with a credential from the environment. "
        "The estate has to take the name away before the controller "
        "looks, or whatever happened to export it decides what the "
        "suite uses - and the suite then passes on one machine and "
        "fails on another."
    )


def test_device_key_reads_the_BASE_home_not_the_profile(estate, monkeypatch):
    """The regression this file exists for.

    A profile's own .env holds a stale key for another device. The
    controller must read the base home's .env, where every profile
    agrees.
    """
    base, profile = estate
    monkeypatch.delenv("TIINY_API_KEY", raising=False)
    module = load_ctl(monkeypatch, profile)

    assert module.device_key() == BASE_KEY, (
        "device_key() read a profile-local .env. In a profile run that "
        "returns a stale key for a different device, and the controller "
        "then reports a 401 as though the appliance were unreachable."
    )


def test_shared_home_is_the_base_even_when_a_profile_is_active(estate, monkeypatch):
    """_shared_home() must resolve up out of the profile directory."""
    base, profile = estate
    module = load_ctl(monkeypatch, profile)
    assert module._shared_home() == base


def test_an_explicit_environment_variable_still_wins(estate, monkeypatch):
    """An explicit export is the caller saying which device it means."""
    base, profile = estate
    monkeypatch.setenv("TIINY_API_KEY", "explicit-key")
    module = load_ctl(monkeypatch, profile)
    assert module.device_key() == "explicit-key"


def test_dotenv_value_also_reads_the_base_home(estate, monkeypatch):
    """The sibling helper was already correct. It must stay correct."""
    base, profile = estate
    module = load_ctl(monkeypatch, profile)
    assert module._dotenv_value("TIINY_API_KEY_2") == (
        "test-alt-key-0003"
    )


def test_a_missing_key_is_an_empty_string_not_an_exception(estate, monkeypatch):
    """No key is a fact the caller has to handle, not a crash."""
    base, profile = estate
    (base / ".env").unlink()
    profile.joinpath(".env").unlink()
    monkeypatch.delenv("TIINY_API_KEY", raising=False)
    monkeypatch.setenv("TIINY_VAULT", str(base))
    module = load_ctl(monkeypatch, profile)
    monkeypatch.setattr(module, "VAULT", None)
    assert module.device_key() == ""


def test_device_resolution_defaults_to_ant(estate, monkeypatch):
    """When no device is specified, active_device() defaults to tiiny-ant."""
    base, profile = estate
    module = load_ctl(monkeypatch, profile)
    assert module.active_device() is not None
    assert module.active_device().name == "tiiny-ant"
    assert module.device_address() == "198.51.100.198"


def test_device_resolution_respects_explicit_target(estate, monkeypatch):
    """When tiiny-octo is targeted, address and key switch to Octo."""
    base, profile = estate
    module = load_ctl(monkeypatch, profile)
    dev = module.set_active_device("tiiny-octo")
    assert dev is not None
    assert dev.name == "tiiny-octo"
    assert module.device_address() == "198.51.100.192"
    assert module.device_key() == "test-alt-key-0003"


def test_per_device_lock_and_hold_files_are_isolated(estate, monkeypatch):
    """Holds and locks on Ant must not share files with Octo."""
    base, profile = estate
    module = load_ctl(monkeypatch, profile)
    module.set_active_device("tiiny-ant")
    ant_lock = module.lock_file()
    ant_hold = module.hold_file()

    module.set_active_device("tiiny-octo")
    octo_lock = module.lock_file()
    octo_hold = module.hold_file()

    assert ant_lock != octo_lock
    assert ant_hold != octo_hold
    assert "tiiny-ant" in ant_lock.name
    assert "tiiny-octo" in octo_lock.name


def test_cli_config_path_resolves_to_per_device_config(estate, monkeypatch):
    """cli_config_path() points to that device's dedicated CLI config."""
    base, profile = estate
    module = load_ctl(monkeypatch, profile)
    module.set_active_device("tiiny-octo")
    cfg = module.cli_config_path()
    assert cfg is not None
    assert "cli-octo.json" in str(cfg)


def test_fallback_when_registry_absent_warns_and_continues(estate, monkeypatch, capsys):
    """When D is None (registry absent), it falls back safely to legacy config."""
    base, profile = estate
    module = load_ctl(monkeypatch, profile)
    monkeypatch.setattr(module, "D", None)
    monkeypatch.setattr(module, "_ACTIVE_DEVICE", None)
    monkeypatch.delenv("TIINY_DEVICE_ADDRESS", raising=False)
    monkeypatch.delenv("TIINY_DEVICE_NAME", raising=False)
    monkeypatch.setenv("TIINY_HOST", "http://tiinyhost.local")

    addr = module.device_address()
    assert addr == "198.51.100.198"
    assert module.active_device() is None
    captured = capsys.readouterr()
    assert "warning: per-device registry not available" in captured.err


# ── mesh-integration tests ───────────────────────────────────────────────────

def _load_ctl_with_mesh(monkeypatch, home, mesh_url="http://127.0.0.1:19999"):
    """Load tiiny_ctl with a dead mesh URL so _mesh_request never
    actually speaks to a network.  Returns (module, tmp_dir)."""
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("TIINY_MESH_URL", mesh_url)
    sys.modules.pop("tiiny_ctl", None)
    # devices.py reads the registry directory into a module-level constant
    # when it is imported. Left cached, whichever test imports it first
    # fixes that path for the whole session - so the estate's registry is
    # ignored and the operator's own one is read instead. Loading it by
    # path also settles WHICH devices.py is used.
    load_devices()
    sys.modules.pop("tiiny_router_tiers", None)
    spec = importlib.util.spec_from_file_location("tiiny_ctl", CTL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["tiiny_ctl"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def _mesh_tmp(monkeypatch, tmp_path):
    """A tmpdir for lock files that is NOT the real ~/.hermes."""
    base = tmp_path / "hermes"
    profile = base / "profiles" / "testprofile"
    profile.mkdir(parents=True)
    base.joinpath(".env").write_text(
        f"TIINY_API_KEY={BASE_KEY}\n"
        f"TIINY_API_KEY_2=test-alt-key-0003\n"
        f"TIINY_VAULT={base}\n",
        encoding="utf-8",
    )
    return base


def test_lock_acquire_succeeds_when_mesh_unreachable(_mesh_tmp, monkeypatch):
    """When the mesh is unreachable, lock_acquire still succeeds and
    the lock file is written with state 'held'."""
    module = _load_ctl_with_mesh(monkeypatch, _mesh_tmp)
    payload, error = module.lock_acquire("test-agent", "test task", 600)
    assert payload is not None
    assert error == ""
    assert payload["state"] == "held"
    assert "mesh_reservation_id" not in payload


def test_lock_acquire_carries_mesh_reservation_id_on_200(_mesh_tmp, monkeypatch):
    """When the mesh returns 200, the lock payload carries
    mesh_reservation_id."""
    module = _load_ctl_with_mesh(monkeypatch, _mesh_tmp)
    mock_resp = {"reservation": {"id": "abc123def456"}, "message": "ok"}
    def _fake_req(*args, **kwargs):
        return (201, mock_resp)
    module._mesh_request = _fake_req
    payload, error = module.lock_acquire("test-agent", "test task", 600)
    assert payload is not None
    assert error == ""
    assert "mesh_reservation_id" in payload
    assert payload["mesh_reservation_id"] == "abc123def456"


def test_lock_acquire_fails_on_mesh_409_and_does_not_leave_held(
    _mesh_tmp, monkeypatch
):
    """When the mesh returns 409, lock_acquire FAILS and the lock is NOT
    left held (the file must not say state 'held')."""
    module = _load_ctl_with_mesh(monkeypatch, _mesh_tmp)
    mesh_msg = "already reserved: tiiny-ant by rival-agent"
    def _fake_req(*args, **kwargs):
        return (409, {"error": "conflict", "message": mesh_msg})
    module._mesh_request = _fake_req
    payload, error = module.lock_acquire("test-agent", "test task", 600)
    assert payload is None
    assert "mesh refused" in error
    # The lock file must not say "held". In fact it is never written at
    # all: the mesh is asked BEFORE the local lock is taken, so there is
    # no window where the file claims a hold the mesh has refused.
    lf = module.lock_file()
    if lf.exists():
        lock_data = json.loads(lf.read_text() or "{}")
        assert lock_data.get("state") != "held", (
            "the lock file must not remain held after a 409 from the mesh"
        )


def test_lock_acquire_succeeds_on_mesh_400(_mesh_tmp, monkeypatch):
    """When the mesh returns 400 (device not a reservable Tiiny),
    lock_acquire still succeeds with a local-only hold."""
    module = _load_ctl_with_mesh(monkeypatch, _mesh_tmp)
    def _fake_req(*args, **kwargs):
        return (400, {"error": "not a reservable Tiiny box"})
    module._mesh_request = _fake_req
    payload, error = module.lock_acquire("test-agent", "test task", 600)
    assert payload is not None
    assert error == ""
    assert payload["state"] == "held"


def test_lock_release_issues_a_delete_for_recorded_id(_mesh_tmp, monkeypatch):
    """lock_release issues a DELETE for the recorded reservation id."""
    module = _load_ctl_with_mesh(monkeypatch, _mesh_tmp)
    deleted_id = [None]
    def _fake_req(method, path, *a, **kw):
        if method == "DELETE" and "abc123" in path:
            deleted_id[0] = path.split("/")[-1]
        return (200, {"ok": True})
    module._mesh_request = _fake_req

    # First acquire a lock with a mesh_reservation_id
    def _fake_acquire(*a, **kw):
        return (201, {"reservation": {"id": "abc123"}})
    module._mesh_request = _fake_acquire
    payload, err = module.lock_acquire("test-agent", "test task", 600)
    assert payload is not None

    # Now release — the DELETE should have been issued
    deleted_id[:] = [None]
    module._mesh_request = _fake_req
    ok, err = module.lock_release("test-agent")
    assert ok is True
    assert deleted_id[0] == "abc123"


def test_mesh_request_never_raises_on_garbage_url():
    """_mesh_request must never raise, no matter how broken the URL is."""
    import importlib
    import tiiny_ctl
    ctl = importlib.reload(tiiny_ctl)
    for bad in ("http://", "http://", "http://nonexistent.invalid:65535/v1"):
        status, data = ctl._mesh_request.__globals__["_mesh_request"](
            "GET", bad, timeout=0.1,
        )
        assert status is None
        assert data is None


def test_mesh_request_sends_the_owner_as_the_agent_header(_mesh_tmp, monkeypatch):
    """The mesh only lets the holder release its own reservation, so the
    identity header has to be the agent's own name — never the OS user."""
    module = _load_ctl_with_mesh(monkeypatch, _mesh_tmp)
    seen = {}

    class _Resp:
        status = 200

        def read(self):
            return b'{"ok": true}'

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def _fake_urlopen(req, timeout=None):
        seen["headers"] = {k.lower(): v for k, v in req.headers.items()}
        return _Resp()

    monkeypatch.setattr(module.urllib.request, "urlopen", _fake_urlopen)
    status, data = module._mesh_request(
        "DELETE", "/mesh/reservations/rid-1", agent="agent-seven",
    )
    assert status == 200
    assert seen["headers"].get("x-tiiny-agent") == "agent-seven"


def test_the_reservation_post_carries_the_lock_owner_in_body_and_header(
    _mesh_tmp, monkeypatch,
):
    """The body records who holds the box and the header says the same
    thing. If the two disagree, the mesh refuses the release later."""
    module = _load_ctl_with_mesh(monkeypatch, _mesh_tmp)
    captured = {}

    def _fake_req(method, path, payload=None, timeout=5.0, agent=""):
        captured["method"] = method
        captured["path"] = path
        captured["payload"] = payload
        captured["agent"] = agent
        return (201, {"reservation": {"id": "rid-9"}})

    module._mesh_request = _fake_req
    payload, error = module.lock_acquire("agent-seven", "a task", 600)
    assert payload is not None
    assert error == ""
    assert captured["method"] == "POST"
    assert captured["path"] == "/mesh/reservations"
    assert captured["payload"]["agent"] == "agent-seven"
    assert captured["agent"] == "agent-seven"


def test_the_release_delete_carries_the_reservation_owner(_mesh_tmp, monkeypatch):
    """The DELETE has to name the reservation's own owner, or the mesh
    refuses the release and the box stays held until the TTL runs out."""
    module = _load_ctl_with_mesh(monkeypatch, _mesh_tmp)
    captured = {}

    def _fake_req(method, path, payload=None, timeout=5.0, agent=""):
        captured["method"] = method
        captured["path"] = path
        captured["agent"] = agent
        if method == "POST":
            return (201, {"reservation": {"id": "rid-9"}})
        return (200, {"ok": True})

    module._mesh_request = _fake_req
    module.lock_acquire("agent-seven", "a task", 600)
    captured.clear()
    ok, error = module.lock_release("agent-seven")
    assert ok is True
    assert captured["method"] == "DELETE"
    assert captured["agent"] == "agent-seven"


def test_mesh_base_url_normalises_the_openai_style_base(_mesh_tmp, monkeypatch):
    """TIINY_MESH_URL points at /v1 because that is where a chat client
    posts. The mesh's own routes hang off the root, so the suffix has to
    come off before any request is made."""
    module = _load_ctl_with_mesh(monkeypatch, _mesh_tmp)
    for raw, want in [
        ("http://127.0.0.1:8767/v1", "http://127.0.0.1:8767"),
        ("http://127.0.0.1:8767/v1/", "http://127.0.0.1:8767"),
        ("http://127.0.0.1:8767", "http://127.0.0.1:8767"),
        ("http://127.0.0.1:8767/v1/chat/completions", "http://127.0.0.1:8767"),
    ]:
        monkeypatch.setenv("TIINY_MESH_URL", raw)
        assert module._mesh_base_url() == want, raw


def test_the_mesh_is_asked_before_the_local_lock_is_written(_mesh_tmp, monkeypatch):
    """The mesh is the shared book. It is asked first, so a refusal never
    leaves a local file claiming a hold the mesh has already refused."""
    module = _load_ctl_with_mesh(monkeypatch, _mesh_tmp)
    seen = []

    def _fake_req(method, path, payload=None, timeout=5.0, agent=""):
        lf = module.lock_file()
        raw = lf.read_text() if lf.exists() else ""
        seen.append(("mesh", raw))
        return (409, {"error": "conflict", "message": "held by a rival"})

    module._mesh_request = _fake_req
    payload, error = module.lock_acquire("agent-seven", "a task", 600)
    assert payload is None
    assert len(seen) == 1
    assert seen[0][0] == "mesh"
    assert "held" not in seen[0][1], (
        "the local lock must not claim a hold while the mesh is being asked"
    )



def test_a_201_from_the_mesh_is_a_success(_mesh_tmp, monkeypatch):
    """The gateway answers a successful reserve with 201, not 200.

    This is here because a mock that said 200 once hid the real answer:
    the reservation was created, but its id was never recorded, so the
    release had nothing to delete and the box stayed held until the TTL
    ran out. The mock has to say what the gateway says.
    """
    module = _load_ctl_with_mesh(monkeypatch, _mesh_tmp)

    def _fake_req(method, path, payload=None, timeout=5.0, agent=""):
        return (201, {"reservation": {"id": "rid-201"}})

    module._mesh_request = _fake_req
    payload, error = module.lock_acquire("agent-seven", "a task", 600)
    assert payload is not None
    assert error == ""
    assert payload.get("mesh_reservation_id") == "rid-201", (
        "a 201 from the mesh is a success — the reservation id must be kept"
    )


def test_a_409_body_carries_the_message_under_error(_mesh_tmp, monkeypatch):
    """The gateway answers a conflict with {"error": ...}. The reason has
    to reach the caller, because it is the only thing that tells them
    WHICH agent holds the box."""
    module = _load_ctl_with_mesh(monkeypatch, _mesh_tmp)

    def _fake_req(method, path, payload=None, timeout=5.0, agent=""):
        return (409, {"error": "tiiny-ant is held by rival-agent until 12:30"})

    module._mesh_request = _fake_req
    payload, error = module.lock_acquire("agent-seven", "a task", 600)
    assert payload is None
    assert "rival-agent" in error, (
        "the mesh's reason for refusing must reach the caller"
    )
