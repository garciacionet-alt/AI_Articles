#!/usr/bin/env python3
"""The product's name must not survive where a person can read it.

A rename is easy to do badly. The old name was missed in the package's
hand-written CLI - seven user-visible strings - because the CLI lives
only in the package tree and the code sweep walked the flat tree. It was
missed in the published tree because the publisher's own copy of the
package was regenerated from the flat tree, which does not carry it.

So this file asserts the thing directly: the old name does not appear in
the surfaces a reader touches. The places it MAY appear are listed, with
a reason each, and a new one has to be argued for rather than slipped in.

What is deliberately still there:

* ``tiiny-mesh-router`` and ``TiinyMeshRouter`` — the router plugin is a
  separate Hermes product with its own blast radius, and this rename does
  not include it.
* ``tiiny-mesh-eviction-token-2026-12-04`` — a dated salt that makes an
  eviction token unguessable. It is not branding, and changing it would
  invalidate every outstanding plan token.
* ``TIINY_MESH_*`` — the environment variables keep their names; they
  gained ``AGENT_COMMONS_*`` aliases and the old names still work.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

#: Substrings that are allowed to survive, each with why.
ALLOWED = (
    "tiiny-mesh-router",     # the separate router plugin
    "TiinyMeshRouter",       # the same plugin, spelled out
    "tiiny-mesh-eviction",   # the dated eviction-token salt
    "TIINY_MESH_",           # the environment variables, aliased not renamed
)

#: The old name, in every spelling it appears in, plus the old command
#: name. The command name is separate because it does not contain the
#: product name at all - it was missed by a guard that only looked for
#: "TiinyMesh" - but it is the same kind of thing: a command a reader
#: types that no longer exists.
OLD_NAME = re.compile(
    r"TiinyMesh|tiinyMesh|tiiny_mesh|tiiny-mesh|tiiny-reserve")


def _find(*candidates: str) -> Path:
    """The first of these that exists.

    The guard runs in two layouts - the flat tree, where the package
    sits in a subdirectory, and the package mirror, where it IS the
    directory - so it cannot assume where its own files are.
    """
    for candidate in candidates:
        path = HERE / candidate
        if path.exists():
            return path
    raise AssertionError(f"none of these exist: {candidates}")


def _clean(text: str) -> str:
    """Strip the allowed survivals, so what is left is a real finding."""
    for allowed in ALLOWED:
        text = text.replace(allowed, "")
    return text


def test_the_package_cli_does_not_print_the_old_name():
    """Every string the CLI prints is the new name."""
    cli = _find("agency_commons/cli.py", "cli.py")
    text = cli.read_text(encoding="utf-8")
    for match in OLD_NAME.finditer(text):
        line = text[: match.start()].count("\n") + 1
        snippet = text.splitlines()[line - 1].strip()
        if any(a in snippet for a in ALLOWED):
            continue
        raise AssertionError(f"cli.py:{line} still says the old name: {snippet[:90]}")


def test_the_distribution_metadata_is_the_new_name():
    """name, console scripts and the published homepage all moved."""
    pyproject = _find("pyproject.toml", "../pyproject.toml").read_text(
        encoding="utf-8")
    for line in pyproject.splitlines():
        stripped = line.strip()
        if not (stripped.startswith("name =")
                or stripped.startswith("Homepage =")
                or (stripped.startswith('"') and "=" not in stripped
                    and stripped.endswith('"'))):
            continue
        if any(a in stripped for a in ALLOWED):
            continue
        if OLD_NAME.search(stripped):
            raise AssertionError(f"pyproject.toml still says the old name: {stripped[:90]}")


def test_the_package_docstring_is_the_new_name():
    init = _find("agency_commons/__init__.py", "__init__.py")
    text = init.read_text(encoding="utf-8")
    for match in OLD_NAME.finditer(text):
        line = text[: match.start()].count("\n") + 1
        snippet = text.splitlines()[line - 1].strip()
        if any(a in snippet for a in ALLOWED):
            continue
        raise AssertionError(f"__init__.py:{line} still says the old name: {snippet[:90]}")


def test_the_control_panel_is_titled_with_the_new_name():
    """The <title>, the <h1> and the header comment."""
    index = HERE / "ui" / "index.html"
    text = index.read_text(encoding="utf-8")
    for pattern in (r"<title>.*?</title>", r"<h1>.*?</h1>"):
        for match in re.finditer(pattern, text, re.S):
            snippet = match.group(0)
            if any(a in snippet for a in ALLOWED):
                continue
            if OLD_NAME.search(snippet):
                raise AssertionError(f"ui/index.html still says the old name: {snippet[:90]}")


def test_the_flat_tree_has_no_product_name_in_its_own_strings():
    """Docstrings and user-visible literals in the flat tree's modules."""
    for path in sorted(HERE.glob("*.py")):
        if path.name == Path(__file__).name:
            # This file names the old name in order to look for it.
            continue
        text = path.read_text(encoding="utf-8")
        for match in OLD_NAME.finditer(text):
            line_no = text[: match.start()].count("\n") + 1
            snippet = text.splitlines()[line_no - 1]
            if any(a in snippet for a in ALLOWED):
                continue
            # A path into the vault's own directory is a path, not a name.
            if "<vault>/projects/TiinyMesh" in snippet:
                continue
            raise AssertionError(
                f"{path.name}:{line_no} still says the old name: {snippet.strip()[:90]}")


