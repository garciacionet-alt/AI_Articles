#!/usr/bin/env python3
"""Acceptance tests for the INSTALLED command - the layout a reader gets.

Every other suite here runs in the tree. This one exists because the tree is
not what a reader gets: a reader installs a wheel, and in that wheel the
imports are relative, the package directory is on ``sys.path`` in a way the
tree's is not, and ``cli.py`` ships as-is. The claim this file defends is
"it works for a reader who installed it", so **when these tests run from an
installed package they drive the console script the wheel installed** - the
command by name - and fail loudly if that script is not there.

In the source tree the same assertions run through ``-m``, because there is
no console script in a tree; the assertions are identical, only the entry
point differs. What the installed run adds is the proof that packaging did
not break the command.

Nothing here touches a live estate. Every child gets a scratch
``HERMES_HOME``, so the mesh config, the vault registry, the agent store and
the ledger all resolve inside a temporary directory.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import sysconfig
from pathlib import Path

import pytest

#: The two strings an earlier version of the pick list invented. They are
#: assembled from parts on purpose: this file ships INSIDE the package it
#: greps, so a literal here would make the check find the very thing it is
#: looking for. The check is about the bytes a reader installs, and this
#: file is one of them.
INVENTED = tuple("".join(parts) for parts in (
    ("/var/lib/", "tiiny/models"),
    ("tiinyctl models ", "remove"),
))

#: A model id that is a plausible appliance model, and a hostile one.
MODEL = "Qwen/Qwen3.6-35B-A3B"

#: What the registry answers for a key it does not know.
UNKNOWN_KEY = {"agent": "", "scopes": []}

_VERIFY_KEY = (
    "import json, sys; "
    "from uncommon_agency import agent_registry; "
    "sys.stdout.write(json.dumps(agent_registry.verify(sys.argv[1])))"
)


# ------------------------------------------------------------- the layout


def _package_root() -> Path:
    """The directory that holds the ``uncommon_agency`` package.

    The layouts nest it differently - in the flat tree the package sits
    beside this file, in the mirror it is this file's own directory, and
    installed it is this file's parent - so the directory that actually
    contains the package is the one everything is run from.
    """
    here = Path(__file__).resolve().parent
    for candidate in (here, *here.parents):
        if (candidate / "uncommon_agency" / "__init__.py").exists():
            return candidate
    return here


def _installed() -> bool:
    """True when this file is running from an INSTALLED package.

    The mirror inside the tree and the installed copy hold the same files;
    only the installed one is what a reader gets, and only there does the
    console script exist. A file in the flat tree is never installed, and a
    file in the mirror is only installed when it sits under this
    interpreter's site-packages.
    """
    here = Path(__file__).resolve().parent
    if not (here / "__init__.py").exists():
        return False                       # the flat source tree
    paths = sysconfig.get_paths()
    for key in ("purelib", "platlib"):
        root = paths.get(key)
        if root and Path(root).resolve() in here.parents:
            return True
    return False


def _console_script() -> Path | None:
    """The ``uncommon-agency`` script this interpreter's environment owns.

    ``sys.executable`` is deliberately NOT resolved: in a virtual
    environment it is a symlink to the system interpreter, and resolving it
    would look for the script in the system bin instead of the environment's.
    """
    for candidate in (Path(sys.executable).parent / "uncommon-agency",
                      Path(sys.prefix) / "bin" / "uncommon-agency"):
        if candidate.exists():
            return candidate
    return None


def _command() -> list:
    """The command an operator runs, by name."""
    if not _installed():
        return [sys.executable, "-m", "uncommon_agency.cli"]
    script = _console_script()
    if script is None:
        pytest.fail(
            "this suite is running from an installed package, but no "
            "`uncommon-agency` console script was found next to "
            f"{sys.executable} or in {Path(sys.prefix) / 'bin'}. The claim "
            "under test is that a reader who installed the wheel gets the "
            "command by name, so run this suite with the interpreter that "
            "installed the wheel.")
    return [str(script)]


def _env(home) -> dict:
    """A child environment that cannot reach the live estate.

    ``PYTHONPATH`` is dropped because this machine's shell sometimes carries
    one pointing at a Python 3.14 environment that 3.9 cannot parse - an
    environment quirk, not the code's business.
    """
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["HERMES_HOME"] = str(home)
    return env


def _run(home, *args, timeout=120):
    """Run the command the way an operator does."""
    return subprocess.run([*_command(), *args], text=True, capture_output=True,
                          cwd=str(_package_root()), env=_env(home),
                          timeout=timeout)


def _python(code, *args, home=None, timeout=120):
    """Run a snippet with the same interpreter and package the command uses."""
    env = _env(home) if home is not None else {
        k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    return subprocess.run([sys.executable, "-c", code, *args], text=True,
                          capture_output=True, cwd=str(_package_root()),
                          env=env, timeout=timeout)


def _imported_package_dir() -> Path:
    """Where the package the command imports actually lives.

    Asked of a child rather than assumed: the answer is the bytes the
    command ran, which is the whole point of this file.
    """
    proc = _python("import uncommon_agency, sys; "
                   "sys.stdout.write(uncommon_agency.__file__)")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    return Path(proc.stdout.strip()).resolve().parent


def _key_from(stdout: str) -> str:
    """The key the command printed - the one time it is ever shown."""
    for line in stdout.splitlines():
        if line.strip().startswith("key:"):
            return line.split("key:", 1)[1].strip()
    raise AssertionError(f"no key was printed:\n{stdout}")


@pytest.fixture()
def home(tmp_path):
    """A scratch Hermes home for the command, and for the assertions."""
    scratch = tmp_path / "home"
    scratch.mkdir()
    return scratch


# -------------------------------------------------------------- the command


def test_the_command_answers_by_name(home):
    """The wheel installs a command, and it is reachable by that name.

    ``--help`` has to answer without starting the gateway: a console script
    pointed straight at the server would answer ``--help`` by trying to
    bind a port.
    """
    proc = _run(home, "--help")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "uninstall" in proc.stdout
    assert "agent" in proc.stdout
    assert "uncommon-agency" in proc.stdout


def test_the_refusal_reaches_the_operator(home):
    """An unscoped request is refused through the command, not only in plan().

    The refusal is the safety property, so it has to survive packaging: an
    operator who cannot name what goes has not decided what goes.
    """
    proc = _run(home, "uninstall")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "REFUSED" in proc.stdout
    assert "explicit scope" in proc.stdout


def test_the_pick_list_prints_the_honest_row(home):
    """No invented path, and a command traceable to the vendor's own docs.

    The mesh records no path for downloaded weights and an
    appliance-internal path is not a supported surface, so the row prints
    none. What it prints is Tiiny's documented ``tiiny rm``, carried with
    its provenance - documented, not mesh-verified - and never executed.
    """
    proc = _run(home, "uninstall", "--model", MODEL)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = proc.stdout

    assert "PICK LIST" in out
    assert "weights : not recorded" in out
    assert f"do this : tiiny rm {MODEL}" in out
    assert "Tiiny public CLI reference" in out
    assert "not executed by Uncommon Agency" in out
    # The multi-box guard: the appliance CLI acts on its CONNECTED device,
    # so the row requires the connection to be checked before the removal.
    assert "tiiny status" in out
    assert "CONNECTED device" in out
    # With no appliance in scope, the row says the operator must identify
    # the box rather than guessing one.
    assert "identify the box first" in out
    # And nothing was invented.
    for needle in INVENTED:
        assert needle not in out
    assert "dry run" in out


def test_the_pick_list_is_one_row_per_model_per_box(home):
    """Two boxes means two rows, each naming only its own appliance.

    A row naming two appliances would tell an operator to be connected to
    both at once, which cannot be done - and an instruction that cannot be
    followed is how the multi-box guard gets defeated.
    """
    proc = _run(home, "uninstall", "--model", MODEL,
                "--box", "box-a", "--box", "box-b", "--corpus", "scratch")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = proc.stdout

    assert out.count(f"do this : tiiny rm {MODEL}") == 2
    assert out.count("on      : box-a") == 1
    assert out.count("on      : box-b") == 1
    for needle in INVENTED:
        assert needle not in out


def test_the_invention_did_not_survive_packaging():
    """The check that the invented path and command are not in the bytes.

    This reads every text file in the package the command actually imports -
    not the source tree - so a stale mirror or a packaging step that
    carried an old copy forward is caught here.
    """
    package = _imported_package_dir()
    scanned = 0
    offenders = []
    for path in sorted(package.rglob("*")):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        scanned += 1
        for needle in INVENTED:
            if needle in text:
                offenders.append(f"{needle!r} in {path.relative_to(package)}")
    assert scanned, f"no text files found in {package}"
    assert offenders == [], (
        f"the invented strings survived into {package}: {offenders}")


# ------------------------------------------------------------- the registry


def test_issue_and_revoke_work_from_the_command(home):
    """A key can be issued and taken back, into a store that is not live.

    The store follows ``HERMES_HOME``, so the command writes inside the
    scratch home here; a key issued into a live registry by a test would be
    a real credential nobody meant to create.
    """
    issued = _run(home, "agent", "issue", "coder-1", "--scope", "route")
    assert issued.returncode == 0, issued.stdout + issued.stderr
    key = _key_from(issued.stdout)

    store = home / "agent-commons" / "agent_keys.json"
    assert store.exists(), f"no store under the scratch home: {home}"
    raw = store.read_text(encoding="utf-8")
    assert key not in raw, "the key itself must never be stored"

    known = _python(_VERIFY_KEY, key, home=home)
    assert known.returncode == 0, known.stdout + known.stderr
    # A registry entry carries metadata now - what the agent IS, in the
    # operator's terms (a cron job's id and name). It is empty for an
    # agent that is not a job.
    assert json.loads(known.stdout) == {"agent": "coder-1", "scopes": ["route"],
                                        "metadata": {}}

    revoked = _run(home, "agent", "revoke", "coder-1")
    assert revoked.returncode == 0, revoked.stdout + revoked.stderr

    after = _python(_VERIFY_KEY, key, home=home)
    assert after.returncode == 0, after.stdout + after.stderr
    assert json.loads(after.stdout) == UNKNOWN_KEY


def test_a_caller_asking_for_nothing_gets_nothing(home):
    """No scope named means no key issued - not a key with everything.

    The registry's own command line defaults to every scope when none is
    named. This one refuses instead, because a default that grants
    everything is a default nobody notices.
    """
    proc = _run(home, "agent", "issue", "coder-1")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "no scopes" in proc.stdout
    assert not (home / "agent-commons" / "agent_keys.json").exists()
