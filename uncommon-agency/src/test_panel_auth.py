"""Every request the panel makes must carry the key, and panel routes require panel or master scope.

This file tests:
1. Every fetch in the UI panel carries credentials (preventing LAN 401s).
2. Scoped admin authentication for panel editing per the author's decision (2026-12-14 00:09 PST):
   "Scoped admin auth for panel editing. Not the master break-glass key in the browser.
    The panel credential must be user-held and revocable. Master stays break-glass."
   - Agent keys issued with scope="panel" can mutate _PANEL_SCOPE_PATHS (/mesh/config/keep_resident,
     /mesh/config/auto_restore, /mesh/manifest/overrides).
   - Agent keys with only "admin", "route", "reserve", or "read" are refused with 403 Forbidden.
   - Master break-glass key still succeeds on all panel paths.
   - Unauthenticated requests are refused with 401 Unauthorized.
"""

import json
import re
import sys
import threading
import uuid
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import agent_registry  # noqa: E402
import gateway  # noqa: E402
import lan_keys  # noqa: E402
import mesh as M  # noqa: E402
import reservations  # noqa: E402

UI = HERE / "ui"
JS = UI / "mesh-dashboard.js"
HTML = UI / "index.html"


def _enclosing_function(source, index):
    """The text of the function the code at `index` lives in."""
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
    """Does this request carry the key, one way or another?"""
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
    """Every request that fills the page must carry a credential."""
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
    """index.html is what the gateway serves, so it must carry the fix."""
    js = JS.read_text()
    html = HTML.read_text()
    for marker in ("authHeaders()", "KEY_IN_MEMORY", "takeKeyFromUrl"):
        assert marker in js, "%s is missing from the source" % marker
        assert marker in html, (
            "%s is missing from index.html - run python3 ui/inline.py" % marker
        )


def test_the_page_carries_its_own_icon():
    """The browser asks for /favicon.ico on its own, with no header."""
    html = HTML.read_text()
    assert 'rel="icon"' in html, (
        "index.html has no icon of its own, so the browser will ask the "
        "gateway for /favicon.ico without a key and be refused"
    )
    assert "%F0%9F%90%B4" not in html, "stale horse-emoji favicon must not ship"
    assert "M16 3.9 26.6 9.7v12.6L16 28.1 5.4 22.3V9.7Z" in html, (
        "favicon must be the Uncommon Agency SVG logo mark"
    )


def test_the_generated_page_matches_its_sources():
    """index.html inlined blocks must match source files, not just markers."""
    html = HTML.read_text()
    diff = []
    for name, src_path in (("MESH_CSS", UI / "mesh-dashboard.css"),
                           ("MESH_JS", UI / "mesh-dashboard.js")):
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


# ===========================================================================
# Scoped Panel Admin Auth Tests (the author decision 2026-12-14 00:09 PST)
# ===========================================================================


