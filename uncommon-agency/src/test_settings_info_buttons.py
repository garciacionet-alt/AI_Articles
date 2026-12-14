"""Contract tests for Settings card information buttons.

Every card on the Settings tab — Startup Auto-Restore, Cloud Fallback,
Inference Targets, Theme, Background Image, Gateway Key, and any future
Settings card — must carry a reusable info button backed by
SETTINGS_CARD_HELP with all three plain-language parts:

  1. What this is for  (what)
  2. Why it matters    (why)
  3. What you need     (need)

These tests fail the moment a Settings card is added without a matching
help entry, or a help entry loses one of the three required parts.
"""

from __future__ import annotations

import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
UI = os.path.join(HERE, "ui")
JS = os.path.join(UI, "mesh-dashboard.js")
HTML = os.path.join(UI, "index.html")
CSS = os.path.join(UI, "mesh-dashboard.css")


def _js() -> str:
    return open(JS, encoding="utf-8").read()


def _settings_card_help_entries(js: str) -> dict[str, str]:
    start = js.index("var SETTINGS_CARD_HELP = {")
    end = js.index("\n  };", start)
    body = js[start:end]
    keys = sorted(set(re.findall(r'"([\w-]+)":\s*\{', body)))
    entries: dict[str, str] = {}
    for k in keys:
        m = re.search(r'"%s":\s*\{(.*?)\n    \}' % re.escape(k), body, re.S)
        entries[k] = m.group(1) if m else ""
    return entries


def _settings_card_button_calls(js: str) -> list[str]:
    return re.findall(r'makeCardInfoButton\("([\w-]+)"\)', js)


def _settings_cards_rendered(js: str) -> int:
    """Count every card element constructed in renderSettings() and buildAppearance()."""
    render_start = js.index("function renderSettings()")
    render_end = js.index("function boot()", render_start)
    render_body = js[render_start:render_end]

    ap_start = js.index("function buildAppearance()")
    ap_end = js.index("function describeError(", ap_start)
    ap_body = js[ap_start:ap_end]

    settings_cards = re.findall(r'make\("div",\s*"card\s+settings-card"\)', render_body)
    ap_cards = re.findall(r'make\("div",\s*"card\s+ap-card"\)', ap_body)
    return len(settings_cards) + len(ap_cards)


def test_every_settings_card_uses_reusable_info_button():
    js = _js()
    calls = _settings_card_button_calls(js)
    entries = _settings_card_help_entries(js)
    card_count = _settings_cards_rendered(js)

    assert card_count >= 6, f"expected at least 6 Settings cards, got {card_count}"
    assert len(calls) == card_count, (
        f"Settings renders {card_count} cards but calls makeCardInfoButton "
        f"{len(calls)} times ({calls}); every Settings card must have an info button"
    )
    assert set(calls) == set(entries.keys()), (
        f"mismatch between rendered info buttons {sorted(set(calls))} and "
        f"SETTINGS_CARD_HELP keys {sorted(entries.keys())}"
    )
    # Expected core cards present.
    for expected in ("auto_restore", "cloud_fallback", "targets", "system_upgrade",
                     "theme", "bg_image", "gateway_key"):
        assert expected in entries, f"missing required Settings card help: {expected}"


def test_every_settings_card_help_has_all_three_parts():
    js = _js()
    entries = _settings_card_help_entries(js)
    assert entries, "SETTINGS_CARD_HELP is empty"
    for key, body in entries.items():
        for field in ("title:", "what:", "why:", "need:"):
            assert field in body, f"SETTINGS_CARD_HELP[{key!r}] missing {field}"
        # Each part must be substantive plain-language copy, not a stub.
        strings = re.findall(r'(?:what|why|need):\s*"([^"]+)"', body)
        assert len(strings) == 3, f"SETTINGS_CARD_HELP[{key!r}] must define what, why, need strings"
        for text in strings:
            assert len(text) >= 24, f"SETTINGS_CARD_HELP[{key!r}] copy too short: {text!r}"


def test_open_card_help_renders_exact_three_headings_in_modal():
    js = _js()
    start = js.index("function openCardHelp(")
    end = js.index("\n  }", start)
    fn = js[start:end]
    assert "<h3>What this is for</h3>" in fn
    assert "<h3>Why it matters</h3>" in fn
    assert "<h3>What you need</h3>" in fn
    assert "showHelpDialog(" in fn


def test_info_button_is_accessible_real_button():
    js = _js()
    start = js.index("function makeCardInfoButton(")
    end = js.index("\n  }", start)
    fn = js[start:end]
    assert 'createElement("button")' in fn
    assert 'btn.type = "button"' in fn
    assert '"aria-label"' in fn
    assert '"data-help-card"' in fn
    assert 'addEventListener("click"' in fn


def test_settings_card_help_has_no_estate_leaks():
    js = _js()
    start = js.index("var SETTINGS_CARD_HELP = {")
    end = js.index("\n  };", start)
    body = js[start:end]
    for forbidden in ("192.168.", "/Users/", "~/.hermes/", "tiiny-a", "tiiny-b"):
        assert forbidden not in body, f"SETTINGS_CARD_HELP leaks estate detail: {forbidden!r}"


def test_inlined_html_contains_settings_card_help():
    html = open(HTML, encoding="utf-8").read()
    assert "var SETTINGS_CARD_HELP = {" in html
    assert "function makeCardInfoButton(" in html
    assert "<h3>What this is for</h3>" in html
    assert "<h3>Why it matters</h3>" in html
    assert "<h3>What you need</h3>" in html
    css = open(CSS, encoding="utf-8").read()
    assert ".settings-title-group" in css
