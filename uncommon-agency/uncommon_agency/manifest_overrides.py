"""The operator's own curation, kept OUT of the package files.

**Why this is a file and not an edit.** The shipped manifest is the
default. An operator who wants a different model for a class, a
different order, or a model out of a class entirely must be able to
say so without editing files that an upgrade will overwrite - and
without a fork.

**Where it lives.** Next to the mesh's configuration, in the
configuration directory the operator already owns. So it survives a
package upgrade the same way the config does.

**What it can say.**

- ``categories``: a class's ordered candidates, replacing the shipped
  ones. This is how an operator recategorises and reorders.
- ``drop_categories``: classes to remove.
- ``disable``: models to drop from every class.

**What it cannot do.** It cannot add a model the devices do not have -
a candidate is only ever offered where the live catalogue says the
device can serve it. The override says what a model is FOR; the
device says whether it is here.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

#: The file's name inside the configuration directory.
OVERRIDES_FILENAME = "manifest_overrides.json"


def overrides_path(config_dir=None) -> Path:
    """Where the operator's curation lives.

    Uses the mesh's own configuration directory by default, so the
    override sits beside the config it modifies and travels with it.
    """
    if config_dir:
        return Path(config_dir).expanduser() / OVERRIDES_FILENAME
    try:
        from . import config_paths
    except Exception:
        return Path.home() / ".hermes" / "mesh" / OVERRIDES_FILENAME
    try:
        base = config_paths.current_dir()
    except Exception:
        base = Path.home() / ".hermes" / "mesh"
    return Path(base).expanduser() / OVERRIDES_FILENAME


def load(config_dir=None) -> dict:
    """The operator's curation, or an empty one.

    **A broken override file is not a crash and not a guess.** It is
    reported as empty, and the file's problem is stated on stderr - so
    a typo in the JSON cannot silently change what the mesh offers.
    The shipped manifest applies, which is the safe default.
    """
    path = overrides_path(config_dir)
    try:
        if not path.exists():
            return {}
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        try:
            import sys
            sys.stderr.write(
                "[mesh:manifest] ignoring %s: %s\n"
                % (path, exc))
        except Exception:
            pass
        return {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    cats = raw.get("categories")
    if isinstance(cats, dict):
        clean = {}
        for name, models in cats.items():
            if isinstance(models, list):
                clean[str(name)] = [str(m) for m in models if isinstance(m, str)]
        out["categories"] = clean
    for key in ("drop_categories", "disable"):
        value = raw.get(key)
        if isinstance(value, list):
            out[key] = [str(v) for v in value if isinstance(v, str)]
    return out


def save(overrides: dict, config_dir=None) -> str:
    """Write the operator's curation. Returns the path written."""
    path = overrides_path(config_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(overrides or {}, indent=2) + "\n",
                    encoding="utf-8")
    return str(path)


def clear(config_dir=None) -> str:
    """Remove the operator's curation, so the shipped manifest applies."""
    path = overrides_path(config_dir)
    try:
        os.unlink(path)
    except OSError:
        pass
    return str(path)


def reset_category(category: str, config_dir=None) -> dict:
    """Reset a single category to shipped defaults."""
    data = load(config_dir)
    if "categories" in data and category in data["categories"]:
        data["categories"].pop(category, None)
        if not data["categories"]:
            data.pop("categories", None)
    if "drop_categories" in data and category in data["drop_categories"]:
        data["drop_categories"] = [c for c in data["drop_categories"] if c != category]
        if not data["drop_categories"]:
            data.pop("drop_categories", None)
    save(data, config_dir)
    return data


def set_category_models(category: str, models: list[str], config_dir=None) -> dict:
    """Set the ordered candidates for a category."""
    data = load(config_dir)
    cats = data.setdefault("categories", {})
    cats[category] = [str(m).strip() for m in models if str(m).strip()]
    # Ensure it's not marked as dropped
    if "drop_categories" in data and category in data["drop_categories"]:
        data["drop_categories"] = [c for c in data["drop_categories"] if c != category]
    save(data, config_dir)
    return data


def add_model_to_category(category: str, model: str, config_dir=None) -> dict:
    """Add a model to a category if not already present."""
    data = load(config_dir)
    cats = data.setdefault("categories", {})
    current = cats.get(category)
    if current is None:
        try:
            from . import manifest as M
            current = list(M.models_for(category))
        except Exception:
            current = []
    if model not in current:
        current.append(model)
    cats[category] = current
    save(data, config_dir)
    return data


def remove_model_from_category(category: str, model: str, config_dir=None) -> dict:
    """Remove a model from a category."""
    data = load(config_dir)
    cats = data.setdefault("categories", {})
    current = cats.get(category)
    if current is None:
        try:
            from . import manifest as M
            current = list(M.models_for(category))
        except Exception:
            current = []
    current = [m for m in current if m != model]
    cats[category] = current
    save(data, config_dir)
    return data