@pytest.fixture()
def rig(tmp_path, monkeypatch):
    """A real gateway.Handler with isolated test stores and config."""
    monkeypatch.setattr(gateway, "EXPOSED", False)
    monkeypatch.setattr(gateway, "KEY_FILE", str(tmp_path / "gateway_key"))
    monkeypatch.setattr(lan_keys, "keys_path", lambda: tmp_path / "device_keys.json")
    monkeypatch.setattr(lan_keys, "audit_path", lambda: tmp_path / "lan_audit.jsonl")
    monkeypatch.setattr(agent_registry, "agent_keys_path", lambda: tmp_path / "agent_keys.json")
    monkeypatch.setattr(agent_registry, "agent_audit_path", lambda: tmp_path / "agent_audit.jsonl")
    (tmp_path / "locks").mkdir()
    monkeypatch.setattr(reservations, "RESERVATIONS_DIR", tmp_path)
    monkeypatch.setattr(reservations, "RESERVATIONS_FILE", tmp_path / "reservations.json")
    monkeypatch.setattr(reservations, "TIINY_LOCKS_DIR", tmp_path / "locks")

    cfg_file = tmp_path / "config.json"
    cfg_data = {
        "targets": {
            "tiiny-test": {
                "id": "tiiny-test",
                "kind": "tiiny",
                "base_url": "http://127.0.0.1:9999",
                "keep_resident": [],
            }
        },
        "auto_restore": True,
    }
    cfg_file.write_text(json.dumps(cfg_data, indent=2))
    monkeypatch.setattr(gateway, "CONFIG", str(cfg_file))
    monkeypatch.setattr(M, "catalogue", lambda target: {"models": []})

    server = ThreadingHTTPServer(("127.0.0.1", 0), gateway.Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        yield port, tmp_path
    finally:
        server.shutdown()
        server.server_close()


def _call(port, method, path, key=None, body=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": "Bearer %s" % key} if key else {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = Request("http://127.0.0.1:%d%s" % (port, path), data=data,
                  headers=headers, method=method)
    try:
        with urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except Exception:  # noqa: BLE001
            return e.code, {}


def _agent_key(scopes, label=""):
    uid = label or ("agent-%s" % "-".join(scopes))
    row = agent_registry.issue("%s-%s" % (uid, uuid.uuid4().hex[:8]),
                               "test-owner", list(scopes), [])
    return row["key"]


def test_agent_registry_accepts_panel_scope(rig):
    """agent_registry.issue allows issuing keys with scope='panel'."""
    assert "panel" in agent_registry.SCOPES
    row = agent_registry.issue("panel-admin", "the author", ["panel"])
    assert "panel" in row["scopes"]
    verified = agent_registry.verify(row["key"])
    assert "panel" in verified["scopes"]


def test_panel_scoped_key_can_post_panel_paths(rig):
    """An agent key with scope='panel' can POST to keep_resident and auto_restore."""
    port, _ = rig
    panel_key = _agent_key(["panel"])

    # POST /mesh/config/keep_resident
    status, body = _call(port, "POST", "/mesh/config/keep_resident", panel_key,
                         {"target": "tiiny-test", "models": []})
    assert status == 200, "panel key must succeed on keep_resident: %s" % body
    assert body.get("ok") is True

    # POST /mesh/config/auto_restore
    status, body = _call(port, "POST", "/mesh/config/auto_restore", panel_key,
                         {"enabled": False})
    assert status == 200, "panel key must succeed on auto_restore: %s" % body
    assert body.get("ok") is True

    # POST /mesh/manifest/overrides
    status, body = _call(port, "POST", "/mesh/manifest/overrides", panel_key,
                         {"action": "save", "overrides": {}})
    assert status == 200, "panel key must succeed on manifest overrides: %s" % body
    assert body.get("ok") is True

    # DELETE /mesh/manifest/overrides
    status, body = _call(port, "DELETE", "/mesh/manifest/overrides", panel_key)
    assert status == 200, "panel key must succeed on DELETE manifest overrides: %s" % body
    assert body.get("ok") is True


def test_admin_and_route_keys_refused_with_403_on_panel_paths(rig):
    """Agent keys with only 'admin' or 'route' (or read/reserve) are refused with 403."""
    port, _ = rig
    disallowed_scopes = [["admin"], ["route"], ["read"], ["reserve"]]

    paths_to_test = [
        ("POST", "/mesh/config/keep_resident", {"target": "tiiny-test", "models": []}),
        ("POST", "/mesh/config/auto_restore", {"enabled": True}),
        ("POST", "/mesh/manifest/overrides", {"action": "save", "overrides": {}}),
        ("DELETE", "/mesh/manifest/overrides", None),
    ]

    for scopes in disallowed_scopes:
        key = _agent_key(scopes)
        for method, path, body in paths_to_test:
            status, resp = _call(port, method, path, key, body)
            assert status == 403, (
                f"scope {scopes} on {method} {path} must return 403 Forbidden, got {status}: {resp}"
            )


def test_master_key_succeeds_on_panel_paths(rig):
    """Master break-glass key continues to succeed on all panel paths."""
    port, _ = rig
    master_key = gateway._key()

    # POST /mesh/config/keep_resident
    status, body = _call(port, "POST", "/mesh/config/keep_resident", master_key,
                         {"target": "tiiny-test", "models": []})
    assert status == 200, f"master must succeed on keep_resident: {body}"
    assert body.get("ok") is True

    # POST /mesh/config/auto_restore
    status, body = _call(port, "POST", "/mesh/config/auto_restore", master_key,
                         {"enabled": True})
    assert status == 200, f"master must succeed on auto_restore: {body}"
    assert body.get("ok") is True

    # POST /mesh/manifest/overrides
    status, body = _call(port, "POST", "/mesh/manifest/overrides", master_key,
                         {"action": "save", "overrides": {}})
    assert status == 200, f"master must succeed on manifest overrides: {body}"
    assert body.get("ok") is True

    # DELETE /mesh/manifest/overrides
    status, body = _call(port, "DELETE", "/mesh/manifest/overrides", master_key)
    assert status == 200, f"master must succeed on DELETE manifest overrides: {body}"
    assert body.get("ok") is True


def test_unauthenticated_requests_refused_with_401(rig):
    """Unauthenticated requests without a key return 401 Unauthorized."""
    port, _ = rig
    status, _ = _call(port, "POST", "/mesh/config/keep_resident", None,
                      {"target": "tiiny-test", "models": []})
    assert status == 401, f"unauthenticated request must return 401, got {status}"

    status, _ = _call(port, "POST", "/mesh/config/auto_restore", None,
                      {"enabled": True})
    assert status == 401, f"unauthenticated request must return 401, got {status}"
