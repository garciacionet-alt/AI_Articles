#!/usr/bin/env python3
"""Test reservation preflight in TiinyMeshRouter._pick_box.

Scenarios:
  1. 'ant' reserved by another agent, choosing between ant/octo → selects 'octo'.
  2. 'ant' reserved by us → selects 'ant'.
  3. Both reserved by another agent → returns None / falls back cleanly.

Strategy:
  Patch _pick_box internals (mesh_availability and agent_identity) so the
  test controls the mesh response without touching a real device or mesh
  gateway.  We monkey-patch the module-level functions inside the plugin
  so the existing code path — mesh → reserved_elsewhere → skip → pick — is
  exercised exactly as production would run it.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path
from unittest.mock import patch, MagicMock

# ---------------------------------------------------------------------------
# Stub for agent.delegation_provider so this test is importable without
# a real hermes-agent installation.  The tests only exercise _pick_box,
# so the stub needs the names to exist, not to behave.
# ---------------------------------------------------------------------------
if "agent" not in sys.modules:
    _agent_mod = types.ModuleType("agent")
    sys.modules["agent"] = _agent_mod

if "agent.delegation_provider" not in sys.modules:
    _dp = types.ModuleType("agent.delegation_provider")
    _dp.DelegationProvider = type("DelegationProvider", (), {})
    _dp.DelegationRouteError = type("DelegationRouteError", (Exception,), {})
    sys.modules["agent.delegation_provider"] = _dp


# --- Path setup: derive plugin dir from this file ---
HERE = Path(__file__).resolve().parent
PLUGIN_DIR = HERE.parent / "plugin"
sys.path.insert(0, str(PLUGIN_DIR))

# ---------------------------------------------------------------------------
# Minimal mock tiers module so the plugin loader can import it.
# ---------------------------------------------------------------------------

_mocker_tiers = types.ModuleType("tiiny_router_tiers")

_mocker_tiers.BOXES = {
    "ant": {
        "base_url": "http://198.51.100.198/v1",
        "host": "http://198.51.100.198",
        "provider": "custom:tiiny",
        "key_env": "TIINY_API_KEY",
        "mesh_target": "tiiny-ant",
    },
    "octo": {
        "base_url": "http://198.51.100.192/v1",
        "host": "http://198.51.100.192",
        "provider": "custom:tiiny2",
        "key_env": "TIINY_API_KEY_2",
        "mesh_target": "tiiny-octo",
    },
}
_mocker_tiers.DEFAULT_BOX = "ant"
_mocker_tiers.TIINY_BASE_URL = "http://198.51.100.198/v1"
_mocker_tiers.TIINY_HOST = "http://198.51.100.198"
_mocker_tiers.TIINY_PROVIDER = "custom:tiiny"
_mocker_tiers.VALID_TIERS = (
    "code", "draft", "general", "index", "research", "browser"
)
_mocker_tiers.GENERALIST = "Qwen/Qwen3.6-35B-A3B"
_mocker_tiers.TIER_MODEL = {
    "code": "Qwen/Qwen3.6-35B-A3B",
    "draft": "Qwen/Qwen3.5-9B",
    "general": "Qwen/Qwen3.6-35B-A3B",
    "index": "openai/gpt-oss-20b",
    "research": "InternScience/Sage-A1.5-Turbo",
    "browser": "Qwen/Qwen3.8-27B",
}
_mocker_tiers.TIER_CHOICES = {
    "research": (
        ("InternScience/Sage-A1.5-Turbo", 48, 262144),
        ("endless-frontier/BigBang-v1-Turbo", 54, 131072),
    ),
    "index": (("openai/gpt-oss-20b", 27, 131072),),
    "code": (
        ("Qwen/Qwen3.6-35B-A3B", 47, 262144),
        ("deepreinforce-ai/Ornith-1.0-35B", 50, 131072),
        (
            "Qwen/Qwen3-Coder-30B-A3B-Instruct-Turbo",
            55,
            65536,
        ),
        ("Qwen/Qwen3-Coder-Next", 94, 131072),
    ),
    "browser": (("Qwen/Qwen3.8-27B", 52, 262144),),
    "draft": (("Qwen/Qwen3.5-9B", 29, 131072),),
    "general": (("Qwen/Qwen3.6-35B-A3B", 47, 262144),),
}
_mocker_tiers.SHAPE_SIGNALS = (
    (
        "research",
        (
            "research",
            "literature",
            "survey",
            "investigate",
            "find sources",
            "web search",
            "search the web",
            "literature review",
            "deep dive",
            "competitive analysis",
            "market analysis",
            "sweep the",
        ),
    ),
    (
        "index",
        (
            "index",
            "indexing",
            "inventory",
            "classify",
            "classify every",
            "categorize",
            "catalog",
            "catalogue",
            "list every file",
            "walk the",
            "enumerate",
            "manifest",
            "tag every",
            "bulk",
            "batch classify",
        ),
    ),
    (
        "browser",
        (
            "browser",
            "click through",
            "web ui",
            "web page",
            "fill in the form",
            "navigate the site",
            "screenshot the",
            "scrape the page",
            "automate the browser",
        ),
    ),
    (
        "code",
        (
            "code",
            "refactor",
            "implement",
            "write a function",
            "bug",
            "debug",
            "fix the",
            "compile",
            "unit test",
            "patch the",
            "repository",
            "repo",
            "module",
            "script that",
            "shell script",
            "migrate the schema",
        ),
    ),
    (
        "draft",
        (
            "draft",
            "summar",
            "rewrite",
            "rephrase",
            "bullet",
            "outline",
            "condense",
            "shorten",
            "proofread",
            "reword",
            "tl;dr",
            "summarise",
        ),
    ),
)

sys.modules["tiiny_router_tiers"] = _mocker_tiers

# Also block the real tiers.py from loading (it reads hermes_cli config)
_real_tiers_path = PLUGIN_DIR / "tiers.py"
_mocker_spec = MagicMock()
_mocker_spec.loader = None
import importlib.util as _imp_util
_orig_spec_from = _imp_util.spec_from_file_location


def _block_real_tiers(name, *args, **kwargs):
    if name == "tiiny_router_tiers":
        return (
            _imp_util.module_from_spec(_mocker_spec) if _mocker_spec else None
        )
    return _orig_spec_from(name, *args, **kwargs)


# Now import the plugin under test
import __init__ as router  # noqa: E402

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_availability(reserved_by_map):
    """Build the output of mesh_availability() — a dict keyed by device name.

    reserved_by_map: { device_name (e.g. 'tiiny-ant'): 'agent-id' | None }
    None or missing key means not reserved.
    """
    result = {}
    for device, by in reserved_by_map.items():
        row = {"device": device}
        if by:
            row["reserved_by"] = by
        result[device] = row
    return result


def run_test(name, agent, availability):
    """Call _pick_box with mocked agent_identity and mesh_availability.

    Returns the box name the router chose, or None on error.
    """
    router._residency_cache.clear()

    with (
        patch.object(router, "agent_identity", return_value=agent),
        patch.object(router, "mesh_availability", return_value=availability),
        patch.object(router, "resident_models", return_value=frozenset([router.GENERALIST])),
    ):
        try:
            return router._pick_box("code")
        except Exception as exc:
            import traceback

            traceback.print_exc()
            return f"ERROR: {exc}"


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_1_ant_reserved_by_other_agent_picks_octo():
    """ant reserved by 'other-agent' → pick octo."""
    router._residency_cache.clear()
    result = run_test(
        "test_1",
        "our-agent",
        make_availability({"tiiny-ant": "other-agent"}),
    )
    assert result == "octo"


def test_2_ant_reserved_by_us_picks_ant():
    """ant reserved by 'our-agent' → pick ant."""
    router._residency_cache.clear()
    result = run_test(
        "test_2",
        "our-agent",
        make_availability({"tiiny-ant": "our-agent"}),
    )
    assert result == "ant"


def test_3_both_reserved_by_other_agent_falls_back_to_ant():
    """both reserved by other → falls back to ant."""
    router._residency_cache.clear()
    result = run_test(
        "test_3",
        "our-agent",
        make_availability(
            {"tiiny-ant": "other-agent", "tiiny-octo": "other-agent"}
        ),
    )
    assert result == "ant"


def test_4_no_reservations_picks_default_ant():
    """no reservations → default box (ant)."""
    router._residency_cache.clear()
    result = run_test(
        "test_4",
        "our-agent",
        make_availability({}),
    )
    assert result == "ant"


def test_5_neither_ours_both_reserved_by_rivals_falls_back():
    """neither ours, both reserved → ant (mesh handles)."""
    router._residency_cache.clear()
    result = run_test(
        "test_5",
        "my-agent",
        make_availability(
            {"tiiny-ant": "rival-1", "tiiny-octo": "rival-2"}
        ),
    )
    assert result == "ant"


def test_6_octo_reserved_by_us_ant_by_rival_picks_octo():
    """octo reserved by us, ant by rival → pick octo."""
    router._residency_cache.clear()
    result = run_test(
        "test_6",
        "our-agent",
        make_availability(
            {"tiiny-octo": "our-agent", "tiiny-ant": "rival"}
        ),
    )
    assert result == "octo"


# ---------------------------------------------------------------------------
# Standalone runner
# ---------------------------------------------------------------------------

def main():
    """Run the 6 scenarios and print results for standalone execution."""
    scenarios = [
        (
            "ant reserved by 'other-agent' → pick octo",
            "our-agent",
            make_availability({"tiiny-ant": "other-agent"}),
            "octo",
        ),
        (
            "ant reserved by 'our-agent' → pick ant",
            "our-agent",
            make_availability({"tiiny-ant": "our-agent"}),
            "ant",
        ),
        (
            "both reserved by other → falls back to ant",
            "our-agent",
            make_availability(
                {"tiiny-ant": "other-agent", "tiiny-octo": "other-agent"}
            ),
            "ant",
        ),
        (
            "no reservations → default box (ant)",
            "our-agent",
            make_availability({}),
            "ant",
        ),
        (
            "both reserved → ant (mesh handles)",
            "my-agent",
            make_availability(
                {"tiiny-ant": "rival-1", "tiiny-octo": "rival-2"}
            ),
            "ant",
        ),
        (
            "octo reserved by us, ant by rival → pick octo",
            "our-agent",
            make_availability(
                {"tiiny-octo": "our-agent", "tiiny-ant": "rival"}
            ),
            "octo",
        ),
    ]
    passed = 0
    failed = 0
    for label, agent, avail, expected in scenarios:
        result = run_test(label, agent, avail)
        if result == expected:
            print(f"  PASS: {label}")
            passed += 1
        else:
            print(f"  FAIL: {label}")
            print(f"    expected: {expected!r}")
            print(f"    actual:   {result!r}")
            failed += 1
    print()
    print(f"Results: {passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
