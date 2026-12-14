"""Tests for Hermes automated provider setup, refresh, doctor, and remove.

Tests run against isolated temporary profiles (HERMES_HOME = tmp_path).
Live user Hermes profiles are never modified.
"""

from __future__ import annotations

import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from uncommon_agency import agent_registry
from uncommon_agency import cli
from uncommon_agency import config_paths
from uncommon_agency import hermes_setup


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def isolated_hermes_home(tmp_path, monkeypatch):
    """An isolated Hermes home directory for test execution.

    When running on a host that already has a Hermes installation, creating
    the temporary home under ``Path.home() / ".hermes" / "cache" / "scratch"``
    (or ``$TMPDIR`` when already under the Hermes data root) avoids triggering
    Hermes's cross-root dependency bootstrap, while keeping live user profiles
    completely untouched.
    """
    import tempfile
    candidate = Path.home() / ".hermes" / "cache" / "scratch"
    created_under_scratch = False
    if candidate.is_dir():
        home_dir = Path(tempfile.mkdtemp(prefix="hermes_test_", dir=str(candidate)))
        created_under_scratch = True
    else:
        home_dir = tmp_path / "hermes_home"
        home_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("HERMES_HOME", str(home_dir))
    # Point agent_registry stores at home_dir
    monkeypatch.setattr(agent_registry, "agent_keys_path", lambda: home_dir / "agent_keys.json")
    monkeypatch.setattr(agent_registry, "agent_audit_path", lambda: home_dir / "agent_audit.jsonl")
    monkeypatch.setattr(hermes_setup, "state_file_path", lambda: home_dir / "hermes_setup.json")
    yield home_dir
    if created_under_scratch:
        shutil.rmtree(home_dir, ignore_errors=True)


class MockGatewayHandler(http.server.BaseHTTPRequestHandler):
    catalogue_models = [
        {
            "mesh_id": "tiiny-1/qwen2.5-coder-7b",
            "target": "tiiny-1",
            "target_kind": "tiiny",
            "status": "running",
            "capabilities": ["chat", "tools"],
            "routable": True,
            "runnable": True,
            "context_window": 32768,
        },
        {
            "mesh_id": "tiiny-2/deepseek-r1-distill-8b",
            "target": "tiiny-2",
            "target_kind": "tiiny",
            "status": "running",
            "capabilities": ["chat"],
            "routable": True,
            "runnable": True,
            "context_window": 16384,
        },
        {
            "mesh_id": "tiiny-1/llama-3.2-3b",
            "target": "tiiny-1",
            "target_kind": "tiiny",
            "status": "downloaded",
            "capabilities": ["chat"],
            "routable": True,
            "runnable": None,
            "context_window": 8192,
        },
        {
            "mesh_id": "tiiny-1/got-ocr2",
            "target": "tiiny-1",
            "target_kind": "tiiny",
            "status": "running",
            "capabilities": ["ocr", "vision"],
            "routable": True,
            "runnable": True,
            "context_window": 4096,
        },
    ]
    secondary_policy = None

    def do_GET(self):
        if self.path == "/mesh/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "ok", "version": "0.10.28"}).encode("utf-8"))
        elif self.path == "/mesh/catalogue":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"models": self.catalogue_models}).encode("utf-8"))
        elif self.path == "/mesh/policy":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"policy": {"chat": {"secondary": self.secondary_policy}}}).encode("utf-8"))
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass


