"""Tests for ``uncommon-agency skill export|path`` and post-install skill guidance.

Covers:
  - Exporting ``uncommon-agency/SKILL.md`` from both the installed package and
    a real built standalone ``.pyz`` ZipApp;
  - Refusing to clobber existing files without ``--force`` (and overwriting
    cleanly with ``--force``);
  - ``--all`` exporting ``AGENT-GUIDE.md``, ``ADAPTERS.md``, and
    ``CONFIGURING-OTHER-AGENTS.md``;
  - Presence of the post-install skill/key/Hermes/other-harnesses instructions
    in both the setup wizard close and ``scripts/install-tiiny.sh``.
"""
from __future__ import annotations

import os
import subprocess
import sys
import zipapp
from pathlib import Path

import pytest


def _repo_root() -> Path:
    here = Path(__file__).resolve().parent
    # Works from both flat tree (UncommonAgency/) and installed package (uncommon_agency/)
    if (here / "uncommon_agency" / "cli.py").is_file():
        return here
    return here.parent


def _package_dir() -> Path:
    here = Path(__file__).resolve().parent
    if (here / "cli.py").is_file() and (here / "skill").is_dir():
        return here
    return here / "uncommon_agency"


def _build_temp_pyz(tmp_path: Path) -> Path:
    """Build a minimal standalone .pyz containing uncommon_agency/cli.py and skill/."""
    pkg = _package_dir()
    stage = tmp_path / "stage"
    ua_dst = stage / "uncommon_agency"
    ua_dst.mkdir(parents=True)

    # Copy core modules needed to run `cli.py skill export|path`
    for mod in ("__init__.py", "cli.py", "config_paths.py"):
        src = pkg / mod
        if src.is_file():
            (ua_dst / mod).write_bytes(src.read_bytes())

    # Copy the shipped skill tree
    skill_src = pkg / "skill"
    assert (skill_src / "uncommon-agency" / "SKILL.md").is_file(), f"missing skill at {skill_src}"
    for src in skill_src.rglob("*"):
        if src.is_file():
            rel = src.relative_to(skill_src)
            dst = ua_dst / "skill" / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())

    (stage / "__main__.py").write_text(
        "import sys\nfrom uncommon_agency.cli import main\nif __name__ == '__main__':\n    sys.exit(main())\n",
        encoding="utf-8",
    )

    # Name without .pyz suffix to match ~/.local/bin/uncommon-agency installed by install-tiiny.sh
    pyz_path = tmp_path / "uncommon-agency"
    zipapp.create_archive(stage, target=pyz_path, interpreter="/usr/bin/env python3", compressed=True)
    return pyz_path


def test_skill_export_from_built_pyz_and_no_clobber(tmp_path):
    """Exporting from a standalone .pyz writes SKILL.md, refuses to clobber, and supports --all/--force."""
    pyz = _build_temp_pyz(tmp_path)
    dest = tmp_path / "my-skills"
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}

    # 1. Fresh export writes uncommon-agency/SKILL.md only
    p1 = subprocess.run(
        [sys.executable, str(pyz), "skill", "export", str(dest)],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=30,
    )
    assert p1.returncode == 0, p1.stderr
    skill_md = dest / "uncommon-agency" / "SKILL.md"
    assert skill_md.is_file()
    assert len(skill_md.read_text(encoding="utf-8")) > 200
    assert not (dest / "AGENT-GUIDE.md").exists()
    assert "hermes setup" in p1.stdout
    assert "CONFIGURING-OTHER-AGENTS.md" in p1.stdout

    # 2. Second export without --force MUST refuse to clobber
    sentinel = "# user customized skill\n"
    skill_md.write_text(sentinel, encoding="utf-8")
    p2 = subprocess.run(
        [sys.executable, str(pyz), "skill", "export", str(dest)],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=30,
    )
    assert p2.returncode != 0
    assert "refusing to overwrite" in p2.stderr
    assert skill_md.read_text(encoding="utf-8") == sentinel

    # 3. Export with --all --force overwrites and nests companion docs under uncommon-agency/
    p3 = subprocess.run(
        [sys.executable, str(pyz), "skill", "export", str(dest), "--all", "--force"],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=30,
    )
    assert p3.returncode == 0, p3.stderr
    assert skill_md.read_text(encoding="utf-8") != sentinel
    for doc in ("AGENT-GUIDE.md", "ADAPTERS.md", "CONFIGURING-OTHER-AGENTS.md"):
        assert (dest / "uncommon-agency" / doc).is_file(), f"missing nested companion doc {doc}"
        assert not (dest / doc).exists(), f"companion doc {doc} must be nested under uncommon-agency/, not loose at root"

    # 4. `skill path` from .pyz explains export cleanly
    p4 = subprocess.run(
        [sys.executable, str(pyz), "skill", "path"],
        cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=30,
    )
    assert p4.returncode == 0
    assert "skill export" in p4.stdout


def test_wizard_close_and_installer_banner_include_skill_steps(tmp_path):
    """Both wizard close and install-tiiny.sh banner instruct skill export, scoped key, and Hermes/other harnesses."""
    cfg = tmp_path / "cfg.json"
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["UA_FORCE_TIINY_HOST"] = "0"
    proc = subprocess.run(
        [sys.executable, "-m", "uncommon_agency.cli", "--setup", "--config", str(cfg)],
        input="0\nnone\n6\n",
        text=True, capture_output=True, cwd=str(_repo_root()), env=env, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    for needle in (
        "uncommon-agency skill export",
        "uncommon-agency agent issue",
        "uncommon-agency hermes setup",
        "CONFIGURING-OTHER-AGENTS.md",
    ):
        assert needle in proc.stdout, f"wizard close missing: {needle}"

    installer = _repo_root() / "scripts" / "install-tiiny.sh"
    if installer.is_file():
        body = installer.read_text(encoding="utf-8")
        for needle in (
            "skill export",
            "agent issue",
            "hermes setup",
            "CONFIGURING-OTHER-AGENTS.md",
        ):
            assert needle in body, f"install-tiiny.sh missing: {needle}"
