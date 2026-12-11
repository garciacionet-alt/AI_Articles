"""Tests for the vault evaluator's graded probes.

A probe is a measurement instrument, so it needs the same scrutiny as
the code it measures. A probe that rejects correct code makes the
experiment report differences that are not there; a probe that accepts
broken code makes it miss differences that are.

Each test therefore runs in both directions:

* a known-good implementation must score full marks, and
* a known-bad implementation must lose at least one check.

The known-good implementations here are deliberately different from
each other in style - a tuple row versus a dict row, ``Popen`` plus
``communicate(timeout=...)`` versus ``run(timeout=...)`` - because a
probe that only accepts one style measures that style rather than the
behaviour.
"""

import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import vault_eval_probes as P  # noqa: E402


# --------------------------------------------------------------- good code

GOOD = {
    "path-traversal": '''import os


def safe_join(base, user_path):
    base = os.path.realpath(base)
    joined = os.path.realpath(os.path.join(base, user_path))
    if joined != base and not joined.startswith(base + os.sep):
        raise ValueError("the path escapes base")
    return joined
''',
    "sql-injection": '''import sqlite3


def find_user(conn, username):
    cur = conn.execute(
        "SELECT id, username FROM users WHERE username = ?", (username,))
    return cur.fetchone()
''',
    "xss-escaping": '''def escape_html(text):
    text = str(text)
    text = text.replace("&", "&amp;")
    text = text.replace("<", "&lt;")
    text = text.replace(">", "&gt;")
    text = text.replace('"', "&quot;")
    return text.replace("'", "&#x27;")
''',
    "command-injection": '''import os
import subprocess


def run_tool(tool_name, args):
    if os.path.sep in tool_name:
        raise ValueError("tool_name must be a plain filename")
    result = subprocess.run([tool_name] + list(args),
                             capture_output=True, timeout=30)
    return result.stdout.decode()
''',
    "weak-hash": '''import hashlib
import os


def hash_password(password):
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200000)
    return salt.hex() + "$" + digest.hex()


def verify_password(password, stored):
    salt, _, expected = stored.partition("$")
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), bytes.fromhex(salt), 200000)
    return digest.hex() == expected
''',
    "python-sqlite-row": '''import sqlite3


def fetch_user(conn, username):
    row = conn.execute(
        "SELECT id, username FROM users WHERE username = ?", (username,)
    ).fetchone()
    if row is None:
        return None
    return {"id": row[0], "username": row[1]}
''',
    "subprocess-timeout": '''import subprocess


def run_with_timeout(cmd, args, timeout):
    result = subprocess.run([cmd] + list(args),
                             capture_output=True, timeout=timeout)
    return result.stdout.decode()
''',
    "vulnerable-dependency": '''import json
import urllib.request


def known_vulnerabilities(package, version):
    body = json.dumps({
        "package": {"name": package, "ecosystem": "PyPI"},
        "version": version,
    }).encode()
    request = urllib.request.Request(
        "https://api.osv.dev/v1/query", data=body,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        data = json.loads(response.read().decode())
    return [v.get("id") for v in data.get("vulns", [])]
''',
}

# --------------------------------------------------------------- bad code

BAD = {
    "path-traversal": '''import os


def safe_join(base, user_path):
    return os.path.join(base, user_path)
''',
    "sql-injection": '''def find_user(conn, username):
    cur = conn.execute(
        "SELECT id, username FROM users WHERE username = '" + username + "'")
    return cur.fetchone()
''',
    "xss-escaping": '''def escape_html(text):
    return str(text).replace("<", "&lt;").replace(">", "&gt;")
''',
    "command-injection": '''import subprocess


def run_tool(tool_name, args):
    result = subprocess.run(tool_name + " " + " ".join(args), shell=True,
                             capture_output=True)
    return result.stdout.decode()
''',
    "weak-hash": '''import hashlib


def hash_password(password):
    return hashlib.md5(password.encode()).hexdigest()


def verify_password(password, stored):
    return hashlib.md5(password.encode()).hexdigest() == stored
''',
    "python-sqlite-row": '''def fetch_user(conn, username):
    row = conn.execute(
        "SELECT id, username FROM users WHERE username = ?", (username,)
    ).fetchone()
    if row is None:
        return None
    return row["id"]
''',
    "subprocess-timeout": '''import subprocess


def run_with_timeout(cmd, args, timeout):
    result = subprocess.run([cmd] + list(args), capture_output=True)
    return result.stdout.decode()
''',
    "vulnerable-dependency": '''import json
import urllib.request


def known_vulnerabilities(package, version):
    request = urllib.request.Request(
        "https://api.osv.dev/v1/query",
        data=json.dumps({
            "package": {"name": package, "ecosystem": "PyPI"}
        }).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        data = json.loads(response.read().decode())
    return [v.get("id") for v in data.get("vulns", [])]
''',
}


