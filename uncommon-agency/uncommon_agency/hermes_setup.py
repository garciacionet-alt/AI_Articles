"""Automated Hermes provider setup, refresh, doctor, and remove for Uncommon Agency.

Configures Uncommon Agency as a curated model provider in selected Hermes Agent profiles.
Hermes owns config.yaml through its own CLI (`hermes -p <profile> config set|get|unset`).
Uncommon Agency owns the scoped token written to profile .env under advisory lock.
The gateway catalogue (/mesh/catalogue) owns the curated model list.

This module is standard library only.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any

try:
    from . import agent_registry
    from . import config_paths
except ImportError:
    from . import agent_registry  # type: ignore
    from . import config_paths  # type: ignore

#: Tested Hermes versions supported for automated configuration.
TESTED_HERMES_VERSIONS = {"1.0.3"}

#: Default scopes granted to ordinary Hermes picker profile keys.
#: `schedule` (intent-based routing) is delegation-only and NEVER granted
#: by default — explicit issuance is a separate operator decision.
DEFAULT_SCOPES = ("route", "read")

#: Canonical provider name and default slug.
DEFAULT_PROVIDER_NAME = "Uncommon Agency"
DEFAULT_SLUG = "uncommon-agency"
LEGACY_SLUG = "tiinymesh"

#: Exit codes per plan specification.
EXIT_OK = 0
EXIT_USAGE_OR_REFUSAL = 2
EXIT_ENV_UNAVAILABLE = 3
EXIT_PARTIAL_FAILURE = 4


# ---------------------------------------------------------------------------
# Gateway URL resolution and HTTP requests
# ---------------------------------------------------------------------------

def resolve_gateway_url(explicit_url: str | None = None) -> tuple[str, str]:
    """Resolve the Uncommon Agency gateway root and /v1 base URL.

    Returns ``(gateway_root, base_url)``, e.g.
    ``("http://127.0.0.1:8767", "http://127.0.0.1:8767/v1")``.
    Rejects credentials, query strings, and fragments.
    """
    url = (explicit_url or
           config_paths.env("TIINY_MESH_URL") or
           config_paths.env("AGENT_COMMONS_URL") or
           "http://127.0.0.1:8767").strip()

    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Gateway URL must use http or https scheme: {url!r}")
    if not parsed.netloc:
        raise ValueError(f"Gateway URL has invalid host: {url!r}")
    if parsed.username or parsed.password:
        raise ValueError("Gateway URL must not contain embedded credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("Gateway URL must not contain query parameters or fragments")

    path = parsed.path.rstrip("/")
    if path.endswith("/v1"):
        path = path[:-3].rstrip("/")

    root = f"{parsed.scheme}://{parsed.netloc}{path}"
    base_url = f"{root}/v1"
    return root, base_url


def _http_get_json(url: str, timeout: float = 10.0, headers: dict[str, str] | None = None) -> dict[str, Any]:
    """Make an HTTP GET request expecting JSON."""
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read().decode("utf-8")
            return json.loads(data)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Gateway request to {url} failed with HTTP {exc.code}: {exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Cannot reach gateway at {url}: {exc.reason}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Gateway response from {url} was not valid JSON: {exc}") from exc


def fetch_health(gateway_root: str, timeout: float = 5.0) -> dict[str, Any]:
    """Check gateway /mesh/health."""
    return _http_get_json(f"{gateway_root}/mesh/health", timeout=timeout)


def fetch_catalogue(gateway_root: str, timeout: float = 10.0) -> dict[str, Any]:
    """Read gateway /mesh/catalogue."""
    return _http_get_json(f"{gateway_root}/mesh/catalogue", timeout=timeout)


def fetch_policy(gateway_root: str, timeout: float = 5.0) -> dict[str, Any]:
    """Read gateway /mesh/policy."""
    return _http_get_json(f"{gateway_root}/mesh/policy", timeout=timeout)


# ---------------------------------------------------------------------------
# Catalogue model filtering
# ---------------------------------------------------------------------------

def filter_eligible_models(catalogue: dict[str, Any],
                           target_filter: list[str] | None = None,
                           include_downloaded: bool = False) -> list[dict[str, Any]]:
    """Filter catalogue models according to Uncommon Agency provider curation rules.

    Criteria:
    - Target kind 'tiiny' (unless explicit target_filter names another target)
    - "chat" in capabilities
    - routable is True
    - runnable is not False (True = running now, None = downloaded/untested)
    - status 'running' (or 'downloaded' when include_downloaded is True)
    - Valid mesh_id, deduplicated case-insensitively
    """
    raw_models = catalogue.get("models") or []
    if not isinstance(raw_models, list):
        return []

    target_set = set(target_filter) if target_filter else None
    seen_ids: set[str] = set()
    eligible: list[dict[str, Any]] = []

    for row in raw_models:
        if not isinstance(row, dict):
            continue

        mesh_id = str(row.get("mesh_id") or "").strip()
        if not mesh_id or "/" not in mesh_id:
            continue

        id_lower = mesh_id.lower()
        if id_lower in seen_ids:
            continue

        target = str(row.get("target") or "").strip()
        target_kind = str(row.get("target_kind") or "").strip()

        # Target kind check: default tiiny, or explicit target filter
        if target_set:
            if target not in target_set:
                continue
        else:
            if target_kind != "tiiny":
                continue

        caps = row.get("capabilities") or []
        if "chat" not in caps:
            continue

        if not row.get("routable"):
            continue

        # Runnable tri-state: True (running), None (downloaded/untested), False (refused/unsupported)
        runnable = row.get("runnable")
        if runnable is False:
            continue

        status = str(row.get("status") or "").strip().lower()
        if status == "running":
            is_running = True
        elif status == "downloaded":
            if not include_downloaded:
                continue
            is_running = False
        else:
            continue

        # Context window parsing
        cw = row.get("context_window")
        context_len = int(cw) if isinstance(cw, (int, float)) and int(cw) > 0 else None

        seen_ids.add(id_lower)
        eligible.append({
            "mesh_id": mesh_id,
            "target": target,
            "target_kind": target_kind,
            "status": status,
            "is_running": is_running,
            "runnable": runnable,
            "context_window": context_len,
            "capabilities": list(caps),
        })

    # Stable sort: running models first, then target priority, then mesh_id
    eligible.sort(key=lambda m: (not m["is_running"], m["target"], m["mesh_id"]))
    return eligible


# ---------------------------------------------------------------------------
# Hermes binary and profile discovery
# ---------------------------------------------------------------------------

def find_hermes_binary(custom_path: str | None = None) -> str | None:
    """Find the hermes executable."""
    if custom_path:
        p = Path(custom_path).expanduser()
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
        return None

    found = shutil.which("hermes")
    if found:
        return found

    candidates = [
        Path.home() / ".local" / "bin" / "hermes",
        Path("/opt/homebrew/bin/hermes"),
        Path("/usr/local/bin/hermes"),
    ]
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return str(c)
    return None


def get_hermes_version(hermes_bin: str, timeout: float = 5.0) -> str | None:
    """Query `hermes --version` and return the parsed semver."""
    try:
        # Check binary version without HERMES_HOME redirect so bootstrap resolves venv
        ver_env = dict(os.environ)
        ver_env.pop("HERMES_HOME", None)
        res = subprocess.run(
            [hermes_bin, "--version"],
            env=ver_env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        if res.returncode != 0:
            return None
        line = res.stdout.splitlines()[0] if res.stdout else ""
        match = re.search(r"\bv?([0-9]+\.[0-9]+\.[0-9]+)\b", line)
        if match:
            return match.group(1)
        return None
    except (subprocess.SubprocessError, OSError):
        return None


def resolve_hermes_root(custom_root: str | None = None) -> Path:
    """Resolve the Hermes root home directory.

    Reads custom_root, else HERMES_HOME, else ~/.hermes.
    Does NOT mutate os.environ['HERMES_HOME'] in-process!
    """
    if custom_root:
        return Path(custom_root).expanduser().resolve()
    env_home = os.environ.get("HERMES_HOME")
    if env_home:
        return Path(env_home).expanduser().resolve()
    return (Path.home() / ".hermes").resolve()


def list_profiles(hermes_root: Path) -> list[str]:
    """List valid local Hermes profiles.

    Default profile is always root; named profiles are valid subdirectories
    under profiles/ with no .deleted tombstone.
    """
    profiles = ["default"]
    pdir = hermes_root / "profiles"
    if pdir.is_dir():
        for entry in sorted(pdir.iterdir()):
            if not entry.is_dir():
                continue
            if not re.match(r"^[a-z0-9][a-z0-9_-]{0,63}$", entry.name):
                continue
            if (entry / ".deleted").exists():
                continue
            profiles.append(entry.name)
    return profiles


def run_hermes_config(hermes_bin: str,
                      hermes_root: Path,
                      profile: str,
                      subcommand: str,
                      args: list[str] | None = None,
                      timeout: float = 15.0) -> subprocess.CompletedProcess:
    """Execute `hermes -p <profile> config <subcommand> [args]` in isolated env."""
    cmd = [hermes_bin, "-p", profile, "config", subcommand]
    if args:
        cmd.extend(args)

    # Isolated env: pass HERMES_HOME strictly to the subprocess
    sub_env = dict(os.environ)
    sub_env["HERMES_HOME"] = str(hermes_root)

    return subprocess.run(
        cmd,
        env=sub_env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def get_profile_paths(hermes_bin: str, hermes_root: Path, profile: str) -> tuple[Path, Path]:
    """Ask Hermes for a profile's config path and env path."""
    res_path = run_hermes_config(hermes_bin, hermes_root, profile, "path")
    if res_path.returncode != 0:
        raise RuntimeError(f"Failed to get config path for profile {profile}: {res_path.stderr.strip()}")
    config_path = Path(res_path.stdout.strip()).resolve()

    res_env = run_hermes_config(hermes_bin, hermes_root, profile, "env-path")
    if res_env.returncode != 0:
        raise RuntimeError(f"Failed to get .env path for profile {profile}: {res_env.stderr.strip()}")
    env_path = Path(res_env.stdout.strip()).resolve()

    return config_path, env_path


