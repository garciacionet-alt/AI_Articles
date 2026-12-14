#!/usr/bin/env python3
"""The old names must not survive where a person can read them.

This file has been rewritten twice, and each rewrite was found by a
different failure.

**TiinyMesh → Agency Commons** was missed in seven user-visible strings
in the package's hand-written CLI, because that file exists only in the
package tree and the code sweep walked the flat tree.

**Agency Commons → Uncommon Agency** was missed in the same file again,
and in the module name ``tiiny_mesh_doctor.py`` - which carried the
retired product word "mesh" inside a name that was allowed to survive
because "Tiiny" is the hardware vendor. So the guard now watches for
the old names in *every* spelling, and the hardware's name is allowed to
survive only when it stands alone.

A third lesson, learned when the rename sweep rewrote this file's own
search pattern: a guard that lists the old names in its source has to
be excluded from its own sweep, or it ends up hunting for the new name.

So the rule is: **the product's names are gone; the hardware's name
stays; the router is a separate product.** Each place a survivor is
allowed carries a reason, so a new survivor has to be argued for rather
than slipped in.

What is deliberately still there:

* ``tiiny-mesh-router``, ``TiinyMeshRouter``, ``tiiny_mesh_router`` —
  the router plugin is a separate Hermes product with its own blast
  radius, and this rename does not include it.
* ``tiiny-mesh-eviction-token-2026-12-04`` — a dated salt that makes an
  eviction token unguessable. It is not branding, and changing it would
  invalidate every outstanding plan token.
* ``TIINY_MESH_`` — the environment variables keep their names; they
  gained ``UNCOMMON_AGENCY_*`` aliases and the old names still work.
* ``Tiiny`` on its own — it is the hardware vendor. "A Tiiny box", "Tiiny
  NPU", "Tiiny API key", "Tiiny appliance" all stay.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

#: Substrings that are allowed to survive, each with why.
ALLOWED = (
    "tiiny-mesh-router",     # the separate router plugin
    "TiinyMeshRouter",       # the same plugin, spelled out
    "tiiny_mesh_router",     # the same plugin, as a package
    "tiiny-mesh-eviction",   # the dated eviction-token salt
    "TIINY_MESH_",           # the environment variables, aliased not renamed
)

#: Every spelling of every name the product has had. Built from parts so
#: that a future rewrite of this file cannot sweep its own pattern.
_OLD_WORDS = (
    "Tiiny" + "Mesh",
    "tiiny" + "Mesh",
    "tiiny" + "_mesh",
    "tiiny" + "-mesh",
    "Agency" + " Commons",
    "agency" + "-commons",
    "agency" + "_commons",
    "agency" + "Commons",
)
OLD_NAME = re.compile("|".join(_OLD_WORDS))

#: The name the product has now. It must be present, not merely allowed.
NEW_NAME = "Uncommon Agency"


def _find(*candidates: str) -> Path:
    """The first of these that exists.

    The guard runs in three layouts, and it cannot assume where its own
    files are:

    - the flat tree, where the package sits in a subdirectory;
    - the package mirror, where the package IS the directory;
    - and the PUBLISHED SOURCE TREE, which is a third shape: the flat
      tree's modules sit side by side, and the three package-only files
      - ``__init__.py``, ``__main__.py`` and ``cli.py`` - live one
      directory up, in the package tree beside it.

    The third layout is the one a reader meets: they clone the
    repository and run the tests in ``uncommon-agency/src``. Without
    this, the guard fails in the reader's hands while passing in the
    author's, which is the wrong way round.
    """
    tried = []
    for candidate in candidates:
        tried.append(candidate)
        path = HERE / candidate
        if path.exists():
            return path
    # The published source tree: the package-only files are one level up.
    for candidate in candidates:
        if not candidate.startswith("uncommon_agency/"):
            continue
        sibling = "../" + candidate
        tried.append(sibling)
        path = HERE / sibling
        if path.exists():
            return path
    raise AssertionError(f"none of these exist: {tried}")


def _pyproject() -> "Path | None":
    """The pyproject.toml, if this layout has one.

    It does not always. A reader who has installed the package has the
    distribution's METADATA, not the file that produced it - and a guard
    that insists on the file fails in the reader's hands while passing
    in the author's, which is the wrong way round.

    So the file is optional, and the installed metadata is used when
    there is no file.
    """
    for candidate in ("pyproject.toml", "../pyproject.toml"):
        path = HERE / candidate
        if path.exists():
            return path
    return None


def _installed_metadata():
    """The installed distribution's metadata, when there is one.

    ``importlib.metadata`` reads what the reader actually installed -
    the name, the version and the console scripts the package installed
    - which is the thing the guard is actually about. In the author's
    checkout there is no installed distribution, and the pyproject is
    the same information.
    """
    try:
        from importlib import metadata
    except ImportError:
        return None
    try:
        return metadata.distribution("uncommon-agency")
    except Exception:
        return None


def _hardware_only(snippet: str) -> bool:
    """True when the only old name in the line is the hardware's.

    "Tiiny" standing alone is the vendor. "TiinyMesh" is not, and
    neither is "tiiny_mesh" - that is the retired product word inside
    a name.
    """
    without_hardware = re.sub(r"(?<![A-Za-z_])Tiiny(?![A-Za-z_])", "HW", snippet)
    return not OLD_NAME.search(without_hardware)


def _check(text: str, where: str) -> None:
    """Raise if an old name appears where a reader would see it."""
    for match in OLD_NAME.finditer(text):
        line = text[: match.start()].count("\n") + 1
        snippet = text.splitlines()[line - 1].strip()
        if any(allowed in snippet for allowed in ALLOWED):
            continue
        if _hardware_only(snippet):
            continue
        raise AssertionError(f"{where}:{line} still says the old name: {snippet[:90]}")


def test_the_package_cli_does_not_print_the_old_name():
    """Every string the CLI prints is the new name."""
    cli = _find("uncommon_agency/cli.py", "cli.py")
    _check(cli.read_text(encoding="utf-8"), "cli.py")


def test_the_distribution_metadata_is_the_new_name():
    """name, console scripts and the published homepage all moved."""
    installed = _installed_metadata()
    if installed is not None:
        # The reader's own installation: the name it reports, and the
        # homepage and source it ships.
        lines = [str(installed.metadata.get("Name", "")),
                 str(installed.metadata.get("Home-page", "")),
                 str(installed.metadata.get("Project-URL", ""))]
        for stripped in lines:
            if any(allowed in stripped for allowed in ALLOWED):
                continue
            if OLD_NAME.search(stripped):
                raise AssertionError(
                    f"the installed distribution still says the old name: {stripped[:90]}")
        return

    pyproject = _pyproject()
    assert pyproject is not None, (
        "neither a pyproject.toml nor an installed distribution is "
        "available, so there is nothing to check")
    for line in pyproject.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not (stripped.startswith("name =")
                or stripped.startswith("Homepage =")
                or stripped.startswith("Source =")
                or (stripped.startswith('"') and "=" not in stripped
                    and stripped.endswith('"'))):
            continue
        if any(allowed in stripped for allowed in ALLOWED):
            continue
        if OLD_NAME.search(stripped):
            raise AssertionError(f"pyproject.toml still says the old name: {stripped[:90]}")


def test_the_package_docstring_is_the_new_name():
    init = _find("uncommon_agency/__init__.py", "__init__.py")
    _check(init.read_text(encoding="utf-8"), "__init__.py")


def test_the_control_panel_is_titled_with_the_new_name():
    """The <title>, the <h1> and the header comment."""
    index = _find("ui/index.html")
    text = index.read_text(encoding="utf-8")
    for pattern in (r"<title>.*?</title>", r"<h1>.*?</h1>"):
        for match in re.finditer(pattern, text, re.S):
            snippet = match.group(0)
            if any(allowed in snippet for allowed in ALLOWED):
                continue
            if OLD_NAME.search(snippet):
                raise AssertionError(f"ui/index.html still says the old name: {snippet[:90]}")
    if NEW_NAME not in text:
        raise AssertionError("ui/index.html does not carry the product's name at all")


#: Files whose job is to SEARCH for the old names, so they have to name
#: them to do it. This file is the first; the skill contract test is the
#: second, and it carries the same list for the same reason. Exempting a
#: file by name is deliberate: the exemption is a statement about what the
#: file IS, not a pattern that could be gamed by adding a string.
GUARD_FILES = (Path(__file__).name, "test_skill_contract.py")


def test_the_flat_tree_has_no_old_name_in_its_own_strings():
    """Docstrings and user-visible literals in the flat tree's modules."""
    for path in sorted(HERE.glob("*.py")):
        if path.name in GUARD_FILES:
            # This file names the old names in order to look for them.
            continue
        _check(path.read_text(encoding="utf-8"), path.name)


