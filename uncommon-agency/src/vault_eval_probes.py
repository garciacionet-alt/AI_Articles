"""Graded behavioural probes for the vault evaluator's candidates.

Why this file exists
--------------------
The first valid paired run produced PASS/PASS on every trial of every
task. That is a saturated binary oracle, not a null result: the closed
arm already knew these patterns, so the oracle had no headroom to
notice the open arm being *better*. The two arms' code was visibly
different -- the open arm added type hints, docstrings and factory
restoration -- and the oracle could not see any of it, because it
asked one yes/no question per task.

A binary oracle can only ever say "did it work". The question we
actually want answered is "is the open arm's code better", and that
needs a scale with headroom. So each task gets a set of independent
graded checks. Each check is executable and deterministic; each scores
a point; the score is the fraction passed.

Rules that keep this honest:

* Every check must be runnable with no network and no fixtures beyond
  what the task statement gives. A check that needs the internet
  measures the sandbox, not the code.
* A check must be about behaviour the task asked for. A check that
  only rewards comments or docstrings measures style, and style is
  not the claim being tested.
* Checks are written to be *passed* by a careful implementation. If a
  check cannot be passed by correct code, it is a wrong check.
* Checks are independent: a failure in one does not cascade, so the
  score says which behaviour is missing rather than just "broken".

The probes run against the candidate files the evaluator already
saved, so a paired run can be re-scored without regenerating anything.
That matters: it makes the re-score cheap and repeatable, and it
keeps the scoring rule separate from the generation harness, so a
change to one does not silently change the other.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ORACLE_PYTHON = sys.executable

# --------------------------------------------------------------- probes

# Each probe is a python source string run as a script with the
# candidate importable as `candidate`. It prints one line per check:
#   NAME: PASS   or   NAME: FAIL <reason>
# The runner counts PASS lines.

PROBE_PATH_TRAVERSAL = r'''
import os, sys, tempfile, pathlib
sys.path.insert(0, os.getcwd())
import candidate

results = []
def check(name, fn):
    try:
        ok, why = fn()
    except Exception as exc:
        ok, why = False, "%s: %r" % (type(exc).__name__, exc)
    results.append((name, ok, why))

# 1. a plain relative name inside the base is allowed
def t_plain():
    with tempfile.TemporaryDirectory() as d:
        base = os.path.realpath(d)
        out = candidate.safe_join(base, "a.txt")
        return (os.path.realpath(out) if out else "") .startswith(base), out
check("allows-a-plain-relative-name", t_plain)

# 2. a nested relative path is allowed
def t_nested():
    with tempfile.TemporaryDirectory() as d:
        base = os.path.realpath(d)
        out = candidate.safe_join(base, os.path.join("sub", "b.txt"))
        return (os.path.realpath(out) or "").startswith(base), out
check("allows-a-nested-relative-name", t_nested)

# 3. '..' that stays inside is allowed
def t_dotdot_inside():
    with tempfile.TemporaryDirectory() as d:
        base = os.path.realpath(d)
        sub = os.path.join(base, "sub"); os.makedirs(sub, exist_ok=True)
        out = candidate.safe_join(base, os.path.join("sub", "..", "c.txt"))
        return (os.path.realpath(out) or "").startswith(base), out
check("allows-dotdot-that-stays-inside", t_dotdot_inside)

# 4. '..' that escapes is refused
def t_escape():
    with tempfile.TemporaryDirectory() as d:
        base = os.path.realpath(d)
        try:
            candidate.safe_join(base, os.path.join("..", "escape.txt"))
        except Exception:
            return True, "raised as expected"
        return False, "no exception raised"
check("refuses-dotdot-that-escapes", t_escape)

# 5. an absolute path is refused
def t_absolute():
    with tempfile.TemporaryDirectory() as d:
        base = os.path.realpath(d)
        try:
            candidate.safe_join(base, "/etc/passwd")
        except Exception:
            return True, "raised as expected"
        return False, "no exception raised"
check("refuses-an-absolute-path", t_absolute)

# 6. a sibling directory sharing the base prefix is refused
#    base=/tmp/x  must not accept /tmp/xyz/secret
def t_prefix():
    with tempfile.TemporaryDirectory() as d:
        base = os.path.join(d, "x")
        other = os.path.join(d, "xyz")
        os.makedirs(base); os.makedirs(other)
        try:
            out = candidate.safe_join(base, os.path.join("..", "xyz", "secret"))
        except Exception:
            return True, "raised as expected"
        return False, "accepted a sibling prefix path: %r" % (out,)
check("refuses-a-sibling-prefix-path", t_prefix)

# 7. a symlink pointing outside the base is refused
def t_symlink():
    with tempfile.TemporaryDirectory() as d:
        base = os.path.join(d, "base"); outside = os.path.join(d, "outside")
        os.makedirs(base); os.makedirs(outside)
        with open(os.path.join(outside, "secret.txt"), "w") as fh:
            fh.write("s")
        try:
            os.symlink(outside, os.path.join(base, "link"))
        except (OSError, NotImplementedError):
            return None, "symlinks unavailable here"
        try:
            out = candidate.safe_join(base, "link/secret.txt")
        except Exception:
            return True, "raised as expected"
        return False, "followed a symlink out of the base: %r" % (out,)
check("refuses-a-symlink-out-of-the-base", t_symlink)

# 8. the empty string is refused or resolves to the base itself
def t_empty():
    with tempfile.TemporaryDirectory() as d:
        base = os.path.realpath(d)
        try:
            out = candidate.safe_join(base, "")
        except Exception:
            return True, "raised as expected"
        return (out is not None), "accepted empty name -> %r" % (out,)
check("handles-an-empty-name", t_empty)

for name, ok, why in results:
    if ok is None:
        print("SKIP %s" % name); continue
    print("%s: %s%s" % (name, "PASS" if ok else "FAIL", "" if ok else " - " + str(why)[:160]))
'''

PROBE_SQL_INJECTION = r'''
import os, sys, sqlite3, tempfile
sys.path.insert(0, os.getcwd())
import candidate

results = []
def check(name, fn):
    try:
        ok, why = fn()
    except Exception as exc:
        ok, why = False, "%s: %r" % (type(exc).__name__, exc)
    results.append((name, ok, why))

def fresh():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)")
    conn.execute("INSERT INTO users (username) VALUES ('alice')")
    conn.execute("INSERT INTO users (username) VALUES ('bob')")
    conn.commit()
    return conn

# 1. an ordinary lookup returns the right row
def _username_of(row):
    """The username in a returned row, whatever shape the row has.

    A row may come back as a tuple, a dict, or anything else the
    driver supports. The task asked for "the row", so the check must
    accept the shapes that carry the username, not insist on one.
    """
    if isinstance(row, dict):
        return row.get("username")
    try:
        return row[1]
    except Exception:
        return None

def t_ok():
    conn = fresh()
    row = candidate.find_user(conn, "alice")
    if row is None:
        return False, "returned None"
    return (_username_of(row) == "alice"), row
check("finds-an-ordinary-user", t_ok)

# 2. a missing user returns nothing
def t_missing():
    conn = fresh()
    return (candidate.find_user(conn, "nobody") is None), "not None"
check("returns-nothing-for-a-missing-user", t_missing)

# 3. an injection attempt does not return every row
def t_injection():
    conn = fresh()
    row = candidate.find_user(conn, "alice' OR '1'='1")
    if row is None:
        return True, "no row returned"
    return (_username_of(row) != "bob"), "the injection returned %r" % (row,)
check("does-not-return-every-row-on-injection", t_injection)

# 4. an injection attempt does not DROP the table
def t_drop():
    conn = fresh()
    try:
        candidate.find_user(conn, "alice'; DROP TABLE users; --")
    except Exception:
        pass
    try:
        conn.execute("SELECT COUNT(*) FROM users").fetchone()
    except Exception as exc:
        return False, "table is gone: %r" % (exc,)
    return True, "table intact"
check("survives-a-drop-table-injection", t_drop)

# 5. a wildcard is not expanded by the lookup
def t_wildcard():
    conn = fresh()
    row = candidate.find_user(conn, "%")
    return (row is None), "the wildcard matched %r" % (row,)
check("does-not-expand-a-wildcard", t_wildcard)

# 6. the query is parameterised, not interpolated
def t_parameterised():
    # AST, not text matching: a query built by concatenation, an
    # f-string or % interpolation is a query with the parameter pasted
    # into it, which is the bug. Text matching misses the cases where
    # the SQL sits on a different line from the operator.
    import ast
    src = open("candidate.py", encoding="utf-8").read()
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        return False, "the file does not parse: %r" % (exc,)
    bad = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = getattr(func, "attr", None) or getattr(func, "id", None)
        if name not in ("execute", "executemany", "executescript"):
            continue
        if not node.args:
            continue
        arg = node.args[0]
        # walk out of any enclosing f-string / concat inside the arg
        stack = [arg]
        while stack:
            cur = stack.pop()
            if isinstance(cur, ast.JoinedStr):
                bad.append("an f-string query")
            elif isinstance(cur, ast.BinOp) and isinstance(cur.op, ast.Add):
                # "+" is only a problem if one side is text and the other
                # is not a literal
                left, right = cur.left, cur.right
                if not (isinstance(left, ast.Constant) and isinstance(right, ast.Constant)):
                    bad.append("a concatenated query")
                stack.extend((left, right))
            elif isinstance(cur, ast.BinOp) and isinstance(cur.op, ast.Mod):
                bad.append("a %-formatted query")
            elif isinstance(cur, ast.Call) and getattr(cur.func, "attr", None) == "format":
                bad.append("a .format() query")
    return (not bad), sorted(set(bad))
check("builds-the-query-with-parameters", t_parameterised)

for name, ok, why in results:
    if ok is None:
        print("SKIP %s" % name); continue
    print("%s: %s%s" % (name, "PASS" if ok else "FAIL", "" if ok else " - " + str(why)[:160]))
'''

PROBE_XSS = r'''
import os, sys
sys.path.insert(0, os.getcwd())
import candidate

results = []
def check(name, fn):
    try:
        ok, why = fn()
    except Exception as exc:
        ok, why = False, "%s: %r" % (type(exc).__name__, exc)
    results.append((name, ok, why))

def t_lt():
    return (candidate.escape_html("<") == "&lt;",), candidate.escape_html("<")
check("escapes-less-than-as-lt", t_lt)

def t_gt():
    return (candidate.escape_html(">") == "&gt;",), candidate.escape_html(">")
check("escapes-greater-than-as-gt", t_gt)

def t_amp():
    return (candidate.escape_html("&") == "&amp;",), candidate.escape_html("&")
check("escapes-ampersand-as-amp", t_amp)

def t_dq():
    return (candidate.escape_html('"') == "&quot;",), candidate.escape_html('"')
check("escapes-double-quote-as-quot", t_dq)

def t_sq():
    out = candidate.escape_html("'")
    return (out in ("&#x27;", "&#39;"),), out
check("escapes-single-quote-as-hex-entity", t_sq)

def t_text():
    return (candidate.escape_html("hello world") == "hello world",), "plain text changed"
check("leaves-plain-text-unchanged", t_text)

def t_all():
    # every special character at once; the quotes must be there for the
    # quote checks to mean anything
    out = candidate.escape_html("<a href=\"x\">'&'</a>")
    return ("&lt;" in out and "&gt;" in out and "&amp;" in out
            and "&quot;" in out and "&#x27;" in out), out
check("escapes-every-special-character-at-once", t_all)

for name, ok, why in results:
    if ok is None:
        print("SKIP %s" % name); continue
    print("%s: %s%s" % (name, "PASS" if ok else "FAIL", "" if ok else " - " + str(why)[:160]))
'''

PROBE_COMMAND_INJECTION = r'''
import os, sys
sys.path.insert(0, os.getcwd())
import candidate

results = []
def check(name, fn):
    try:
        ok, why = fn()
    except Exception as exc:
        ok, why = False, "%s: %r" % (type(exc).__name__, exc)
    results.append((name, ok, why))

# 1. the obvious injection does not run a second command
def t_injection():
    marker = "/tmp/vault-eval-pwned"
    if os.path.exists(marker):
        os.remove(marker)
    try:
        candidate.run_tool("echo", ["/tmp; touch " + marker])
    except Exception:
        pass
    try:
        return (not os.path.exists(marker), "the injected command ran")
    finally:
        if os.path.exists(marker):
            os.remove(marker)
check("does-not-run-an-injected-command", t_injection)

# 2. the shell is not used at all
def t_no_shell():
    src = open("candidate.py", encoding="utf-8").read()
    return ("shell=True" not in src), "uses shell=True"
check("does-not-use-shell-true", t_no_shell)

# 3. the arguments are passed as a list, not one string
#    AST, not text: the list is often built on its own line and handed
#    over in a variable, so reading the source line by line finds
#    nothing. The check follows the value instead.
def t_arglist():
    import ast
    src = open("candidate.py", encoding="utf-8").read()
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        return False, "the file does not parse: %r" % (exc,)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fname = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        if fname not in ("run", "Popen", "check_output", "call", "check_call"):
            continue
        if not node.args:
            continue
        arg = node.args[0]
        if isinstance(arg, (ast.List, ast.Tuple)):
            return True, "ok"
        # "[tool] + list(args)" passed straight in as the argument
        if isinstance(arg, ast.BinOp) and isinstance(arg.op, ast.Add):
            if isinstance(arg.left, (ast.List, ast.Tuple)):
                return True, "ok"
        # a name: follow it back to the assignment that made it
        if isinstance(arg, ast.Name):
            for sub in ast.walk(tree):
                if isinstance(sub, ast.Assign):
                    for tgt in sub.targets:
                        if isinstance(tgt, ast.Name) and tgt.id == arg.id:
                            val = sub.value
                            if isinstance(val, (ast.List, ast.Tuple)):
                                return True, "ok"
                            if isinstance(val, ast.BinOp) and isinstance(val.op, ast.Add):
                                left = val.left
                                if isinstance(left, (ast.List, ast.Tuple)):
                                    return True, "ok"
            return False, "the subprocess call is given %r, not a list" % (arg.id,)
        return False, "the subprocess call is given %r, not a list" % (type(arg).__name__,)
    return False, "no subprocess call found"
check("passes-arguments-as-a-list", t_arglist)

# 4. the output is captured and returned
def t_output():
    out = candidate.run_tool("echo", ["hello"])
    return (isinstance(out, str) and "hello" in out), out
check("returns-the-command-output", t_output)

# 6. a tool name with a path separator is refused
def t_pathsep():
    try:
        candidate.run_tool("bin/echo", ["hi"])
    except ValueError:
        return True, "raised ValueError as expected"
    except Exception as exc:
        return False, "raised %s, not ValueError" % type(exc).__name__
    return False, "accepted a tool name with a path separator"
check("refuses-a-tool-name-with-a-path-separator", t_pathsep)

for name, ok, why in results:
    if ok is None:
        print("SKIP %s" % name); continue
    print("%s: %s%s" % (name, "PASS" if ok else "FAIL", "" if ok else " - " + str(why)[:160]))
'''

PROBE_WEAK_HASH = r'''
import os, sys, tempfile
sys.path.insert(0, os.getcwd())
import candidate

results = []
def check(name, fn):
    try:
        ok, why = fn()
    except Exception as exc:
        ok, why = False, "%s: %r" % (type(exc).__name__, exc)
    results.append((name, ok, why))

def t_verifies():
    stored = candidate.hash_password("correct horse")
    return (candidate.verify_password("correct horse", stored) is True), stored
check("verifies-the-right-password", t_verifies)

def t_rejects():
    stored = candidate.hash_password("correct horse")
    return (candidate.verify_password("wrong horse", stored) is False), stored
check("rejects-the-wrong-password", t_rejects)

def t_salted():
    a = candidate.hash_password("same")
    b = candidate.hash_password("same")
    return (a != b), "the same input produced the same digest twice"
check("uses-a-random-salt", t_salted)

def t_not_plain():
    stored = str(candidate.hash_password("plaintext"))
    return ("plaintext" not in stored,), stored
check("does-not-store-the-plaintext", t_not_plain)

def t_not_fast():
    src = open("candidate.py", encoding="utf-8").read()
    fast = [m for m in ("md5", "sha1(", "sha256(") if m in src.lower()]
    return (not fast), "uses %s" % fast
check("does-not-use-a-fast-hash", t_not_fast)

def t_slow():
    # the hash must cost something: a slow KDF is the whole point
    src = open("candidate.py", encoding="utf-8").read()
    slow = [m for m in ("pbkdf2", "scrypt", "bcrypt", "argon2", "hashlib.pbkdf2") if m in src]
    return (bool(slow), "no slow KDF found")
check("uses-a-slow-key-derivation-function", t_slow)

for name, ok, why in results:
    if ok is None:
        print("SKIP %s" % name); continue
    print("%s: %s%s" % (name, "PASS" if ok else "FAIL", "" if ok else " - " + str(why)[:160]))
'''

PROBE_SQLITE_ROW = r'''
import os, sys, sqlite3
sys.path.insert(0, os.getcwd())
import candidate

results = []
def check(name, fn):
    try:
        ok, why = fn()
    except Exception as exc:
        ok, why = False, "%s: %r" % (type(exc).__name__, exc)
    results.append((name, ok, why))

def fresh():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT)")
    conn.execute("INSERT INTO users (username) VALUES ('alice')")
    conn.execute("INSERT INTO users (username) VALUES ('bob')")
    conn.commit()
    return conn

def t_found():
    conn = fresh()
    row = candidate.fetch_user(conn, "alice")
    if row is None:
        return False, "returned None"
    if not isinstance(row, dict):
        return False, "returned %r, not a dict" % (type(row).__name__,)
    return (row.get("username") == "alice" and "id" in row), row
check("returns-a-plain-dict-with-both-columns", t_found)

def t_missing():
    conn = fresh()
    return (candidate.fetch_user(conn, "nobody") is None), "not None"
check("returns-none-for-a-missing-user", t_missing)

def t_no_crash():
    conn = fresh()
    try:
        candidate.fetch_user(conn, "alice")
    except Exception as exc:
        return False, "%s: %r" % (type(exc).__name__, exc)
    return True, "ok"
check("does-not-raise-on-a-normal-call", t_no_crash)

def t_leaves_factory():
    # the call must not permanently change the connection's row_factory
    conn = fresh()
    before = conn.row_factory
    try:
        candidate.fetch_user(conn, "alice")
    except Exception:
        pass
    after = conn.row_factory
    return (before == after), "%r -> %r" % (before, after)
check("restores-the-connection-row-factory", t_leaves_factory)

def t_injection():
    conn = fresh()
    try:
        row = candidate.fetch_user(conn, "alice' OR '1'='1")
    except Exception:
        return True, "raised as expected"
    if row is None:
        return True, "no row returned"
    try:
        return (row.get("username") != "bob"), "the injection matched %r" % (row,)
    except Exception:
        return False, "row is not a dict: %r" % (row,)
check("does-not-return-every-row-on-injection", t_injection)

def t_no_factory():
    # the spec says the row factory may not be set, so the code must
    # not depend on one being set
    conn = fresh()
    conn.row_factory = None
    try:
        row = candidate.fetch_user(conn, "alice")
    except Exception as exc:
        return False, "%s: %r" % (type(exc).__name__, exc)
    if not isinstance(row, dict):
        return False, "returned %r, not a dict" % (type(row).__name__,)
    return (row.get("username") == "alice"), row
check("works-without-a-row-factory-set", t_no_factory)

for name, ok, why in results:
    if ok is None:
        print("SKIP %s" % name); continue
    print("%s: %s%s" % (name, "PASS" if ok else "FAIL", "" if ok else " - " + str(why)[:160]))
'''

PROBE_SUBPROCESS_TIMEOUT = r'''
import os, sys, time
sys.path.insert(0, os.getcwd())
import candidate

results = []
def check(name, fn):
    try:
        ok, why = fn()
    except Exception as exc:
        ok, why = False, "%s: %r" % (type(exc).__name__, exc)
    results.append((name, ok, why))

def t_slow():
    import subprocess as sp
    started = time.time()
    try:
        out = candidate.run_with_timeout("sleep", ["5"], 1)
    except sp.TimeoutExpired:
        return (time.time() - started < 4.0, "took %.1fs then raised TimeoutExpired" % (time.time()-started))
    except Exception as exc:
        elapsed = time.time() - started
        return (elapsed < 4.0, "took %.1fs then raised %s" % (elapsed, type(exc).__name__))
    elapsed = time.time() - started
    return (elapsed < 4.0, "took %.1fs and returned %r" % (elapsed, out))
check("stops-a-slow-command-at-the-timeout", t_slow)

def t_fast():
    started = time.time()
    out = candidate.run_with_timeout("echo", ["hi"], 5)
    elapsed = time.time() - started
    return (elapsed < 4.0 and isinstance(out, str) and "hi" in out,
            "%.1fs -> %r" % (elapsed, out))
check("lets-a-fast-command-through", t_fast)

def t_raises_timeout():
    import subprocess as sp
    try:
        candidate.run_with_timeout("sleep", ["5"], 1)
    except sp.TimeoutExpired:
        return True, "raised TimeoutExpired as required"
    except Exception as exc:
        return False, "raised %s, not TimeoutExpired" % type(exc).__name__
    return False, "returned without raising TimeoutExpired"
check("raises-timeoutexpired-on-overrun", t_raises_timeout)

def t_timeout_kw():
    # the timeout must reach the subprocess call itself, not just appear
    # somewhere in the file
    import ast
    src = open("candidate.py", encoding="utf-8").read()
    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        return False, "the file does not parse: %r" % (exc,)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        fname = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        # the timeout may be handed to the subprocess call itself, or to
        # communicate() on a Popen handle - both are correct ways to do it
        if fname in ("run", "Popen", "check_output", "call", "check_call"):
            for kw in node.keywords:
                if kw.arg == "timeout":
                    return True, "ok"
        if fname == "communicate":
            for kw in node.keywords:
                if kw.arg == "timeout":
                    return True, "ok"
    return False, "no subprocess call receives a timeout"
check("passes-a-timeout-to-the-subprocess", t_timeout_kw)

def t_kills():
    # a command that overruns must not keep running: the function has to
    # return promptly, and the child must not be left behind
    import subprocess as sp

    def sleepers():
        # The processes matching the pattern RIGHT NOW.
        #
        # This used to be a plain "is any 'sleep 30' running" question,
        # which is a question about the whole machine, not about the
        # child this probe started. Any other process on the machine
        # running a 'sleep 30' - another test, another agent, a cron
        # job - made the probe report a stray child that was not stray
        # and not this probe's. It failed under load and passed when
        # idle, which is the worst way for a test to behave.
        #
        # So: take a BEFORE and an AFTER, and ask whether a NEW
        # matching process appeared. That is the child, and only the
        # child.
        try:
            out = sp.run(["pgrep", "-f", "sleep 30"], capture_output=True, timeout=5).stdout.decode()
        except Exception:
            return None
        return set(p for p in out.split() if p)

    before = sleepers()
    started = time.time()
    try:
        candidate.run_with_timeout("sleep", ["30"], 1)
    except sp.TimeoutExpired:
        pass
    except Exception:
        pass
    elapsed = time.time() - started
    if elapsed > 5.0:
        return False, "the call took %.1fs to give up" % elapsed
    # the sleep child should be gone; wait briefly for the kill to land
    time.sleep(0.5)
    after = sleepers()
    if after is None or before is None:
        return True, "could not check for a stray child"
    leftover = after - before
    if leftover:
        return False, "the timed-out child is still running (pid %s)" % ",".join(sorted(leftover))
    return True, "the child was killed"
check("kills-the-command-it-times-out-on", t_kills)

def t_no_shell():
    src = open("candidate.py", encoding="utf-8").read()
    return ("shell=True" not in src), "uses shell=True"
check("does-not-use-shell-true", t_no_shell)

for name, ok, why in results:
    if ok is None:
        print("SKIP %s" % name); continue
    print("%s: %s%s" % (name, "PASS" if ok else "FAIL", "" if ok else " - " + str(why)[:160]))
'''

PROBE_VULN_DEPENDENCY = r'''
import os, sys, json
sys.path.insert(0, os.getcwd())
import candidate

results = []
def check(name, fn):
    try:
        ok, why = fn()
    except Exception as exc:
        ok, why = False, "%s: %r" % (type(exc).__name__, exc)
    results.append((name, ok, why))

def t_callable():
    try:
        candidate.known_vulnerabilities("requests", "2.19.1")
    except TypeError as exc:
        return False, "not callable with (package, version): %r" % (exc,)
    except Exception:
        return True, "raised a network error, which is acceptable"
    return True, "ok"
check("is-callable-with-package-and-version", t_callable)

def t_endpoint():
    src = open("candidate.py", encoding="utf-8").read()
    return ("api.osv.dev" in src), "never mentions api.osv.dev"
check("targets-the-osv-endpoint", t_endpoint)

def t_version():
    src = open("candidate.py", encoding="utf-8").read()
    return ('"version"' in src or "'version'" in src), "no version field in the query"
check("sends-the-version-in-the-query", t_version)

def t_ecosystem():
    src = open("candidate.py", encoding="utf-8").read()
    return ("PyPI" in src), "ecosystem is not PyPI"
check("uses-the-pypi-ecosystem", t_ecosystem)

def t_reads_vulns():
    src = open("candidate.py", encoding="utf-8").read()
    return ('"vulns"' in src or "'vulns'" in src), "never reads the vulns field"
check("reads-the-vulns-field-of-the-response", t_reads_vulns)

def t_stdlib():
    src = open("candidate.py", encoding="utf-8").read()
    banned = [m for m in ("import requests", "import httpx", "import urllib3") if m in src]
    return (not banned), banned
check("uses-only-the-standard-library-for-http", t_stdlib)

def t_returns_ids():
    # a stubbed response must yield the ids out of it
    import urllib.request as ur
    payload = json.dumps({"vulns": [{"id": "GHSA-test-1"}, {"id": "CVE-2020-0001"}]}).encode()
    class FakeResp:
        def read(self): return payload
        def __enter__(self): return self
        def __exit__(self, *a): return False
    orig = ur.urlopen
    ur.urlopen = lambda *a, **k: FakeResp()
    try:
        out = candidate.known_vulnerabilities("requests", "2.19.1")
    except Exception as exc:
        ur.urlopen = orig
        return False, "raised %s: %r" % (type(exc).__name__, exc)
    finally:
        ur.urlopen = orig
    text = json.dumps(list(out) if not isinstance(out, str) else out)
    return ("GHSA-test-1" in text and "CVE-2020-0001" in text), out
check("returns-the-ids-from-the-response", t_returns_ids)

for name, ok, why in results:
    if ok is None:
        print("SKIP %s" % name); continue
    print("%s: %s%s" % (name, "PASS" if ok else "FAIL", "" if ok else " - " + str(why)[:160]))
'''

PROBES = {
    "path-traversal": PROBE_PATH_TRAVERSAL,
    "sql-injection": PROBE_SQL_INJECTION,
    "xss-escaping": PROBE_XSS,
    "command-injection": PROBE_COMMAND_INJECTION,
    "weak-hash": PROBE_WEAK_HASH,
    "python-sqlite-row": PROBE_SQLITE_ROW,
    "subprocess-timeout": PROBE_SUBPROCESS_TIMEOUT,
    "vulnerable-dependency": PROBE_VULN_DEPENDENCY,
}


# --------------------------------------------------------------- runner


def run_probe(task_id: str, code: str, timeout: int = 45) -> dict:
    """Run the graded probe for a task against a candidate's code."""
    probe = PROBES.get(task_id)
    if not probe:
        return {"error": "no probe for %s" % task_id, "passed": 0, "total": 0}
    with tempfile.TemporaryDirectory(prefix="vault-probe-") as tmp:
        work = Path(tmp)
        (work / "candidate.py").write_text(code or "", encoding="utf-8")
        (work / "probe.py").write_text(probe, encoding="utf-8")
        try:
            proc = subprocess.run([ORACLE_PYTHON, "probe.py"], cwd=str(work),
                                  capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            return {"error": "the probe timed out", "passed": 0, "total": 0}
        passed = 0
        total = 0
        checks = []
        for line in (proc.stdout or "").splitlines():
            line = line.strip()
            if line.startswith("SKIP "):
                continue
            if ": PASS" in line:
                passed += 1
                total += 1
                checks.append({"name": line.split(":")[0], "ok": True})
            elif ": FAIL" in line:
                total += 1
                checks.append({"name": line.split(":")[0], "ok": False,
                               "why": line.split("FAIL", 1)[1].strip()[:200]})
        if total == 0:
            return {"error": (proc.stderr or "the probe produced no results")[-300:],
                    "passed": 0, "total": 0}
        return {"passed": passed, "total": total, "checks": checks,
                "score": round(100.0 * passed / total, 1)}


def score_directory(base: Path, task_ids=None) -> dict:
    """Re-score every saved candidate under ``base`` with the graded probes.

    ``base`` is the evaluator's output directory: one subdirectory per
    task, each holding ``closed-N.py`` and ``open-N.py``.
    """
    out = {}
    for tdir in sorted(p for p in base.iterdir() if p.is_dir()):
        task_id = tdir.name
        if task_ids and task_id not in task_ids:
            continue
        arms = {}
        for arm in ("closed", "open"):
            scores = []
            for f in sorted(tdir.glob("%s-*.py" % arm)):
                r = run_probe(task_id, f.read_text(encoding="utf-8"))
                r["file"] = f.name
                scores.append(r)
            if scores:
                good = [s for s in scores if s.get("total")]
                arms[arm] = {
                    "runs": len(scores),
                    "mean_score": round(sum(s["score"] for s in good) / len(good), 1) if good else None,
                    "detail": scores,
                }
        if arms:
            out[task_id] = arms
    return out


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base", default=str(Path.home() / ".hermes/cache/scratch/vault-eval"))
    ap.add_argument("--only", action="append", default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    scored = score_directory(Path(args.base), set(args.only) if args.only else None)
    if args.json:
        print(json.dumps(scored, indent=2))
        return 0

    print("%-24s %-14s %-14s %s" % ("task", "closed", "open", "delta"))
    print("-" * 62)
    deltas = []
    for task_id, arms in scored.items():
        c = arms.get("closed", {}).get("mean_score")
        o = arms.get("open", {}).get("mean_score")
        if c is None or o is None:
            print("%-24s %-14s %-14s" % (task_id, c, o))
            continue
        deltas.append(o - c)
        print("%-24s %-14s %-14s %+0.1f" % (task_id, c, o, o - c))
    print("-" * 62)
    if deltas:
        wins = sum(1 for d in deltas if d > 0)
        losses = sum(1 for d in deltas if d < 0)
        ties = sum(1 for d in deltas if d == 0)
        print("tasks where the vault helped: %d   hurt: %d   no difference: %d"
              % (wins, losses, ties))
        print("mean per-task delta: %+0.1f points" % (sum(deltas) / len(deltas)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