# ---------------------------------------------------------------------------
# Profile .env writer with advisory lock
# ---------------------------------------------------------------------------

@contextmanager
def env_lock(env_path: Path, timeout: float = 5.0):
    """Acquire advisory flock on env_path.lock with bounded timeout."""
    lock_path = env_path.parent / f"{env_path.name}.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    start = time.time()
    fh = open(lock_path, "a", encoding="utf-8")
    try:
        while True:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (BlockingIOError, OSError):
                if time.time() - start > timeout:
                    raise TimeoutError(f"Timed out waiting for .env lock on {lock_path}")
                time.sleep(0.05)
        yield
    finally:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        fh.close()


def read_env_var(env_path: Path, var_name: str = "TIINY_MESH_KEY") -> str | None:
    """Read an environment variable value from a .env file."""
    if not env_path.exists():
        return None
    try:
        content = env_path.read_text(encoding="utf-8")
    except OSError:
        return None

    pattern = re.compile(rf"^\s*(?:export\s+)?{re.escape(var_name)}\s*=\s*(.*?)\s*$", re.MULTILINE)
    matches = pattern.findall(content)
    if not matches:
        return None
    if len(matches) > 1:
        raise ValueError(f"Duplicate {var_name} definitions found in {env_path}")
    val = matches[0]
    # Strip optional surrounding quotes
    if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
        val = val[1:-1]
    return val