def test_the_example_config_is_the_new_name():
    _check(_find("config.example.json").read_text(encoding="utf-8"),
           "config.example.json")


def test_the_console_scripts_point_at_the_shipped_package():
    """The distribution name, the import package and the console scripts
    must all name the same thing.

    This is the failure a half-rename produces. When the import moved
    from ``agent_commons`` to ``agency_commons`` and again to
    ``uncommon_agency``, a console script left pointing at the old
    module would still install, still build, and would fail only when
    somebody ran it - which is nobody, until somebody does.
    """
    installed = _installed_metadata()
    if installed is not None:
        # The console scripts the reader actually got.
        package = "uncommon_agency"
        for entry_point in installed.entry_points:
            if entry_point.group != "console_scripts":
                continue
            assert entry_point.value.startswith(package + "."), (
                f"the {entry_point.name} script points at {entry_point.value}, "
                f"which is not inside {package}")
        return

    pyproject = _pyproject()
    assert pyproject is not None, (
        "neither a pyproject.toml nor an installed distribution is "
        "available, so there is nothing to check")
    pyproject = pyproject.read_text(encoding="utf-8")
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
    init = _find("uncommon_agency/__init__.py", "__init__.py").read_text(
        encoding="utf-8")
    shipped = re.search(r'^__version__\s*=\s*"([^"]+)"', init, re.M)
    assert shipped, "the package does not declare a version"

    installed = _installed_metadata()
    if installed is not None:
        # The version the reader's installer recorded, against the one
        # the package says.
        declared = installed.version
        assert declared == shipped.group(1), (
            f"the installed distribution says {declared} and the package "
            f"says {shipped.group(1)}")
        return

    pyproject = _pyproject()
    assert pyproject is not None, (
        "neither a pyproject.toml nor an installed distribution is "
        "available, so there is nothing to check")
    pyproject = pyproject.read_text(encoding="utf-8")
    declared = re.search(r'^version\s*=\s*"([^"]+)"', pyproject, re.M)
    assert declared and shipped, "the version is not declared in both places"
    assert declared.group(1) == shipped.group(1), (
        f"pyproject.toml says {declared.group(1)} and the package says "
        f"{shipped.group(1)}")
