"""Every request the panel makes must carry the key.

This is here because of a bug that only showed up on a second device.
The panel's main poll - the one that fills the page - built its own
headers object instead of asking for the shared one, so it went out
with no credential. On loopback that was invisible: the gateway treats
its own reads as public. The moment the gateway was bound to the
network, the same page came back empty with a 401 on it, while the
panel looked fine.

The fix was one line. The reason it is worth a test is that the bug
is silent everywhere except where it matters, and the panel is the
thing a demonstration is made of.

So: every fetch in the dashboard must carry the key, whether it asks
for the shared ``authHeaders()`` or builds its own headers from it. A
request that reaches the gateway with no credential at all fails this
test.

The check follows the request into the function that makes it, because
that is where the headers are built. Half the panel's requests are
made through a helper that builds the headers once and hands them to
the fetch.
"""

import re
from pathlib import Path
import pytest

UI = Path(__file__).resolve().parent / "ui"
JS = UI / "mesh-dashboard.js"
HTML = UI / "index.html"


def _enclosing_function(source, index):
    """The text of the function the code at `index` lives in.

    Headers are usually built once in the function and handed to the
    fetch, so a check that only looks at the fetch itself will miss
    them.
    """
    starts = [m.start() for m in re.finditer(r"\bfunction\b", source[:index])]
    for start in reversed(starts):
        brace = source.find("{", start, index + 1)
        if brace == -1:
            continue
        depth = 0
        for i in range(brace, len(source)):
            if source[i] == "{":
                depth += 1
            elif source[i] == "}":
                depth -= 1
                if depth == 0:
                    if i >= index:
                        return source[start:i + 1]
                    break
    return source[:index]


def _fetches(source):
    """Every fetch call in the source, with its enclosing function."""
    out = []
    for match in re.finditer(r"fetch\(", source):
        start = match.start()
        depth = 0
        i = match.end() - 1
        while i < len(source) - 1:
            if source[i] == "(":
                depth += 1
            elif source[i] == ")":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        scope = _enclosing_function(source, start)
        out.append((source[start:i + 1], scope))
    return out


def _path_of(call):
    """The path a fetch is asking for, if it names one."""
    found = re.search(r"""API_BASE\s*\+\s*["']([^"']+)["']""", call)
    if found:
        return found.group(1)
    found = re.search(r"""["'](/[a-z][^"']*)["']""", call)
    return found.group(1) if found else "?"


def _carries_the_key(call, scope):
    """Does this request carry the key, one way or another?

    The shared headers carry it. So does a hand-built header object
    that sets Authorization itself. And a request that puts the key in
    the query string carries it too - that is how the background image
    does it, because an image request cannot put a bearer header on.
    """
    both = call + scope
    if "authHeaders()" in both:
        return True
    if "Authorization" in both:
        return True
    if '"key="' in both or "?key=" in both or "encodeURIComponent(key)" in both:
        return True
    return False


def test_every_fetch_in_the_panel_carries_the_key():
    """No request goes out without a credential."""
    source = JS.read_text()
    calls = _fetches(source)
    assert calls, "the panel makes no requests at all - has the source changed?"

    bare = [(_path_of(call), " ".join(call.split())[:120]) for call, scope in calls
            if not _carries_the_key(call, scope)]
    assert not bare, (
        "these requests reach the gateway with no key, which is a 401 the "
        "moment the gateway is bound to the network:\n"
        + "\n".join("  %s  %s" % (p, t) for p, t in bare)
    )


