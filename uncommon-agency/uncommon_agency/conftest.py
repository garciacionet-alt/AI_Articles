"""Keep pytest out of the files that are scripts, without importing them.

Several files here are not pytest modules. They run their checks at import
time, print a report and call sys.exit(), so pytest's import of them
raises SystemExit and the whole run dies with an INTERNALERROR before a
single test is collected.

They still work as scripts - "python3 test_amc.py" is the way they are
meant to be run - so they are excluded from collection rather than
rewritten.

The list is worked out by reading each file's syntax, not by importing
it: a file that defines no test function is a script. A file that is
converted into a real test later is picked up automatically, with no
list to keep in step.

Files that already held real tests but also ran a driver at import time
(test_amc.py and friends) had that driver put under an
"if __name__ == '__main__':" guard, so their tests now run under pytest
and the script still works when run directly.
"""

import ast
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _defines_a_test(path):
    """True when the file defines a test function or a Test class.

    Parsed, never imported: importing would run the script.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return False
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test"):
                return True
        elif isinstance(node, ast.ClassDef):
            if node.name.startswith("Test"):
                return True
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name.startswith("test"):
                    return True
    return False


collect_ignore = [
    p.name
    for p in sorted(HERE.glob("test_*.py"))
    if not _defines_a_test(p)
]


import pytest


@pytest.fixture(autouse=True)
def _isolate_mesh_env(tmp_path_factory, monkeypatch):
    """Point the mesh at an empty credential file for the whole suite.

    The mesh reads ~/.hermes/.env when it loads a config, so a test that
    loads one puts the machine's real keys into the environment of the
    test process - and into the environment of whatever else runs in the
    same session. A suite that reads the operator's keys is a suite that
    can fail because of the operator's shell, and can leave the operator's
    secrets lying around afterwards.
    """
    empty = tmp_path_factory.mktemp("mesh-env") / ".env"
    empty.write_text("")
    monkeypatch.setenv("TIINY_MESH_ENV", str(empty))