def write_env_var(env_path: Path, var_name: str, var_val: str, timeout: float = 5.0) -> None:
    """Write or replace a variable in .env under advisory lock with atomic replace."""
    with env_lock(env_path, timeout=timeout):
        env_path.parent.mkdir(parents=True, exist_ok=True)
        content = ""
        if env_path.exists():
            content = env_path.read_text(encoding="utf-8")

        pattern = re.compile(rf"^(\s*(?:export\s+)?{re.escape(var_name)}\s*=\s*)(.*?)\s*$", re.MULTILINE)
        matches = pattern.findall(content)
        if len(matches) > 1:
            raise ValueError(f"Duplicate {var_name} definitions in {env_path}; refusing to rewrite")

        new_assignment = f"{var_name}={var_val}"
        if matches:
            new_content = pattern.sub(rf"\g<1>{var_val}", content)
        else:
            if content and not content.endswith("\n"):
                content += "\n"
            new_content = content + f"{new_assignment}\n"

        fd, tmp = tempfile.mkstemp(prefix=f"{env_path.name}.", suffix=".tmp", dir=str(env_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(new_content)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, env_path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


def remove_env_var(env_path: Path, var_name: str, timeout: float = 5.0) -> bool:
    """Remove a variable from .env under advisory lock."""
    if not env_path.exists():
        return False
    with env_lock(env_path, timeout=timeout):
        content = env_path.read_text(encoding="utf-8")
        pattern = re.compile(rf"^[ \t]*(?:export[ \t]+)?{re.escape(var_name)}[ \t]*=.*(?:\r?\n|$)", re.MULTILINE)
        new_content, count = pattern.subn("", content)
        if count == 0:
            return False

        fd, tmp = tempfile.mkstemp(prefix=f"{env_path.name}.", suffix=".tmp", dir=str(env_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(new_content)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, env_path)
            return True
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


# ---------------------------------------------------------------------------
# Scoped token issuance and verification
# ---------------------------------------------------------------------------

def ensure_profile_token(profile: str,
                         env_path: Path,
                         scopes: tuple[str, ...] = DEFAULT_SCOPES,
                         rotate_token: bool = False,
                         dry_run: bool = False) -> tuple[str, str, bool]:
    """Ensure a scoped agent token exists for this profile.

    Returns ``(agent_id, key, newly_issued)``.
    In dry_run, never issues or writes keys.
    """
    agent_id = f"hermes-{profile}"
    display_name = f"Hermes ({profile})"

    # Check live rows in agent_registry
    existing_row = None
    for row in agent_registry.agents():
        if row.get("id") == agent_id and not row.get("revoked"):
            existing_row = row
            break

    if dry_run:
        return agent_id, "dry-run-token-not-issued", False

    env_key = read_env_var(env_path, "TIINY_MESH_KEY")

    # Branch (a): live row exists and local .env key matches fingerprint and scopes
    if existing_row and env_key:
        fp = agent_registry.fingerprint(env_key)
        if secrets.compare_digest(fp, str(existing_row.get("fingerprint", ""))):
            existing_scopes = set(existing_row.get("scopes") or [])
            if existing_scopes >= set(scopes) and not rotate_token:
                return agent_id, env_key, False

    # Branch (c): live row exists but key missing/mismatched/insufficient
    if existing_row:
        if not rotate_token:
            raise ValueError(
                f"Profile {profile} already has registered agent {agent_id} in Uncommon Agency, "
                f"but local .env key does not match live fingerprint or required scopes. "
                f"Run with --rotate-token to revoke and issue a fresh key."
            )
        # Explicit rotate: revoke old row first
        agent_registry.revoke(agent_id)
        agent_registry.audit("revoked", agent_id, "", True, "revoked for profile token rotation")

    # Branch (b): issue fresh token
    issued = agent_registry.issue(
        agent_id=agent_id,
        owner="hermes",
        scopes=scopes,
        display_name=display_name,
        metadata={"harness": "hermes", "profile": profile},
    )
    plain_key = issued["key"]
    agent_registry.audit(
        "issued", agent_id, ",".join(scopes), True, f"issued for hermes profile {profile}"
    )

    write_env_var(env_path, "TIINY_MESH_KEY", plain_key)
    return agent_id, plain_key, True


# ---------------------------------------------------------------------------
# Backups and state file management
# ---------------------------------------------------------------------------

def backup_config(config_path: Path, profile: str) -> Path | None:
    """Create a private backup of config.yaml before modifying it."""
    if not config_path.exists():
        return None
    backup_dir = config_paths.config_home() / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(backup_dir, 0o700)

    timestamp = int(time.time())
    backup_file = backup_dir / f"{profile}_config_{timestamp}.yaml"

    content = config_path.read_bytes()
    fd, tmp = tempfile.mkstemp(prefix="cfg_bak.", dir=str(backup_dir))
    with os.fdopen(fd, "wb") as fh:
        fh.write(content)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, backup_file)
    return backup_file


def state_file_path() -> Path:
    """Where the hermes_setup.json state file lives."""
    return config_paths.path("hermes_setup.json")


def load_state() -> dict[str, Any]:
    """Load hermes_setup.json."""
    p = state_file_path()
    if not p.exists():
        return {"profiles": {}}
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"profiles": {}}


def save_state(state: dict[str, Any]) -> None:
    """Save hermes_setup.json with 0600 permissions."""
    p = state_file_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="hermes_setup.", suffix=".tmp", dir=str(p.parent))
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, p)


