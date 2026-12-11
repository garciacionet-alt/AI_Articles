#!/usr/bin/env python3
"""Which of the router's tier models can the Tiiny actually serve?

A Tiiny serves only what is RESIDENT. If the delegation router picks a
tier model that is merely downloaded, the device answers 'not a valid
model ID'.
"""
import sys
from pathlib import Path

# The router's tier table. The canonical copy is the routing skill's
# plugin; a Hermes install may also carry one. The install path changes
# with every Hermes update, so it is looked up rather than written down.
CANDIDATES = [
    Path.home() / ".hermes" / "skills" / "mlops" / "tiiny-model-routing" / "plugin",
    Path.home() / ".hermes" / "shared-skills" / "tiiny-model-routing" / "plugin",
    Path(__file__).resolve().parent.parent / "skills" / "tiiny-model-routing" / "plugin",
]
for base in Path.home().glob(".hermes/installs/*/environments/*/workspace/plugins/delegation/tiiny-router"):
    CANDIDATES.append(base)

T = next((c / "tiers.py" for c in CANDIDATES if (c / "tiers.py").exists()), None)
if T is None:
    raise SystemExit("cannot find the router's tiers.py; looked in:\n  "
                     + "\n  ".join(str(c) for c in CANDIDATES))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(T.parent))
import mesh as M  # noqa: E402

import tiers  # noqa: E402

print("=== router provider ===")
print("  TIINY_PROVIDER:", getattr(tiers, "TIINY_PROVIDER", "?"))

m = M.Mesh.load()
ant = m.by_id["tiiny-a"]
st = M.catalogue(ant)
state = {r["model_id"]: r.get("status") for r in st["models"]}
resident = {k for k, v in state.items() if v == "running"}

print()
print("=== the router's tier models vs the ant's state ===")
print(f"  {'model':46s} {'state':16s} servable?")
names = set()
choices = getattr(tiers, "TIER_CHOICES", {}) or {}
for tier, entries in choices.items():
    for entry in entries:
        name = entry[0] if isinstance(entry, (list, tuple)) else entry
        names.add(name)

for name in sorted(names):
    s = state.get(name, "not in the store")
    ok = "yes" if s == "running" else ("needs a load" if s == "downloaded" else "NO")
    print(f"  {name:46s} {s:16s} {ok}")

bad = [n for n in names if state.get(n) != "running"]
print()
print(f"  {len(names) - len(bad)}/{len(names)} tier models are servable right now")
if bad:
    print("  NOT servable right now:")
    for n in sorted(bad):
        print(f"    {n}  ({state.get(n)})")

print()
print("=== does the router load the model it picks? ===")
src = T.read_text()
for probe in ("lifecycle", "start", "/api/v1/models", "load", "tiiny_ctl"):
    print(f"  {probe:20s} mentioned in tiers.py: {probe in src}")
init = (T.parent / "__init__.py").read_text()
for probe in ("lifecycle", "start", "/api/v1/models", "tiiny_ctl", "unload"):
    print(f"  {probe:20s} mentioned in __init__.py: {probe in init}")
