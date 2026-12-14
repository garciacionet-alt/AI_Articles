"""Tests for the Tiiny Model Catalogue & Manifest presentation in the Models Tab.

Following the author's architectural decision, the redundant Model Manifest section
on the lower half of the page was retired. The 114-model downloadable manifest
for each Tiiny appliance is now presented directly inside the Models Tab
Model Browser using the OpenRouter catalogue presentation paradigm, enriched with
three live state flags:
  1. Running (resident in NPU memory)
  2. On Disk (downloaded, ready for execution/borrow)
  3. Not Downloaded (available in Tiiny Model Store)
along with curated job class category badges and status filter buttons.
"""

from __future__ import annotations

import re
from pathlib import Path
import pytest

HERE = Path(__file__).resolve().parent
UI_DIRS = [HERE / "ui", HERE / "uncommon_agency" / "ui"]
UI_DIR = next((d for d in UI_DIRS if (d / "mesh-dashboard.js").exists()), None)
assert UI_DIR is not None, "UI directory not found"

JS_PATH = UI_DIR / "mesh-dashboard.js"
HTML_PATH = UI_DIR / "index.html"

JS_TEXT = JS_PATH.read_text(encoding="utf-8")
HTML_TEXT = HTML_PATH.read_text(encoding="utf-8")


def test_redundant_manifest_section_retired():
    """The lower-half #sec-manifest section must be retired from index.html."""
    assert 'id="sec-manifest"' not in HTML_TEXT, (
        "#sec-manifest should be retired from index.html"
    )
    assert 'id="h-manifest"' not in HTML_TEXT, (
        "#h-manifest should be retired from index.html"
    )


def test_no_orphaned_manifest_help_entry():
    """SECTION_HELP must not contain orphaned 'h-manifest' entry."""
    assert '"h-manifest"' not in JS_TEXT, (
        "SECTION_HELP should not contain retired 'h-manifest'"
    )


def test_models_browser_has_state_flags():
    """Model Browser must format Running, On Disk, and Not Downloaded status flags."""
    assert 'stLabel = "Running"' in JS_TEXT
    assert 'stLabel = "On Disk"' in JS_TEXT
    assert 'stLabel = "Not Downloaded"' in JS_TEXT

    assert 'stClass = "running"' in JS_TEXT
    assert 'stClass = "ondisk"' in JS_TEXT
    assert 'stClass = "notdownloaded"' in JS_TEXT


def test_models_browser_has_status_filter_buttons():
    """Model Browser must render status filter buttons for Tiiny appliances."""
    assert 'mb-status-filters' in JS_TEXT
    assert '"all status"' in JS_TEXT
    assert 'label: "Running"' in JS_TEXT
    assert 'label: "On Disk"' in JS_TEXT
    assert 'label: "Not Downloaded"' in JS_TEXT


def test_models_browser_filters_by_status():
    """Model Browser filtering logic must respect modelBrowser.status."""
    assert 'modelBrowser.status === "running"' in JS_TEXT
    assert 'modelBrowser.status === "downloaded"' in JS_TEXT
    assert 'modelBrowser.status === "not_downloaded"' in JS_TEXT


def test_curated_manifest_categories_displayed():
    """Each model row must display its curated manifest category badge if available."""
    assert 'MANIFEST_CLASS_LABEL[cat]' in JS_TEXT
    assert 'mb-badge cat' in JS_TEXT


def test_no_hardcoded_estate_or_network_addresses_in_browser():
    """Client UI code must remain estate-neutral."""
    estate_patterns = [
        r"\b192\.168\.\d+\.\d+\b",
        r"\b10\.\d+\.\d+\.\d+\b",
        r"\b172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+\b",
        r"T-Pocket-[A-Za-z0-9]+",
        r"\btiiny-(?:octo|ant|box)\b",
    ]
    for pat in estate_patterns:
        match = re.search(pat, JS_TEXT, re.IGNORECASE)
        assert not match, f"Found hardcoded estate identifier '{match.group(0)}' in JS"
