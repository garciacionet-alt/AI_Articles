#!/usr/bin/env python3
"""Does the delegation router now pick a model the device can actually serve?

This is the check that would have caught the bug: every model the router
can choose must be servable by the box the request goes to.
"""
import os
import sys
from pathlib import Path

for line in Path(os.path.expanduser("~/.hermes/.env")).read_text().splitlines():
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

PLUGIN = Path("/Users/you/Library/Documents/clouddocs/<vault>/projects"
              "/skills/tiiny-model-routing/plugin")
sys.path.insert(0, str(PLUGIN))
sys.path.insert(0, "/Users/you/Library/Documents/clouddocs/<vault>/projects/UncommonAgency")
import importlib.util  # noqa: E402
import types  # noqa: E402

# The plugin imports Hermes's own `agent` package for its base class and
# error type. Stub them: the routing logic under test does not use them,
# and the Hermes install is not importable from a plain script.
_stub = types.ModuleType("agent")
_stub_dp = types.ModuleType("agent.delegation_provider")


class DelegationProvider:  # noqa: D101 - stub
    pass


class DelegationRouteError(Exception):  # noqa: D101 - stub
    pass


_stub_dp.DelegationProvider = DelegationProvider
_stub_dp.DelegationRouteError = DelegationRouteError
_stub.delegation_provider = _stub_dp
sys.modules.setdefault("agent", _stub)
sys.modules.setdefault("agent.delegation_provider", _stub_dp)

# the plugin directory is "tiiny-router", which is not a module name
_spec = importlib.util.spec_from_file_location("tiiny_router", PLUGIN / "__init__.py")
R = importlib.util.module_from_spec(_spec)
sys.modules["tiiny_router"] = R
_spec.loader.exec_module(R)
import mesh as M  # noqa: E402

print("=== what the router resolves to ===")
print(f"  TIINY_BASE_URL: {R.TIINY_BASE_URL}")
print(f"  TIINY_HOST    : {getattr(R, 'TIINY_HOST', '(not re-exported)')}")
print(f"  TIINY_PROVIDER: {getattr(R, 'TIINY_PROVIDER', '?')}")

resident = R.resident_models()
print(f"  resident_models() -> {sorted(resident) if resident is not None else None}")

m = M.Mesh.load()
ant = m.by_id["tiiny-a"]
st = M.catalogue(ant)
state = {r["model_id"]: r.get("status") for r in st["models"]}

print()
print("=== every tier's choice, and whether the device can serve it ===")
print(f"  {'tier':14s} {'model':46s} servable")
bad = []
for tier in sorted(R.VALID_TIERS):
    try:
        model, label = R.choose_model(tier, "")
    except Exception as e:
        print(f"  {tier:14s} ERROR {e}")
        continue
    s = state.get(model, "not in the store")
    ok = s == "running"
    if not ok:
        bad.append((tier, model, s))
    print(f"  {tier:14s} {model:46s} {'yes' if ok else 'NO (' + s + ')'}   [{label}]")

print()
if bad:
    print(f"  {len(bad)} tier(s) would produce an unservable request:")
    for tier, model, s in bad:
        print(f"    {tier}: {model} ({s})")
else:
    print("  every tier resolves to a model the device can serve right now")

print()
print("=== and with the residency lookup broken (the old failure mode) ===")
R._residency_cache = None
import urllib.request
_real = urllib.request.urlopen


def _boom(*a, **k):
    raise OSError("simulated timeout")


urllib.request.urlopen = _boom
try:
    for tier in sorted(R.VALID_TIERS):
        model, label = R.choose_model(tier, "")
        s = state.get(model, "not in the store")
        print(f"  {tier:14s} -> {model:46s} {'servable' if s == 'running' else 'NOT SERVABLE (' + s + ')'}")
finally:
    urllib.request.urlopen = _real
    R._residency_cache = None
