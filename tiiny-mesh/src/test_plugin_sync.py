#!/usr/bin/env python3
"""Every installed copy of the router plugin must be the same file.

The native Vault tools live in the tiiny-model-routing plugin. That
plugin is installed in several places, and the copy the agent LOADS is
not the copy a person edits: the agent loads the bundled backend in
the Hermes install, while the skill folder is a second install
location, and so are the shared-skills folder and each per-environment
workspace.

So a change that reaches the skill folder alone leaves the running
agent exactly as it was - with the tool simply absent, which reads like
"not implemented" rather than "not synced". This test fails on that
drift instead of letting it pass unnoticed.

It skips where the copies are not installed, so it is harmless on a
machine that has never run Hermes.
"""
import hashlib
import importlib.util
import sys
from pathlib import Path

import pytest

# The vault source. The router plugin lives with the routing skill.
CANONICAL = (Path(__file__).resolve().parent.parent / "skills"
             / "tiiny-model-routing" / "plugin" / "__init__.py")

# Every other place the same file is installed.
INSTALLED = [
    Path.home() / ".hermes" / "skills" / "tiiny-model-routing" / "plugin" / "__init__.py",
    Path.home() / ".hermes" / "skills" / "mlops" / "tiiny-model-routing" / "plugin" / "__init__.py",
    Path.home() / ".hermes" / "shared-skills" / "tiiny-model-routing" / "plugin" / "__init__.py",
    Path.home() / ".hermes" / "hermes-agent" / "plugins" / "delegation"
    / "tiiny-mesh-router" / "__init__.py",
]


def _workspace_copies():
    home = Path.home()
    if not (home / ".hermes" / "installs").exists():
        return []
    return sorted(home.glob(".hermes/installs/*/environments/*/workspace/"
                            "plugins/delegation/tiiny-mesh-router/__init__.py"))


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _copies():
    return [p for p in INSTALLED + _workspace_copies() if p.exists()]


def _import_plugin(path):
    """Import the plugin, standing in the Hermes runtime if it is absent.

    The plugin inherits from Hermes' own delegation base classes. Inside
    the runtime they are there; in a plain test process they are not, so
    a minimal stand-in is installed for the import and taken back out
    afterwards.
    """
    def _load():
        spec = importlib.util.spec_from_file_location("router_plugin_under_test", path)
        if spec is None or spec.loader is None:
            raise ImportError("no loader for the plugin")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    try:
        return _load()
    except ImportError:
        pass

    import types

    class DelegationProvider:
        def __init__(self, *args, **kwargs):
            pass

    class DelegationRouteError(Exception):
        pass

    agent_mod = types.ModuleType("agent")
    provider_mod = types.ModuleType("agent.delegation_provider")
    provider_mod.DelegationProvider = DelegationProvider
    provider_mod.DelegationRouteError = DelegationRouteError
    agent_mod.delegation_provider = provider_mod

    saved = {name: sys.modules.get(name) for name in ("agent", "agent.delegation_provider")}
    sys.modules["agent"] = agent_mod
    sys.modules["agent.delegation_provider"] = provider_mod
    try:
        return _load()
    finally:
        for name, previous in saved.items():
            if previous is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous


def test_the_canonical_plugin_source_exists():
    if not CANONICAL.exists():
        pytest.skip("the routing skill is not installed here")
    assert CANONICAL.exists()


def test_every_installed_copy_is_the_canonical_file():
    """A copy that differs is a copy the agent may be running instead."""
    if not CANONICAL.exists():
        pytest.skip("the routing skill is not installed here")
    copies = _copies()
    if not copies:
        pytest.skip("no installed copies to compare")
    want = _digest(CANONICAL)
    drifted = [(str(p), _digest(p)) for p in copies if _digest(p) != want]
    assert not drifted, (
        "the router plugin has drifted between copies:\n"
        + "\n".join(f"  {p}  {d}" for p, d in drifted)
        + f"\ncanonical: {CANONICAL}  {want}"
    )


def test_the_bundled_copy_registers_the_vault_tools():
    """The copy inside the agent install is the one that loads.

    It must register the Vault tools, and it must not be the copy that
    only the skill folder has.
    """
    bundled = Path.home() / ".hermes" / "hermes-agent" / "plugins" / "delegation" \
        / "tiiny-mesh-router" / "__init__.py"
    if not bundled.exists():
        pytest.skip("the bundled plugin is not installed here")

    spec = importlib.util.spec_from_file_location("router_plugin_under_test", bundled)
    if spec is None or spec.loader is None:
        pytest.fail("the bundled plugin has no loader")
    module = _import_plugin(bundled)
    if module is None:
        pytest.fail("the bundled plugin does not import")

    class _Ctx:
        def __init__(self):
            self.tools = []

        def register_tool(self, **kwargs):
            self.tools.append(kwargs.get("name"))

        def register_delegation_provider(self, provider):
            pass

    ctx = _Ctx()
    module.register(ctx)
    assert "tiiny_vault_retrieve" in ctx.tools, (
        f"the bundled plugin registers {ctx.tools} - the Vault tools are "
        "missing from the copy the agent actually loads"
    )


def test_every_tool_schema_carries_a_description_and_parameters():
    """A schema without them registers a tool the model cannot call.

    The registry builds an OpenAI-shaped tool definition from the schema
    dict it was handed: ``{**entry.schema, "name": ...}``. A schema
    written as bare JSON Schema ({"type", "properties", "required"})
    therefore produces a definition with no description and no
    parameters, and the tool shows up in the catalog as a name with
    nothing to say what it does or what it takes.

    That is a silent failure: the tool loads, the call succeeds, and a
    model reading the catalog has no reason to call it and no idea what
    to pass. The wrapped form - {"name", "description", "parameters"} -
    is what the built-in tools use.
    """
    bundled = Path.home() / ".hermes" / "hermes-agent" / "plugins" / "delegation" \
        / "tiiny-mesh-router" / "__init__.py"
    if not bundled.exists():
        pytest.skip("the bundled plugin is not installed here")

    module = _import_plugin(bundled)
    if module is None:
        pytest.fail("the bundled plugin does not import")

    names = [n for n in dir(module) if n.endswith("SCHEMA")]
    assert names, "the plugin defines no schema constants"

    for const in names:
        schema = getattr(module, const)
        assert isinstance(schema, dict), f"{const} is not a dict"
        for key in ("name", "description", "parameters"):
            assert key in schema, (
                f"{const} has no {key!r} - keys are {sorted(schema)}. A tool "
                "schema must be {'name', 'description', 'parameters'}, not bare "
                "JSON Schema, or the registry emits a tool definition with no "
                "description and no parameters."
            )
        assert schema["description"], f"{const} has an empty description"
        params = schema["parameters"]
        assert params.get("type") == "object", (
            f"{const}['parameters'] is not a JSON Schema object: {params!r}"
        )
        assert "properties" in params, (
            f"{const}['parameters'] has no properties: {params!r}"
        )


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v"]))