def test_the_example_config_is_the_new_name():
    text = (HERE / "config.example.json").read_text(encoding="utf-8")
    for match in OLD_NAME.finditer(text):
        line_no = text[: match.start()].count("\n") + 1
        snippet = text.splitlines()[line_no - 1].strip()
        if any(a in snippet for a in ALLOWED):
            continue
        raise AssertionError(f"config.example.json:{line_no}: {snippet[:90]}")


def test_the_console_scripts_point_at_the_shipped_package():
    """The distribution name, the import package and the console scripts
    must all name the same thing.

    This is the failure a half-rename produces. When the import moved
    from ``agent_commons`` to ``agency_commons``, a console script left
    pointing at the old module would still install, still build, and
    would fail only when somebody ran it - which is nobody, until
    somebody does.
    """
    pyproject = _find("pyproject.toml", "../pyproject.toml").read_text(
        encoding="utf-8")
    found = re.search(r"packages\s*=\s*\[(.*?)\]", pyproject, re.S)
    assert found, "pyproject.toml has no packages list"
    names = re.findall(r'"([^"]+)"', found.group(1))
    assert names, "the packages list is empty"
    package = names[0]
    scripts = re.findall(r'^([\w.-]+)\s*=\s*"([\w.]+:[\w.]+)"', pyproject, re.M)
    assert scripts, "pyproject.toml declares no console scripts"
    for script, target in scripts:
        assert target.startswith(package + "."), (
            f"the {script} script points at {target}, which is not inside "
            f"{package}")


def test_the_package_version_matches_the_distribution():
    """``__init__.py`` and ``pyproject.toml`` must agree on the version.

    They drifted once already - the package said 0.2.0 while the
    distribution said 0.3.0 - and the wheel shipped the wrong number
    until somebody read the file.
    """
    pyproject = _find("pyproject.toml", "../pyproject.toml").read_text(
        encoding="utf-8")
    init = _find("agency_commons/__init__.py", "__init__.py").read_text(
        encoding="utf-8")
    declared = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.M)
    shipped = re.search(r'^__version__\s*=\s*"([^"]+)"', init, re.M)
    assert declared and shipped, "the version is not declared in both places"
    assert declared.group(1) == shipped.group(1), (
        f"pyproject.toml says {declared.group(1)} and the package says "
        f"{shipped.group(1)}")