def test_the_main_poll_carries_the_key():
    """Every request that fills the page must carry a credential.

    Named separately because this is the request whose failure empties
    the whole panel rather than one card of it.

    This used to look back a fixed 900 characters from the FIRST
    ``/mesh/ui`` fetch and require ``authHeaders()`` to be inside that
    window. That was a proxy for the real question, and it broke the
    moment a second, correct request was added above the poll - the
    Save handler now validates the typed key against ``/mesh/ui`` and
    persists it only if the gateway accepts it. The poll still used
    ``authHeaders()``; it was simply further away, and a test failed
    because of WHERE the code was, not what it did.

    So the test now asks the question directly: every ``/mesh/ui``
    request must carry a credential - either the shared
    ``authHeaders()`` or a literal ``Authorization`` header - and at
    least one of them must use the shared helper, so that a key change
    is picked up by the poll and not only by the button.
    """
    source = JS.read_text()
    fetches = [m.start() for m in
               re.finditer(r'fetch\(API_BASE \+ "/mesh/ui"', source)]
    assert fetches, "the main poll is gone - has the source changed?"

    shared = 0
    for i in fetches:
        window = source[max(0, i - 600):i + 120]
        if "authHeaders()" in window:
            shared += 1
        else:
            assert '"Authorization"' in window or "'Authorization'" in window, (
                "a /mesh/ui request carries no credential at all - it will "
                "be refused on a gateway bound to the network")
    assert shared >= 1, (
        "no /mesh/ui request uses the shared authHeaders() helper, so a "
        "key change would not be picked up by the poll")


def test_the_generated_page_is_in_step_with_the_source():
    """index.html is what the gateway serves, so it must carry the fix.

    The page is generated from the CSS and the JS. If the sources move
    and the page does not, the gateway serves yesterday's dashboard -
    and a browser with the old page cached would see the old bug.
    """
    js = JS.read_text()
    html = HTML.read_text()
    for marker in ("authHeaders()", "KEY_IN_MEMORY", "takeKeyFromUrl"):
        assert marker in js, "%s is missing from the source" % marker
        assert marker in html, (
            "%s is missing from index.html - run python3 ui/inline.py" % marker
        )


def test_the_page_carries_its_own_icon():
    """The browser asks for /favicon.ico on its own, with no header.

    It cannot carry a bearer token, so it is refused, and it shows as an
    error in the console of a page that is otherwise working. A page
    that carries its own icon never asks for one.
    """
    html = HTML.read_text()
    assert 'rel="icon"' in html, (
        "index.html has no icon of its own, so the browser will ask the "
        "gateway for /favicon.ico without a key and be refused"
    )


def test_the_generated_page_matches_its_sources():
    """index.html inlined blocks must match source files, not just markers.

    The old test only checked that marker strings appeared in both source
    and index.html. That passes even when index.html carries a stale
    generation — the CSS and JS drift silently.

    inline.py writes: head + "\\n" + body.rstrip("\\n") + "\\n" + tail
    where body is the full file content.  We compare the extracted inlined
    block against the same stripped source to detect drift.
    """
    html = HTML.read_text()
    diff = []
    for name, src_path in (("MESH_CSS", UI / "mesh-dashboard.css"),
                           ("MESH_JS", UI / "mesh-dashboard.js")):
        # The marker is the WHOLE line, including the "(generated from
        # <file>)" part. Slicing from just "/* == MESH_CSS" leaves the
        # rest of the marker line inside the extracted block - 43
        # characters of it, for the CSS - and the comparison then fails
        # on a file that is perfectly in step. inline.py writes:
        #     start = "/* == %s (generated from %s) == */" % (name, basename)
        #     end   = "/* == end %s == */" % name
        # so the marker is built the same way here.
        start = "/* == %s (generated from %s) == */" % (name, src_path.name)
        end = "/* == end %s == */" % name
        si = html.find(start)
        ei = html.find(end)
        assert si != -1, "index.html has no %s marker" % name
        assert ei != -1, "index.html has no end marker for %s" % name
        content = html[si + len(start):ei].lstrip("\n").rstrip("\n")
        expected = src_path.read_text().rstrip("\n")
        if content != expected:
            diff.append(
                "%s: inlined %d chars vs source %d chars — "
                "run python3 ui/inline.py to regenerate"
                % (name, len(content), len(expected))
            )
    if diff:
        pytest.fail("\n".join(diff))