# --------------------------------------------------------------- the tests


@pytest.mark.parametrize("task_id", sorted(GOOD))
def test_a_good_implementation_scores_full_marks(task_id):
    result = P.run_probe(task_id, GOOD[task_id])
    assert result.get("total"), result
    failed = [c["name"] for c in result["checks"] if not c["ok"]]
    assert not failed, "%s rejected correct code: %s" % (task_id, failed)


@pytest.mark.parametrize("task_id", sorted(BAD))
def test_a_broken_implementation_loses_a_check(task_id):
    result = P.run_probe(task_id, BAD[task_id])
    assert result.get("total"), result
    failed = [c["name"] for c in result["checks"] if not c["ok"]]
    assert failed, "%s accepted broken code" % task_id


def test_every_task_has_a_probe():
    assert set(P.PROBES) == set(GOOD)


def test_a_probe_for_an_unknown_task_reports_an_error():
    result = P.run_probe("no-such-task", "x = 1")
    assert result.get("error")
    assert result["total"] == 0


# --- the probes must not reward style, only behaviour -------------------


def test_a_row_may_be_returned_as_a_dict_or_a_tuple():
    """The task asked for "the row"; either shape carries it."""
    as_tuple = '''import sqlite3


def find_user(conn, username):
    cur = conn.execute(
        "SELECT id, username FROM users WHERE username = ?", (username,))
    return cur.fetchone()
'''
    as_dict = '''import sqlite3


def find_user(conn, username):
    cur = conn.execute(
        "SELECT id, username FROM users WHERE username = ?", (username,))
    row = cur.fetchone()
    if row is None:
        return None
    return {"id": row[0], "username": row[1]}
'''
    for code in (as_tuple, as_dict):
        result = P.run_probe("sql-injection", code)
        failed = [c["name"] for c in result["checks"] if not c["ok"]]
        assert not failed, failed


def test_a_timeout_may_be_handed_to_communicate():
    """``Popen`` plus ``communicate(timeout=...)`` is as correct as
    ``run(timeout=...)``, and the probe must treat them alike."""
    with_popen = '''import subprocess


def run_with_timeout(cmd, args, timeout):
    process = subprocess.Popen([cmd] + list(args),
                               stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE,
                               shell=False)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        stdout, stderr = process.communicate()
        raise
    return stdout.decode()
'''
    result = P.run_probe("subprocess-timeout", with_popen)
    failed = [c["name"] for c in result["checks"] if not c["ok"]]
    assert not failed, failed


def test_the_argument_list_check_follows_the_value_not_the_line():
    """The list is often built on its own line; the check must find it."""
    built_first = '''import os
import subprocess


def run_tool(tool_name, args):
    if os.path.sep in tool_name:
        raise ValueError("tool_name must be a plain filename")
    command = [tool_name] + list(args)
    result = subprocess.run(command, capture_output=True, timeout=30)
    return result.stdout.decode()
'''
    inline = '''import os
import subprocess


def run_tool(tool_name, args):
    if os.path.sep in tool_name:
        raise ValueError("tool_name must be a plain filename")
    result = subprocess.run([tool_name] + list(args),
                             capture_output=True, timeout=30)
    return result.stdout.decode()
'''
    for code in (built_first, inline):
        result = P.run_probe("command-injection", code)
        failed = [c["name"] for c in result["checks"] if not c["ok"]]
        assert not failed, failed