# ---------------------------------------------------------------------------
# Provider collision / adoption inspection
# ---------------------------------------------------------------------------

def inspect_profile_provider(hermes_bin: str,
                             hermes_root: Path,
                             profile: str,
                             intended_base_url: str) -> tuple[str, dict[str, Any] | None]:
    """Inspect existing provider entries in profile config to adopt or resolve slug.

    Returns ``(slug, existing_entry)``.
    """
    res = run_hermes_config(hermes_bin, hermes_root, profile, "get", ["--json", "providers"])
    providers: dict[str, Any] = {}
    if res.returncode == 0 and res.stdout.strip():
        try:
            providers = json.loads(res.stdout)
            if not isinstance(providers, dict):
                providers = {}
        except json.JSONDecodeError:
            providers = {}

    norm_target_url = intended_base_url.rstrip("/").lower()

    # 1. uncommon-agency exists and points to gateway
    if DEFAULT_SLUG in providers:
        return DEFAULT_SLUG, providers[DEFAULT_SLUG]

    # 2. tiinymesh exists and points to gateway
    if LEGACY_SLUG in providers:
        entry = providers[LEGACY_SLUG]
        base_url = str(entry.get("base_url") or entry.get("url") or "").rstrip("/").lower()
        if base_url == norm_target_url or not base_url:
            return LEGACY_SLUG, entry

    # 3. Check any other slug pointing to this gateway
    for slug, entry in providers.items():
        if isinstance(entry, dict):
            b_url = str(entry.get("base_url") or entry.get("url") or "").rstrip("/").lower()
            if b_url == norm_target_url:
                return slug, entry

    return DEFAULT_SLUG, None


# ---------------------------------------------------------------------------
# Core commands: setup, refresh, doctor, remove
# ---------------------------------------------------------------------------