"""Every request the panel makes must carry the key.

This is here because of a bug that only showed up on a second device.
The panel's main poll - the one that fills the page - built its own
headers object instead of asking for the shared one, so it went out
with no credential. On loopback that was invisible: the gateway treats
its own reads as public. The moment the gateway was bound to the
network, the same page came back empty with a 401 on it, while the
panel looked fine.

The fix was one line. The reason it is worth a test is that the bug
is silent everywhere except where it matters, and the panel is the
thing a demonstration is made of.

So: every fetch in the dashboard must carry the key, whether it asks
for the shared ``authHeaders()`` or builds its own headers from it. A
request that reaches the gateway with no credential at all fails this
test.

The check follows the request into the function that makes it, because
that is where the headers are built. Half the panel's requests are
made through a helper that builds the headers once and hands them to
the fetch.
"""

import re
from pathlib import Path
import pytest

UI = Path(__file__).resolve().parent / "ui"
JS = UI / "mesh-dashboard.js"
HTML = UI / "index.html"


def _enclosing_function(source, index):
    """The text of the function the code at `index` lives in.

    Headers are usually built once in the function and handed to the
    fetch, so a check that only looks at the fetch itself will miss
    them.
    """
    starts = [m.start() for m in re.finditer(r"\bfunction\b", source[:index])]
    for start in reversed(starts):
        brace = source.find("{", start, index + 1)
        if brace == -1:
            continue
        depth = 0
        for i in range(brace, len(source)):
            if source[i] == "{":
                depth += 1
            elif source[i] == "}":
                depth -= 1
                if depth == 0:
                    if i >= index:
                        return source[start:i + 1]
                    break
    return source[:index]


def _fetches(source):
    """Every fetch call in the source, with its enclosing function."""
    out = []
    for match in re.finditer(r"fetch\(", source):
        start = match.start()
        depth = 0
        i = match.end() - 1
        while i < len(source) - 1:
            if source[i] == "(":
                depth += 1
            elif source[i] == ")":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        scope = _enclosing_function(source, start)
        out.append((source[start:i + 1], scope))
    return out


def _path_of(call):
    """The path a fetch is asking for, if it names one."""
    found = re.search(r"""API_BASE\s*\+\s*["']([^"']+)["']""", call)
    if found:
        return found.group(1)
    found = re.search(r"""["'](/[a-z][^"']*)["']""", call)
    return found.group(1) if found else "?"


def _carries_the_key(call, scope):
    """Does this request carry the key, one way or another?

    The shared headers carry it. So does a hand-built header object
    that sets Authorization itself. And a request that puts the key in
    the query string carries it too - that is how the background image
    does it, because an image request cannot put a bearer header on.
    """
    both = call + scope
    if "authHeaders()" in both:
        return True
    if "Authorization" in both:
        return True
    if '"key="' in both or "?key=" in both or "encodeURIComponent(key)" in both:
        return True
    return False


def test_every_fetch_in_the_panel_carries_the_key():
    """No request goes out without a credential."""
    source = JS.read_text()
    calls = _fetches(source)
    assert calls, "the panel makes no requests at all - has the source changed?"

    bare = [(_path_of(call), " ".join(call.split())[:120]) for call, scope in calls
            if not _carries_the_key(call, scope)]
    assert not bare, (
        "these requests reach the gateway with no key, which is a 401 the "
        "moment the gateway is bound to the network:\n"
        + "\n".join("  %s  %s" % (p, t) for p, t in bare)
    )