@pytest.fixture()
def mock_gateway():
    """Run an in-process mock gateway server on loopback."""
    server = http.server.HTTPServer(("127.0.0.1", 0), MockGatewayHandler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    base_url = f"http://127.0.0.1:{port}"
    yield base_url
    server.shutdown()


# ---------------------------------------------------------------------------
# Unit tests
# ---------------------------------------------------------------------------

def test_resolve_gateway_url():
    """Verify URL resolution, trailing slash stripping, /v1 handling, and validations."""
    root, base = hermes_setup.resolve_gateway_url("http://127.0.0.1:8767")
    assert root == "http://127.0.0.1:8767"
    assert base == "http://127.0.0.1:8767/v1"

    root, base = hermes_setup.resolve_gateway_url("http://127.0.0.1:8767/v1/")
    assert root == "http://127.0.0.1:8767"
    assert base == "http://127.0.0.1:8767/v1"

    with pytest.raises(ValueError, match="embedded credentials"):
        hermes_setup.resolve_gateway_url("http://user:pass@127.0.0.1:8767")

    with pytest.raises(ValueError, match="query parameters or fragments"):
        hermes_setup.resolve_gateway_url("http://127.0.0.1:8767?foo=bar")


def test_filter_eligible_models():
    """Verify curation rules: chat required, routable, tiiny kind, deduplication."""
    catalogue = {
        "models": [
            # Eligible running chat model
            {
                "mesh_id": "tiiny-1/qwen2.5-coder-7b",
                "target": "tiiny-1",
                "target_kind": "tiiny",
                "status": "running",
                "capabilities": ["chat"],
                "routable": True,
                "runnable": True,
                "context_window": 32768,
            },
            # Ineligible: OCR only (no chat)
            {
                "mesh_id": "tiiny-1/ocr-model",
                "target": "tiiny-1",
                "target_kind": "tiiny",
                "status": "running",
                "capabilities": ["ocr", "vision"],
                "routable": True,
                "runnable": True,
            },
            # Ineligible: runnable is False (refused/broken)
            {
                "mesh_id": "tiiny-1/broken-model",
                "target": "tiiny-1",
                "target_kind": "tiiny",
                "status": "running",
                "capabilities": ["chat"],
                "routable": True,
                "runnable": False,
            },
            # Downloaded model: excluded unless include_downloaded=True
            {
                "mesh_id": "tiiny-1/downloaded-model",
                "target": "tiiny-1",
                "target_kind": "tiiny",
                "status": "downloaded",
                "capabilities": ["chat"],
                "routable": True,
                "runnable": None,
                "context_window": 16384,
            },
            # Cloud target: excluded by default
            {
                "mesh_id": "cloud/gpt-4o",
                "target": "cloud",
                "target_kind": "cloud",
                "status": "running",
                "capabilities": ["chat"],
                "routable": True,
                "runnable": True,
            },
        ]
    }

    # By default, only running tiiny chat models are returned
    models = hermes_setup.filter_eligible_models(catalogue, include_downloaded=False)
    assert len(models) == 1
    assert models[0]["mesh_id"] == "tiiny-1/qwen2.5-coder-7b"
    assert models[0]["context_window"] == 32768

    # With include_downloaded=True, downloaded model is included
    models_dl = hermes_setup.filter_eligible_models(catalogue, include_downloaded=True)
    assert len(models_dl) == 2
    assert any(m["mesh_id"] == "tiiny-1/downloaded-model" for m in models_dl)

    # With explicit target filter
    models_cloud = hermes_setup.filter_eligible_models(catalogue, target_filter=["cloud"])
    assert len(models_cloud) == 1
    assert models_cloud[0]["mesh_id"] == "cloud/gpt-4o"


def test_discover_profiles(tmp_path):
    """Verify profile discovery rules."""
    # default profile at root
    pdir = tmp_path / "profiles"
    pdir.mkdir()
    (pdir / "dev").mkdir()
    (pdir / "stage").mkdir()
    # Deleted profile should be ignored
    deleted = pdir / "old"
    deleted.mkdir()
    (deleted / ".deleted").touch()
    # Invalid characters should be ignored
    (pdir / ".hidden").mkdir()
    (pdir / "INVALID_UPPER").mkdir()

    profiles = hermes_setup.list_profiles(tmp_path)
    assert "default" in profiles
    assert "dev" in profiles
    assert "stage" in profiles
    assert "old" not in profiles
    assert ".hidden" not in profiles
    assert "INVALID_UPPER" not in profiles


def test_env_writer_and_lock(tmp_path):
    """Verify .env reader, writer, advisory lock, and removal."""
    env_file = tmp_path / ".env"

    # Initial write
    hermes_setup.write_env_var(env_file, "TIINY_MESH_KEY", "test-key-12345")
    assert hermes_setup.read_env_var(env_file, "TIINY_MESH_KEY") == "test-key-12345"

    # Preserves other vars
    env_file.write_text("FOO=bar\nTIINY_MESH_KEY=test-key-12345\nBAZ=qux\n", encoding="utf-8")
    hermes_setup.write_env_var(env_file, "TIINY_MESH_KEY", "updated-key-67890")
    assert hermes_setup.read_env_var(env_file, "TIINY_MESH_KEY") == "updated-key-67890"
    content = env_file.read_text(encoding="utf-8")
    assert "FOO=bar" in content
    assert "BAZ=qux" in content

    # Remove key — must delete the ENTIRE value, not just the variable name
    removed = hermes_setup.remove_env_var(env_file, "TIINY_MESH_KEY")
    assert removed is True
    assert hermes_setup.read_env_var(env_file, "TIINY_MESH_KEY") is None
    content_after = env_file.read_text(encoding="utf-8")
    assert "updated-key-67890" not in content_after, f"secret value leaked after remove: {content_after!r}"
    assert "FOO=bar" in content_after
    assert "BAZ=qux" in content_after


def test_default_scopes_never_include_schedule():
    """Ordinary Hermes picker setup must never implicitly grant `schedule`."""
    assert "schedule" not in hermes_setup.DEFAULT_SCOPES
    assert "route" in hermes_setup.DEFAULT_SCOPES
    assert "read" in hermes_setup.DEFAULT_SCOPES


def test_token_issuance_branches(isolated_hermes_home):
    """Verify the 3 idempotent token branches: (b) new, (a) reuse, (c) rotate."""
    env_file = isolated_hermes_home / ".env"

    # Branch (b): no active row -> issues new key with default picker scopes (never `schedule`)
    agent_id, key1, newly_issued = hermes_setup.ensure_profile_token(
        profile="default", env_path=env_file
    )
    assert agent_id == "hermes-default"
    assert newly_issued is True
    assert key1
    assert hermes_setup.read_env_var(env_file, "TIINY_MESH_KEY") == key1
    who = agent_registry.verify(key1)
    assert "schedule" not in (who.get("scopes") or []), (
        f"setup token must not implicitly grant schedule: {who}"
    )
    assert set(who.get("scopes") or []) == {"route", "read"}

    # Branch (a): token already in .env matches fingerprint -> reuse without rewrite
    agent_id2, key2, newly_issued2 = hermes_setup.ensure_profile_token(
        profile="default", env_path=env_file, scopes=("route", "read")
    )
    assert newly_issued2 is False
    assert key2 == key1

    # Branch (c): token mismatch -> refuses without rotate
    env_file.write_text("TIINY_MESH_KEY=corrupted-or-wrong-key\n", encoding="utf-8")
    with pytest.raises(ValueError, match="already has registered agent"):
        hermes_setup.ensure_profile_token(profile="default", env_path=env_file, rotate_token=False)

    # Branch (c) with rotate_token=True -> revokes old, issues new
    agent_id3, key3, newly_issued3 = hermes_setup.ensure_profile_token(
        profile="default", env_path=env_file, rotate_token=True
    )
    assert newly_issued3 is True
    assert key3 != key1
    assert hermes_setup.read_env_var(env_file, "TIINY_MESH_KEY") == key3


# ---------------------------------------------------------------------------
# End-to-end lifecycle test with Hermes CLI
# ---------------------------------------------------------------------------

def test_hermes_lifecycle_setup_doctor_refresh_remove(isolated_hermes_home, mock_gateway):
    """Complete lifecycle test: setup -> doctor -> refresh -> remove."""
    h_bin = hermes_setup.find_hermes_binary()
    if not h_bin:
        pytest.skip("Hermes binary not installed in test environment")

    assert h_bin is not None

    # 1. Setup
    code = hermes_setup.setup_hermes(
        profiles=["default"],
        gateway_url=mock_gateway,
        hermes_bin=h_bin,
        hermes_root=str(isolated_hermes_home),
        yes=True,
    )
    assert code == hermes_setup.EXIT_OK

    # Verify provider entry in Hermes config
    cfg_proc = hermes_setup.run_hermes_config(h_bin, isolated_hermes_home, "default", "get", ["--json", "providers.uncommon-agency"])
    assert cfg_proc.returncode == 0
    prov_data = json.loads(cfg_proc.stdout)
    assert prov_data["name"] == "Uncommon Agency"
    assert prov_data["base_url"] == f"{mock_gateway}/v1"
    assert prov_data["api_mode"] == "chat_completions"
    assert prov_data["key_env"] == "TIINY_MESH_KEY"
    assert prov_data["discover_models"] is False
    assert "tiiny-1/qwen2.5-coder-7b" in prov_data["models"]
    assert prov_data["models"]["tiiny-1/qwen2.5-coder-7b"]["context_length"] == 32768

    # Verify .env key was written
    env_path = isolated_hermes_home / ".env"
    token = hermes_setup.read_env_var(env_path, "TIINY_MESH_KEY")
    assert token is not None

    # Verify token is valid in agent registry and NEVER implicitly holds `schedule`
    who = agent_registry.verify(token)
    assert who["agent"] == "hermes-default"
    assert "route" in who["scopes"]
    assert "read" in who["scopes"]
    assert "schedule" not in who["scopes"], (
        f"hermes setup must not implicitly grant schedule: {who['scopes']}"
    )

    # 2. Doctor
    doc_code = hermes_setup.doctor_hermes(
        profiles=["default"],
        gateway_url=mock_gateway,
        hermes_bin=h_bin,
        hermes_root=str(isolated_hermes_home),
        as_json=True,
    )
    assert doc_code == hermes_setup.EXIT_OK

    # 3. Refresh
    ref_code = hermes_setup.refresh_hermes(
        profiles=["default"],
        gateway_url=mock_gateway,
        hermes_bin=h_bin,
        hermes_root=str(isolated_hermes_home),
        as_json=True,
    )
    assert ref_code == hermes_setup.EXIT_OK

    # 4. Remove
    rm_code = hermes_setup.remove_hermes(
        profiles=["default"],
        hermes_bin=h_bin,
        hermes_root=str(isolated_hermes_home),
        revoke_token=True,
        yes=True,
        as_json=True,
    )
    assert rm_code == hermes_setup.EXIT_OK

    # Verify provider is removed from config
    check_all = hermes_setup.run_hermes_config(h_bin, isolated_hermes_home, "default", "get", ["--json", "providers"])
    assert check_all.returncode == 0
    provs = json.loads(check_all.stdout or "{}")
    assert "uncommon-agency" not in provs

    # Verify token was revoked in registry
    assert not agent_registry.verify(token)["agent"]


def test_cli_subcommands(isolated_hermes_home, mock_gateway):
    """Test CLI subcommand dispatch for hermes and agent models."""
    h_bin = hermes_setup.find_hermes_binary()
    if not h_bin:
        pytest.skip("Hermes binary not installed in test environment")

    # Test dry-run setup via CLI
    res = cli.main([
        "hermes", "setup",
        "--profile", "default",
        "--gateway-url", mock_gateway,
        "--hermes-bin", h_bin,
        "--hermes-root", str(isolated_hermes_home),
        "--dry-run",
        "--json",
    ])
    assert res == hermes_setup.EXIT_OK

    # Test agent models --curated via CLI
    res_models = cli.main([
        "agent", "models",
        "--gateway-url", mock_gateway,
        "--json",
    ])
    assert res_models == hermes_setup.EXIT_OK


def test_edge_cases_and_refusals(isolated_hermes_home, monkeypatch):
    """Test safety refusals and error exits."""
    h_bin = hermes_setup.find_hermes_binary()
    if not h_bin:
        pytest.skip("Hermes binary not installed in test environment")

    # 1. Gateway unavailable -> EXIT_ENV_UNAVAILABLE (3)
    res_down = hermes_setup.setup_hermes(
        profiles=["default"],
        gateway_url="http://127.0.0.1:59999",  # not listening
        hermes_bin=h_bin,
        hermes_root=str(isolated_hermes_home),
        as_json=True,
    )
    assert res_down == hermes_setup.EXIT_ENV_UNAVAILABLE

    # 2. Untested Hermes version without override -> EXIT_ENV_UNAVAILABLE (3)
    monkeypatch.setattr(hermes_setup, "get_hermes_version", lambda bin_path: "2.0.0")
    res_ver = hermes_setup.setup_hermes(
        profiles=["default"],
        gateway_url="http://127.0.0.1:8767",
        hermes_bin=h_bin,
        hermes_root=str(isolated_hermes_home),
        allow_untested_hermes=False,
        as_json=True,
    )
    assert res_ver == hermes_setup.EXIT_ENV_UNAVAILABLE