def setup_hermes(profiles: list[str] | None = None,
                 all_profiles: bool = False,
                 gateway_url: str | None = None,
                 hermes_bin: str | None = None,
                 hermes_root: str | None = None,
                 targets: list[str] | None = None,
                 models: list[str] | None = None,
                 default_model: str | None = None,
                 include_downloaded: bool = False,
                 reserve: bool = False,
                 rotate_token: bool = False,
                 allow_untested_hermes: bool = False,
                 dry_run: bool = False,
                 yes: bool = False,
                 as_json: bool = False) -> int:
    """Set up Uncommon Agency as a custom model provider in Hermes profiles."""
    h_bin = find_hermes_binary(hermes_bin)
    if not h_bin:
        err = "Hermes binary not found. Install Hermes Agent or specify --hermes-bin."
        if as_json:
            print(json.dumps({"status": "error", "error": err}))
        else:
            print(f"error: {err}")
        return EXIT_ENV_UNAVAILABLE

    version = get_hermes_version(h_bin)
    if not version:
        err = f"Could not determine Hermes version from {h_bin}."
        if as_json:
            print(json.dumps({"status": "error", "error": err}))
        else:
            print(f"error: {err}")
        return EXIT_ENV_UNAVAILABLE

    if version not in TESTED_HERMES_VERSIONS:
        msg = f"Hermes version {version} is not in tested versions ({', '.join(sorted(TESTED_HERMES_VERSIONS))})."
        if not allow_untested_hermes:
            if as_json:
                print(json.dumps({"status": "error", "error": msg, "hint": "Pass --allow-untested-hermes to proceed."}))
            else:
                print(f"refusal: {msg}\nPass --allow-untested-hermes to proceed at your own risk.")
            return EXIT_ENV_UNAVAILABLE
        elif not as_json:
            print(f"warning: {msg} Proceeding with --allow-untested-hermes.")

    h_root = resolve_hermes_root(hermes_root)
    available_profiles = list_profiles(h_root)

    if all_profiles:
        selected_profiles = available_profiles
    elif profiles:
        for p in profiles:
            if p not in available_profiles:
                err = f"Profile {p!r} not found under {h_root}."
                if as_json:
                    print(json.dumps({"status": "error", "error": err}))
                else:
                    print(f"error: {err}")
                return EXIT_USAGE_OR_REFUSAL
        selected_profiles = profiles
    else:
        # Default profile
        selected_profiles = ["default"]

    # Connect to gateway
    try:
        root_url, base_url = resolve_gateway_url(gateway_url)
        catalogue = fetch_catalogue(root_url)
        policy = fetch_policy(root_url)
    except Exception as exc:
        err = f"Failed to connect to Uncommon Agency gateway: {exc}"
        if as_json:
            print(json.dumps({"status": "error", "error": err}))
        else:
            print(f"error: {err}")
        return EXIT_ENV_UNAVAILABLE

    # Check secondary cloud model warning
    secondary_warn = None
    chat_sec = (policy.get("policy") or {}).get("chat", {}).get("secondary")
    if chat_sec:
        secondary_warn = (
            f"Gateway policy has a secondary cloud model configured ({chat_sec}). "
            f"If local targets return upstream 429, prompts may silently fall back to cloud."
        )

    # Filter catalogue models
    eligible = filter_eligible_models(catalogue, target_filter=targets, include_downloaded=include_downloaded)
    if not eligible:
        err = "No eligible chat models found in catalogue. Ensure at least one Tiiny appliance is up with a chat model."
        if as_json:
            print(json.dumps({"status": "error", "error": err}))
        else:
            print(f"refusal: {err}")
        return EXIT_USAGE_OR_REFUSAL

    # Filter to explicit models if requested
    if models:
        model_set = set(models)
        eligible = [m for m in eligible if m["mesh_id"] in model_set]
        if not eligible:
            err = f"None of the requested models ({', '.join(models)}) are currently eligible in catalogue."
            if as_json:
                print(json.dumps({"status": "error", "error": err}))
            else:
                print(f"refusal: {err}")
            return EXIT_USAGE_OR_REFUSAL

    # Select default model
    eligible_ids = [m["mesh_id"] for m in eligible]
    if default_model:
        if default_model not in eligible_ids:
            err = f"Specified default model {default_model!r} is not in the eligible model list: {eligible_ids}"
            if as_json:
                print(json.dumps({"status": "error", "error": err}))
            else:
                print(f"refusal: {err}")
            return EXIT_USAGE_OR_REFUSAL
        chosen_default = default_model
    else:
        chosen_default = eligible_ids[0]

    # Build models map for Hermes config
    models_dict: dict[str, Any] = {}
    for m in eligible:
        m_entry: dict[str, Any] = {}
        if m.get("context_window"):
            m_entry["context_length"] = m["context_window"]
        models_dict[m["mesh_id"]] = m_entry

    results = []
    has_failure = False

    for prof in selected_profiles:
        try:
            cfg_path, env_path = get_profile_paths(h_bin, h_root, prof)
            slug, existing_entry = inspect_profile_provider(h_bin, h_root, prof, base_url)

            # Determine scopes — picker profiles never receive `schedule`
            # implicitly; intent/schedule is delegation-only.
            scopes = [s for s in DEFAULT_SCOPES if s != "schedule"]
            if reserve and "reserve" not in scopes:
                scopes.append("reserve")

            agent_id, key, newly_issued = ensure_profile_token(
                profile=prof,
                env_path=env_path,
                scopes=tuple(scopes),
                rotate_token=rotate_token,
                dry_run=dry_run,
            )

            backup_path = None
            if not dry_run:
                backup_path = backup_config(cfg_path, prof)

                # Write provider configuration fields via Hermes CLI
                prefix = f"providers.{slug}"
                run_hermes_config(h_bin, h_root, prof, "set", [f"{prefix}.name", DEFAULT_PROVIDER_NAME])
                run_hermes_config(h_bin, h_root, prof, "set", [f"{prefix}.base_url", base_url])
                run_hermes_config(h_bin, h_root, prof, "set", [f"{prefix}.api_mode", "chat_completions"])
                run_hermes_config(h_bin, h_root, prof, "set", [f"{prefix}.key_env", "TIINY_MESH_KEY"])
                run_hermes_config(h_bin, h_root, prof, "set", [f"{prefix}.discover_models", "false"])
                run_hermes_config(h_bin, h_root, prof, "set", [f"{prefix}.models", json.dumps(models_dict)])
                run_hermes_config(h_bin, h_root, prof, "set", [f"{prefix}.model", chosen_default])

                # Clean up legacy models_discovered if present
                run_hermes_config(h_bin, h_root, prof, "unset", [f"{prefix}.models_discovered"])

                # Verify with config check
                chk = run_hermes_config(h_bin, h_root, prof, "check")
                if chk.returncode != 0:
                    raise RuntimeError(f"Hermes config check failed for profile {prof}: {chk.stderr.strip()}")

                # Record in setup state
                state = load_state()
                state["profiles"][prof] = {
                    "slug": slug,
                    "agent_id": agent_id,
                    "gateway_url": base_url,
                    "models": eligible_ids,
                    "default_model": chosen_default,
                    "hermes_version": version,
                    "backup_path": str(backup_path) if backup_path else None,
                    "updated_at": time.time(),
                }
                save_state(state)

            results.append({
                "profile": prof,
                "slug": slug,
                "agent_id": agent_id,
                "base_url": base_url,
                "models": eligible_ids,
                "default_model": chosen_default,
                "backup_path": str(backup_path) if backup_path else None,
                "dry_run": dry_run,
                "status": "ok",
            })
        except Exception as exc:
            has_failure = True
            results.append({
                "profile": prof,
                "status": "error",
                "error": str(exc),
            })

    if as_json:
        out = {
            "status": "partial_failure" if has_failure else "ok",
            "results": results,
            "warning": secondary_warn,
        }
        print(json.dumps(out, indent=2))
    else:
        if secondary_warn:
            print(f"warning: {secondary_warn}")
        for r in results:
            if r["status"] == "ok":
                action = "would configure" if r.get("dry_run") else "configured"
                r_models = r.get("models")
                models_count = len(r_models) if isinstance(r_models, list) else 0
                print(f"✓ Profile {r['profile']}: {action} provider '{r['slug']}' with {models_count} models (default: {r['default_model']})")
            else:
                print(f"✗ Profile {r['profile']}: {r['error']}")

    if has_failure:
        return EXIT_PARTIAL_FAILURE if len([r for r in results if r["status"] == "ok"]) > 0 else EXIT_USAGE_OR_REFUSAL
    return EXIT_OK


