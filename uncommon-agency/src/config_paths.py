"""Where the configuration lives, and what the environment calls it.

Two things live here, and both exist so the rename is not a cutover.

**The configuration directory.** It is moving from ``~/.hermes/mesh`` to
``~/.hermes/agent-commons``. It moves by *resolution*, not by moving
files: the new directory is used when it exists, the old one is read
when the new one does not, and the new one is what a fresh install
creates. Nothing is ever copied or deleted, because the old directory
holds the gateway key, the device registry, the live source registry
(8,441 records) and the live reservation state. Moving it is an
operation on a running system, and a rename is not an operation on a
running system.

**The environment variables.** ``TIINY_MESH_*`` is the contract between
the gateway and every deployment that already exists — this machine's
own ``~/.hermes/config.yaml``, the launchd plist, the router skill, and
whatever the operator exports. Renaming those in place would break all
of them at once, and the failure would be *silent*: a missing key
variable reads as "no key", which looks like an unreachable box.

So every name has an ``AGENT_COMMONS_*`` alias. The new name wins when
both are set; the old name keeps working forever. This is the same rule
as the directory, applied to the environment: one shape, two surfaces.

**Every module that needs either of these calls THIS module.** Four
copies of the path is four places for the gateway and the CLI to
disagree — and they did disagree, for weeks, until this module existed.
"""

from __future__ import annotations

import os
from pathlib import Path


#: The directory the configuration used to live in. Read, never written,
#: never deleted.
LEGACY_DIR_NAME = "mesh"

#: The directory the configuration lives in now.
CURRENT_DIR_NAME = "agent-commons"


#: The environment variables that name the configuration, each with the
#: name it now answers to. The old name is the key; the new name is the
#: value. A reader accepts either.
_ALIASES = {
    "TIINY_MESH_CONFIG": "AGENT_COMMONS_CONFIG",
    "TIINY_MESH_ENV": "AGENT_COMMONS_ENV",
    "TIINY_MESH_KEY": "AGENT_COMMONS_KEY",
    "TIINY_MESH_KEY_FILE": "AGENT_COMMONS_KEY_FILE",
    "TIINY_MESH_URL": "AGENT_COMMONS_URL",
    "TIINY_MESH_HOST": "AGENT_COMMONS_HOST",
    "TIINY_MESH_PORT": "AGENT_COMMONS_PORT",
    "TIINY_MESH_LOG": "AGENT_COMMONS_LOG",
    "TIINY_MESH_QUIET": "AGENT_COMMONS_QUIET",
    "TIINY_MESH_SRC": "AGENT_COMMONS_SRC",
}

#: The same map, the other way round, so a caller that already knows the
#: new name still finds the old one.
_OLD_NAMES = {new: old for old, new in _ALIASES.items()}


def home() -> Path:
    """The Hermes home directory, read now rather than at import.

    ``HERMES_HOME`` is a setting, not a constant: a reader who exports it
    after the module is loaded expects it to be honoured.
    """
    return Path(os.environ.get("HERMES_HOME", "~/.hermes")).expanduser()


def current_dir() -> Path:
    """Where the configuration lives now."""
    return home() / CURRENT_DIR_NAME


def legacy_dir() -> Path:
    """Where the configuration used to live."""
    return home() / LEGACY_DIR_NAME


def xdg_dir() -> Path:
    """Where the zero-root Linux/Tiiny installer places configuration."""
    base = Path(os.environ.get("XDG_CONFIG_HOME", "~/.config")).expanduser()
    return base / "uncommon-agency"


def config_home() -> Path:
    """The directory the configuration is read from and written to.

    The new directory wins when it exists. The old one is used when the
    new one does not. On Linux/Tiiny zero-root installs (where neither
    Hermes directory holds a config.json and HERMES_HOME is not explicitly
    overridden), ``~/.config/uncommon-agency`` is used when its
    ``config.json`` exists. When none exists, the new directory is
    returned so a fresh install creates the new one and never the old.

    **Nothing is moved.** The old directory keeps its contents, its
    credentials and its state, and a reader that wants the new layout
    gets it by creating the new directory.
    """
    current, legacy, xdg = current_dir(), legacy_dir(), xdg_dir()
    if (current / "config.json").exists():
        return current
    if (legacy / "config.json").exists():
        return legacy
    if "HERMES_HOME" not in os.environ and (xdg / "config.json").exists():
        return xdg
    if current.exists():
        return current
    if legacy.exists():
        return legacy
    return current


def path(*parts: str) -> Path:
    """A file inside the configuration directory."""
    return config_home().joinpath(*parts)


def config_file() -> Path:
    """The mesh configuration file."""
    return path("config.json")


def env(name: str, default: str = "") -> str:
    """Read an environment variable under its current name or its old one.

    The current name wins when both are set, so an operator can override
    a legacy deployment with the new name. The old name is still read
    when the current one is unset, so every deployment that exists today
    keeps working without being edited.

    ``name`` may be given as either name; the map is symmetric.
    """
    current = _ALIASES.get(name)
    if current:
        candidates = (current, name)
    else:
        legacy = _OLD_NAMES.get(name)
        candidates = (name, legacy) if legacy else (name,)
    for candidate in candidates:
        value = os.environ.get(candidate, "").strip()
        if value:
            return value
    return default


def env_path(name: str, default: Path | str | None = None) -> Path:
    """Read an environment variable that names a path."""
    value = env(name)
    if value:
        return Path(value).expanduser()
    if default is None:
        return current_dir()
    return Path(default).expanduser()


def env_names() -> tuple[str, ...]:
    """Every name the mesh may read for itself, old and new.

    The mesh loads only the names it uses out of the environment file —
    that file is a general-purpose secret store, and loading all of it
    put every secret in it into every process that imported the mesh.
    Both spellings are listed, so an operator can write either.
    """
    return tuple(sorted(set(_ALIASES) | set(_ALIASES.values())))
