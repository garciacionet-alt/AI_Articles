"""The help copy has to stay in step with the panel it describes.

A section without an info button is a section nobody can learn from; a help
entry pointing at a section that no longer exists is worse than either, because
it looks authoritative and is not. These tests fail the moment the two drift.
"""

import json
import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
UI = os.path.join(HERE, "ui")

HTML = os.path.join(UI, "index.html")
JS = os.path.join(UI, "mesh-dashboard.js")


def _sections():
    html = open(HTML, encoding="utf-8").read()
    return sorted(set(re.findall(
        r'<section class="section" aria-labelledby="(h-[\w-]+)"', html)))


def _help_entries():
    js = open(JS, encoding="utf-8").read()
    start = js.index("var SECTION_HELP = {")
    end = js.index("\n  };", start)
    body = js[start:end]
    keys = sorted(set(re.findall(r'"(h-[\w-]+)":\s*\{', body)))
    entries = {}
    for k in keys:
        m = re.search(r'"%s":\s*\{(.*?)\n    \}' % re.escape(k), body, re.S)
        entries[k] = m.group(1) if m else ""
    return entries


def test_every_section_has_help():
    sections = set(_sections())
    # The Appearance section is built at runtime by buildAppearance(), so it
    # is not in the static HTML - it is a known exception, not a gap.
    sections.add("h-appearance")
    entries = set(_help_entries())
    assert sections == entries, (
        "sections without help: %s ; help for sections that do not exist: %s"
        % (sorted(sections - entries), sorted(entries - sections)))


def test_every_help_entry_is_complete():
    for key, body in _help_entries().items():
        assert "purpose:" in body, key
        assert "how:" in body, key
        assert "choices:" in body, key
        assert "impact:" in body, key
        assert len(re.findall(r'"[^"]{12,}"', body)) >= 4, key


def test_help_buttons_are_injected_for_every_section():
    js = open(JS, encoding="utf-8").read()
    assert "injectHelpButtons();" in js
    # it must run after the runtime-built Appearance section is appended
    boot = js[js.index("function boot() {"):]
    boot = boot[:boot.index("\n  }")]
    assert boot.index("appendChild(buildAppearance())") < boot.index("injectHelpButtons()")


def test_dialog_is_a_real_modal():
    js = open(JS, encoding="utf-8").read()
    assert "showModal" in js
    assert 'addEventListener("close"' in js


def test_focus_is_restored_on_every_close_path():
    js = open(JS, encoding="utf-8").read()
    # closeHelp must restore the focus itself, not wait for a close event:
    # a programmatic close does not fire one in every browser.
    body = js[js.index("function closeHelp() {"):]
    body = body[:body.index("\n  }")]
    assert "restoreFocus()" in body
    assert "restoreFocus" in js[js.index("function restoreFocus() {"):][:900]
    css = open(os.path.join(UI, "mesh-dashboard.css"), encoding="utf-8").read()
    assert ".help-dialog::backdrop" in css
    assert ".help-btn" in css


if __name__ == "__main__":
    import sys
    failures = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except AssertionError as e:
                failures += 1
                print("FAIL", name, "->", e)
    sys.exit(1 if failures else 0)