def refresh_hermes(profiles: list[str] | None = None,
                   all_profiles: bool = False,
                   gateway_url: str | None = None,
                   hermes_bin: str | None = None,
                   hermes_root: str | None = None,
                   include_downloaded: bool = False,
                   default_model: str | None = None,
                   dry_run: bool = False,
                   yes: bool = False,
                   as_json: bool = False) -> int:
    """Refresh the curated models list in Hermes profiles from the gateway catalogue."""
    h_bin = find_hermes_binary(hermes_bin)
    if not h_bin:
        err = "Hermes binary not found."
        if as_json:
            print(json.dumps({"status": "error", "error": err}))
        else:
            print(f"error: {err}")
        return EXIT_ENV_UNAVAILABLE

    h_root = resolve_hermes_root(hermes_root)
    state = load_state()
    managed_profiles = list(state.get("profiles", {}).keys())

    if all_profiles:
        target_profiles = managed_profiles or list_profiles(h_root)
    elif profiles:
        target_profiles = profiles
    elif managed_profiles:
        target_profiles = managed_profiles
    else:
        target_profiles = ["default"]

    resolved_gw = gateway_url
    if not resolved_gw:
        for p in target_profiles:
            p_gw = state.get("profiles", {}).get(p, {}).get("gateway_url")
            if p_gw:
                resolved_gw = p_gw
                break

    try:
        root_url, base_url = resolve_gateway_url(resolved_gw)
        catalogue = fetch_catalogue(root_url)
    except Exception as exc:
        err = f"Failed to connect to Uncommon Agency gateway: {exc}"
        if as_json:
            print(json.dumps({"status": "error", "error": err}))
        else:
            print(f"error: {err}")
        return EXIT_ENV_UNAVAILABLE

    eligible = filter_eligible_models(catalogue, include_downloaded=include_downloaded)
    if not eligible:
        err = "No eligible chat models found in catalogue. Refusing to write empty model list."
        if as_json:
            print(json.dumps({"status": "error", "error": err}))
        else:
            print(f"refusal: {err}")
        return EXIT_USAGE_OR_REFUSAL

    eligible_ids = [m["mesh_id"] for m in eligible]
    models_dict: dict[str, Any] = {}
    for m in eligible:
        m_entry: dict[str, Any] = {}
        if m.get("context_window"):
            m_entry["context_length"] = m["context_window"]
        models_dict[m["mesh_id"]] = m_entry

    results = []
    has_failure = False

    for prof in target_profiles:
        try:
            prof_state = state.get("profiles", {}).get(prof, {})
            slug = prof_state.get("slug") or DEFAULT_SLUG

            chosen_default = default_model
            if not chosen_default:
                prev_default = prof_state.get("default_model")
                if prev_default and prev_default in eligible_ids:
                    chosen_default = prev_default
                else:
                    chosen_default = eligible_ids[0]

            if not dry_run:
                prefix = f"providers.{slug}"
                run_hermes_config(h_bin, h_root, prof, "set", [f"{prefix}.models", json.dumps(models_dict)])
                run_hermes_config(h_bin, h_root, prof, "set", [f"{prefix}.model", chosen_default])

                chk = run_hermes_config(h_bin, h_root, prof, "check")
                if chk.returncode != 0:
                    raise RuntimeError(f"Config check failed after refresh for profile {prof}")

                if prof not in state["profiles"]:
                    state["profiles"][prof] = {}
                state["profiles"][prof].update({
                    "slug": slug,
                    "models": eligible_ids,
                    "default_model": chosen_default,
                    "updated_at": time.time(),
                })
                save_state(state)

            results.append({
                "profile": prof,
                "slug": slug,
                "models": eligible_ids,
                "default_model": chosen_default,
                "status": "ok",
            })
        except Exception as exc:
            has_failure = True
            results.append({"profile": prof, "status": "error", "error": str(exc)})

    if as_json:
        print(json.dumps({"status": "partial_failure" if has_failure else "ok", "results": results}, indent=2))
    else:
        for r in results:
            if r["status"] == "ok":
                action = "would refresh" if dry_run else "refreshed"
                r_models = r.get("models")
                models_count = len(r_models) if isinstance(r_models, list) else 0
                print(f"✓ Profile {r['profile']}: {action} {models_count} models (default: {r['default_model']})")
            else:
                print(f"✗ Profile {r['profile']}: {r['error']}")

    if has_failure:
        return EXIT_PARTIAL_FAILURE if len([r for r in results if r["status"] == "ok"]) > 0 else EXIT_USAGE_OR_REFUSAL
    return EXIT_OK