def test_the_main_poll_carries_the_key():
    """Every request that fills the page must carry a credential.

    Named separately because this is the request whose failure empties
    the whole panel rather than one card of it.

    This used to look back a fixed 900 characters from the FIRST
    ``/mesh/ui`` fetch and require ``authHeaders()`` to be inside that
    window. That was a proxy for the real question, and it broke the
    moment a second, correct request was added above the poll - the
    Save handler now validates the typed key against ``/mesh/ui`` and
    persists it only if the gateway accepts it. The poll still used
    ``authHeaders()``; it was simply further away, and a test failed
    because of WHERE the code was, not what it did.

    So the test now asks the question directly: every ``/mesh/ui``
    request must carry a credential - either the shared
    ``authHeaders()`` or a literal ``Authorization`` header - and at
    least one of them must use the shared helper, so that a key change
    is picked up by the poll and not only by the button.
    """
    source = JS.read_text()
    fetches = [m.start() for m in
               re.finditer(r'fetch\(API_BASE \+ "/mesh/ui"', source)]
    assert fetches, "the main poll is gone - has the source changed?"

    shared = 0
    for i in fetches:
        window = source[max(0, i - 600):i + 120]
        if "authHeaders()" in window:
            shared += 1
        else:
            assert '"Authorization"' in window or "'Authorization'" in window, (
                "a /mesh/ui request carries no credential at all - it will "
                "be refused on a gateway bound to the network")
    assert shared >= 1, (
        "no /mesh/ui request uses the shared authHeaders() helper, so a "
        "key change would not be picked up by the poll")


def test_the_generated_page_is_in_step_with_the_source():
    """index.html is what the gateway serves, so it must carry the fix.

    The page is generated from the CSS and the JS. If the sources move
    and the page does not, the gateway serves yesterday's dashboard -
    and a browser with the old page cached would see the old bug.
    """
    js = JS.read_text()
    html = HTML.read_text()
    for marker in ("authHeaders()", "KEY_IN_MEMORY", "takeKeyFromUrl"):
        assert marker in js, "%s is missing from the source" % marker
        assert marker in html, (
            "%s is missing from index.html - run python3 ui/inline.py" % marker
        )


def test_the_page_carries_its_own_icon():
    """The browser asks for /favicon.ico on its own, with no header.

    It cannot carry a bearer token, so it is refused, and it shows as an
    error in the console of a page that is otherwise working. A page
    that carries its own icon never asks for one.
    """
    html = HTML.read_text()
    assert 'rel="icon"' in html, (
        "index.html has no icon of its own, so the browser will ask the "
        "gateway for /favicon.ico without a key and be refused"
    )


def test_the_generated_page_matches_its_sources():
    """index.html inlined blocks must match source files, not just markers.

    The old test only checked that marker strings appeared in both source
    and index.html. That passes even when index.html carries a stale
    generation — the CSS and JS drift silently.

    inline.py writes: head + "\\n" + body.rstrip("\\n") + "\\n" + tail
    where body is the full file content.  We compare the extracted inlined
    block against the same stripped source to detect drift.
    """
    html = HTML.read_text()
    diff = []
    for name, src_path in (("MESH_CSS", UI / "mesh-dashboard.css"),
                           ("MESH_JS", UI / "mesh-dashboard.js")):
        # The marker is the WHOLE line, including the "(generated from
        # <file>)" part. Slicing from just "/* == MESH_CSS" leaves the
        # rest of the marker line inside the extracted block - 43
        # characters of it, for the CSS - and the comparison then fails
        # on a file that is perfectly in step. inline.py writes:
        #     start = "/* == %s (generated from %s) == */" % (name, basename)
        #     end   = "/* == end %s == */" % name
        # so the marker is built the same way here.
        start = "/* == %s (generated from %s) == */" % (name, src_path.name)
        end = "/* == end %s == */" % name
        si = html.find(start)
        ei = html.find(end)
        assert si != -1, "index.html has no %s marker" % name
        assert ei != -1, "index.html has no end marker for %s" % name
        content = html[si + len(start):ei].lstrip("\n").rstrip("\n")
        expected = src_path.read_text().rstrip("\n")
        if content != expected:
            diff.append(
                "%s: inlined %d chars vs source %d chars — "
                "run python3 ui/inline.py to regenerate"
                % (name, len(content), len(expected))
            )
    if diff:
        pytest.fail("\n".join(diff))
