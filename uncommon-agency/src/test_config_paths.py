#!/usr/bin/env python3
"""Tests for the configuration resolver.

Two rules, and both exist so the rename is not a cutover:

* the configuration directory resolves to the **new** one when it
  exists, the **old** one when it does not, and the new one when
  neither does — so nothing is moved, and a fresh install never creates
  the old one;
* an environment variable is read under its **current** name or its
  **old** one, and the current name wins when both are set — so every
  deployment that exists today keeps working, and a new one can
  override it.

A rule that cannot be shown to fail against a wrong answer is not a
rule, so each test here names the state it is proving.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import config_paths  # noqa: E402

# ------------------------------------------------------------ the directory

def test_the_new_directory_wins_when_it_exists(tmp_path, monkeypatch):
    """Both present: the new one is the one that is used."""
    home = tmp_path / ".hermes"
    monkeypatch.setenv("HERMES_HOME", str(home))
    (home / "mesh").mkdir(parents=True)
    (home / "agent-commons").mkdir(parents=True)
    assert config_paths.config_home() == home / "agent-commons"

def test_the_old_directory_is_read_when_the_new_one_is_absent(tmp_path, monkeypatch):
    """Only the old one present: it is read, because nothing was moved."""
    home = tmp_path / ".hermes"
    monkeypatch.setenv("HERMES_HOME", str(home))
    (home / "mesh").mkdir(parents=True)
    assert config_paths.config_home() == home / "mesh"

def test_a_fresh_install_gets_the_new_directory(tmp_path, monkeypatch):
    """Neither present: the new one, and the old one is never created."""
    home = tmp_path / ".hermes"
    monkeypatch.setenv("HERMES_HOME", str(home))
    assert config_paths.config_home() == home / "agent-commons"
    assert not (home / "mesh").exists()

def test_the_old_directory_is_never_written(tmp_path, monkeypatch):
    """Resolving the directory does not create the old one."""
    home = tmp_path / ".hermes"
    monkeypatch.setenv("HERMES_HOME", str(home))
    config_paths.config_file()
    config_paths.path("gateway_key")
    assert not (home / "mesh").exists()
    assert not (home / "agent-commons").exists()

def test_a_file_inside_the_directory_is_under_it(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    monkeypatch.setenv("HERMES_HOME", str(home))
    (home / "mesh").mkdir(parents=True)
    assert config_paths.path("gateway_key") == home / "mesh" / "gateway_key"
    assert config_paths.config_file() == home / "mesh" / "config.json"

# ----------------------------------------------------------- the environment

def test_the_new_name_wins_when_both_are_set(monkeypatch):
    """A new deployment overrides a legacy one without editing it."""
    monkeypatch.setenv("TIINY_MESH_CONFIG", "/old/config.json")
    monkeypatch.setenv("AGENT_COMMONS_CONFIG", "/new/config.json")
    assert config_paths.env("TIINY_MESH_CONFIG") == "/new/config.json"

def test_the_old_name_is_read_when_the_new_one_is_unset(monkeypatch):
    """The deployment that exists today keeps working untouched."""
    monkeypatch.delenv("AGENT_COMMONS_CONFIG", raising=False)
    monkeypatch.setenv("TIINY_MESH_CONFIG", "/old/config.json")
    assert config_paths.env("TIINY_MESH_CONFIG") == "/old/config.json"

def test_either_spelling_finds_the_same_value(monkeypatch):
    """The map is symmetric: the new name finds the old value too."""
    monkeypatch.delenv("AGENT_COMMONS_CONFIG", raising=False)
    monkeypatch.setenv("TIINY_MESH_CONFIG", "/old/config.json")
    assert config_paths.env("AGENT_COMMONS_CONFIG") == "/old/config.json"

def test_an_unset_variable_falls_back_to_the_default(monkeypatch):
    monkeypatch.delenv("AGENT_COMMONS_PORT", raising=False)
    monkeypatch.delenv("TIINY_MESH_PORT", raising=False)
    assert config_paths.env("TIINY_MESH_PORT", "8767") == "8767"

def test_a_blank_value_is_not_a_value(monkeypatch):
    """An exported-but-empty variable is not an answer."""
    monkeypatch.setenv("AGENT_COMMONS_KEY", "   ")
    monkeypatch.delenv("TIINY_MESH_KEY", raising=False)
    assert config_paths.env("TIINY_MESH_KEY") == ""

def test_every_alias_is_symmetric():
    """The map and its inverse agree — a one-way map is a trap."""
    for old, new in config_paths._ALIASES.items():
        assert config_paths._OLD_NAMES[new] == old
    assert len(config_paths._ALIASES) == len(config_paths._OLD_NAMES)

def test_the_mesh_loads_both_spellings_from_the_env_file():
    """A user may write either name into the env file."""
    names = config_paths.env_names()
    assert "TIINY_MESH_KEY" in names
    assert "AGENT_COMMONS_KEY" in names
    assert "TIINY_API_KEY" not in names  # a box credential, not ours


def test_xdg_zero_root_config_dir_is_used_when_hermes_dirs_absent(tmp_path, monkeypatch):
    """On a Linux/Tiiny zero-root install with no ~/.hermes config, ~/.config/uncommon-agency wins."""
    monkeypatch.delenv("HERMES_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    xdg = tmp_path / ".config" / "uncommon-agency"
    xdg.mkdir(parents=True)
    (xdg / "config.json").write_text("{}", encoding="utf-8")
    assert config_paths.config_home() == xdg
    assert config_paths.config_file() == xdg / "config.json"