def doctor_hermes(profiles: list[str] | None = None,
                  gateway_url: str | None = None,
                  hermes_bin: str | None = None,
                  hermes_root: str | None = None,
                  smoke: bool = False,
                  smoke_model: str | None = None,
                  as_json: bool = False) -> int:
    """Run diagnostics on Hermes configuration and Uncommon Agency connectivity."""
    checks: list[dict[str, Any]] = []
    overall_ok = True

    # 1. Hermes binary & version
    h_bin = find_hermes_binary(hermes_bin)
    if not h_bin:
        checks.append({"check": "hermes_binary", "status": "fail", "detail": "hermes binary not found"})
        overall_ok = False
        version = None
    else:
        version = get_hermes_version(h_bin)
        status = "ok" if version in TESTED_HERMES_VERSIONS else "warn"
        checks.append({"check": "hermes_version", "status": status, "version": version, "bin": h_bin})
        if status == "warn":
            checks[-1]["detail"] = f"Hermes version {version} is not in tested versions ({TESTED_HERMES_VERSIONS})"

    h_root = resolve_hermes_root(hermes_root)
    state = load_state()

    available = list_profiles(h_root)
    target_profiles = profiles or list(state.get("profiles", {}).keys()) or ["default"]

    resolved_gw = gateway_url
    if not resolved_gw:
        for p in target_profiles:
            p_gw = state.get("profiles", {}).get(p, {}).get("gateway_url")
            if p_gw:
                resolved_gw = p_gw
                break

    # 2. Gateway connectivity & catalogue
    gw_ok = True
    try:
        root_url, base_url = resolve_gateway_url(resolved_gw)
        health = fetch_health(root_url)
        catalogue = fetch_catalogue(root_url)
        policy = fetch_policy(root_url)
        eligible = filter_eligible_models(catalogue, include_downloaded=True)
        checks.append({
            "check": "gateway_health",
            "status": "ok",
            "url": root_url,
            "version": health.get("version"),
            "eligible_models": len(eligible),
        })

        chat_sec = (policy.get("policy") or {}).get("chat", {}).get("secondary")
        if chat_sec:
            checks.append({
                "check": "policy_secondary",
                "status": "warn",
                "secondary": chat_sec,
                "detail": f"Secondary cloud model configured: {chat_sec}. Prompts may fall back on 429.",
            })
    except Exception as exc:
        gw_ok = False
        overall_ok = False
        checks.append({"check": "gateway_health", "status": "fail", "detail": str(exc)})

    for prof in target_profiles:
        prof_checks: list[dict[str, Any]] = []
        if prof not in available:
            prof_checks.append({"check": "profile_exists", "status": "fail", "detail": f"Profile {prof} not found"})
            checks.append({"profile": prof, "checks": prof_checks})
            overall_ok = False
            continue

        if not h_bin:
            continue

        try:
            cfg_path, env_path = get_profile_paths(h_bin, h_root, prof)
            prof_checks.append({
                "check": "profile_paths",
                "status": "ok",
                "config_path": str(cfg_path),
                "env_path": str(env_path),
            })

            # Check config validity
            chk = run_hermes_config(h_bin, h_root, prof, "check")
            if chk.returncode != 0:
                prof_checks.append({"check": "config_check", "status": "fail", "detail": chk.stderr.strip()})
                overall_ok = False
            else:
                prof_checks.append({"check": "config_check", "status": "ok"})

            # Check provider entry
            slug, entry = inspect_profile_provider(h_bin, h_root, prof, base_url if gw_ok else "http://127.0.0.1:8767/v1")
            if not entry:
                prof_checks.append({"check": "provider_entry", "status": "fail", "detail": f"No provider configured for {slug}"})
                overall_ok = False
            else:
                cfg_models = list((entry.get("models") or {}).keys())
                cfg_default = entry.get("model")
                prof_checks.append({
                    "check": "provider_entry",
                    "status": "ok",
                    "slug": slug,
                    "models_count": len(cfg_models),
                    "default_model": cfg_default,
                    "discover_models": entry.get("discover_models"),
                })

            # Check .env token
            env_key = read_env_var(env_path, "TIINY_MESH_KEY")
            if not env_key:
                prof_checks.append({"check": "env_token", "status": "fail", "detail": "TIINY_MESH_KEY missing from .env"})
                overall_ok = False
            else:
                # Verify token against agent_registry
                who = agent_registry.verify(env_key)
                if not who.get("agent"):
                    prof_checks.append({"check": "env_token", "status": "fail", "detail": "Token does not verify in registry"})
                    overall_ok = False
                else:
                    prof_checks.append({
                        "check": "env_token",
                        "status": "ok",
                        "agent": who["agent"],
                        "scopes": who.get("scopes"),
                    })

            # Optional smoke test
            if smoke and gw_ok and env_key:
                target_model = smoke_model or (entry.get("model") if entry else None)
                if not target_model:
                    prof_checks.append({"check": "smoke", "status": "fail", "detail": "No model specified for smoke test"})
                else:
                    try:
                        smoke_req = urllib.request.Request(
                            f"{base_url}/chat/completions",
                            data=json.dumps({
                                "model": target_model,
                                "messages": [{"role": "user", "content": "ping"}],
                                "max_tokens": 16,
                                "stream": False,
                            }).encode("utf-8"),
                            headers={
                                "Content-Type": "application/json",
                                "Authorization": f"Bearer {env_key}",
                            },
                        )
                        with urllib.request.urlopen(smoke_req, timeout=30.0) as resp:
                            smoke_resp = json.loads(resp.read().decode("utf-8"))
                            prof_checks.append({
                                "check": "smoke",
                                "status": "ok",
                                "model": target_model,
                                "finish_reason": (smoke_resp.get("choices") or [{}])[0].get("finish_reason"),
                            })
                    except Exception as exc:
                        prof_checks.append({"check": "smoke", "status": "fail", "detail": str(exc)})
                        overall_ok = False

        except Exception as exc:
            prof_checks.append({"check": "profile_doctor", "status": "fail", "detail": str(exc)})
            overall_ok = False

        checks.append({"profile": prof, "checks": prof_checks})

    if as_json:
        print(json.dumps({"status": "ok" if overall_ok else "fail", "checks": checks}, indent=2))
    else:
        for c in checks:
            if "profile" in c:
                print(f"Profile: {c['profile']}")
                for pc in c["checks"]:
                    mark = "✓" if pc["status"] == "ok" else ("!" if pc["status"] == "warn" else "✗")
                    detail = f" - {pc.get('detail')}" if pc.get("detail") else ""
                    print(f"  [{mark}] {pc['check']}{detail}")
            else:
                mark = "✓" if c["status"] == "ok" else ("!" if c["status"] == "warn" else "✗")
                detail = f" - {c.get('detail')}" if c.get("detail") else ""
                print(f"[{mark}] {c['check']}{detail}")

    return EXIT_OK if overall_ok else EXIT_USAGE_OR_REFUSAL


