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
    """The request that fills the page is the one that must carry it.

    Named separately because this is the request whose failure empties
    the whole panel rather than one card of it.
    """
    source = JS.read_text()
    i = source.find('fetch(API_BASE + "/mesh/ui"')
    assert i != -1, "the main poll is gone - has the source changed?"
    window = source[max(0, i - 900):i]
    assert "authHeaders()" in window, (
        "the main poll builds its own headers and does not ask for the "
        "shared ones - it will be refused on a gateway bound to the network"
    )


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