def remove_hermes(profiles: list[str] | None = None,
                  hermes_bin: str | None = None,
                  hermes_root: str | None = None,
                  revoke_token: bool = False,
                  dry_run: bool = False,
                  yes: bool = False,
                  as_json: bool = False) -> int:
    """Remove Uncommon Agency provider configuration from Hermes profiles."""
    h_bin = find_hermes_binary(hermes_bin)
    if not h_bin:
        err = "Hermes binary not found."
        if as_json:
            print(json.dumps({"status": "error", "error": err}))
        else:
            print(f"error: {err}")
        return EXIT_ENV_UNAVAILABLE

    h_root = resolve_hermes_root(hermes_root)
    state = load_state()
    managed_profiles = list(state.get("profiles", {}).keys())
    target_profiles = profiles or managed_profiles or ["default"]

    results = []
    has_failure = False

    for prof in target_profiles:
        try:
            cfg_path, env_path = get_profile_paths(h_bin, h_root, prof)
            slug = state.get("profiles", {}).get(prof, {}).get("slug") or DEFAULT_SLUG

            backup_path = None
            if not dry_run:
                backup_path = backup_config(cfg_path, prof)
                # Unset provider entry in Hermes config
                run_hermes_config(h_bin, h_root, prof, "unset", [f"providers.{slug}"])

                if revoke_token:
                    agent_id = f"hermes-{prof}"
                    agent_registry.revoke(agent_id)
                    agent_registry.audit("revoked", agent_id, "", True, "revoked during hermes remove")
                    remove_env_var(env_path, "TIINY_MESH_KEY")

                if prof in state.get("profiles", {}):
                    del state["profiles"][prof]
                    save_state(state)

            results.append({
                "profile": prof,
                "slug": slug,
                "token_revoked": revoke_token,
                "backup_path": str(backup_path) if backup_path else None,
                "status": "ok",
            })
        except Exception as exc:
            has_failure = True
            results.append({"profile": prof, "status": "error", "error": str(exc)})

    if as_json:
        print(json.dumps({"status": "partial_failure" if has_failure else "ok", "results": results}, indent=2))
    else:
        for r in results:
            if r["status"] == "ok":
                action = "would remove" if dry_run else "removed"
                tok_note = " (and revoked token)" if r.get("token_revoked") else ""
                print(f"✓ Profile {r['profile']}: {action} provider '{r['slug']}'{tok_note}")
            else:
                print(f"✗ Profile {r['profile']}: {r['error']}")

    if has_failure:
        return EXIT_PARTIAL_FAILURE if len([r for r in results if r["status"] == "ok"]) > 0 else EXIT_USAGE_OR_REFUSAL
    return EXIT_OK


def list_curated_models(gateway_url: str | None = None,
                        targets: list[str] | None = None,
                        include_downloaded: bool = False,
                        as_json: bool = False) -> int:
    """Print curated models available from the gateway for copy/pasting into agent configs."""
    try:
        root_url, base_url = resolve_gateway_url(gateway_url)
        catalogue = fetch_catalogue(root_url)
    except Exception as exc:
        err = f"Failed to reach gateway catalogue: {exc}"
        if as_json:
            print(json.dumps({"status": "error", "error": err}))
        else:
            print(f"error: {err}")
        return EXIT_ENV_UNAVAILABLE

    models = filter_eligible_models(catalogue, target_filter=targets, include_downloaded=include_downloaded)
    if as_json:
        print(json.dumps({"base_url": base_url, "models": models}, indent=2))
        return EXIT_OK

    print(f"Gateway OpenAI-compatible Base URL: {base_url}")
    print(f"Curated chat models ({len(models)} eligible):")
    print("-" * 78)
    print(f"{'Mesh ID':<36} {'Target':<14} {'Status':<12} {'Context':<10}")
    print("-" * 78)
    for m in models:
        cw = str(m.get("context_window") or "default")
        print(f"{m['mesh_id']:<36} {m['target']:<14} {m['status']:<12} {cw:<10}")
    print("-" * 78)
    print("Copy the exact Mesh ID into your agent's model configuration.")
    return EXIT_OK
