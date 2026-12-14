"""The ONE place a configuration file is written.

**Why this is a file and not a call into the gateway.** The setup
wizard, the doctor, the control panel and the CLI all change the same
file, and they used to each carry their own idea of how to write it:
the wizard wrote the file with a plain ``json.dump`` (so a crash
mid-write left a truncated config, which takes every target down), the
gateway wrote it with a backup copy and a plain write, and the panel
wrote it through a third path. Three writers means three answers to
"what happens when the disk is full", and the worst one wins.

So there is one writer now, and it is this module:

* **Atomic.** The new content goes to a temporary file in the SAME
  directory and is then renamed over the old one. A rename on the same
  filesystem is atomic, so a reader sees either the whole old file or
  the whole new one, never half of each.
* **Backed up.** The previous content is copied to ``<name>.bak``
  before the rename, so the last good configuration is always there.
* **Rollback-able.** ``restore_from_backup`` puts the backup back. The
  backup is a real file, not a promise.
* **Validated before it is written.** A change that cannot be applied
  is refused, and the file on disk is left exactly as it was.

**What this module does not do.** It does not decide what a setting
means - that is the mesh's business - and it never prints a credential.
The values it writes are configuration; the secrets they name live in
the environment file, and this module does not read that file except
through the one function that needs to change a value in it.

**Stdlib only.** The project ships with no runtime dependencies and
that claim is checked by the publisher.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path


#: The suffix appended to a config file's name for its backup.
BACKUP_SUFFIX = ".bak"


def read_config(path) -> dict:
    """Read a configuration file. A missing file is an empty document.

    A file that does not parse is an ERROR, not an empty document: an
    empty document would look like a fresh install, and the next write
    would overwrite a configuration the operator still has.
    """
    p = Path(path).expanduser()
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("cannot read %s: %s" % (p, exc)) from None
    if not isinstance(raw, dict):
        raise ValueError("%s does not contain a configuration object" % p)
    return raw


def backup_path(path) -> Path:
    """Where the backup of *path* lives."""
    p = Path(path).expanduser()
    return p.with_name(p.name + BACKUP_SUFFIX)


def atomic_write_json(path, doc, *, keep_backup: bool = True) -> dict:
    """Write *doc* to *path* atomically, keeping the old content.

    Returns ``{"ok": True, "path": ..., "backup": ...}`` or
    ``{"ok": False, "error": ...}``. The file is left untouched when
    the write fails.
    """
    p = Path(path).expanduser()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {"ok": False, "error": "cannot create %s: %s" % (p.parent, exc)}

    body = json.dumps(doc, indent=2) + "\n"

    # The backup is taken BEFORE the write, and it is a copy rather
    # than a rename: the old file must still be in place for the atomic
    # rename below.
    backup = ""
    if keep_backup and p.exists():
        backup = str(backup_path(p))
        try:
            shutil.copy2(p, backup)
        except OSError as exc:
            return {"ok": False, "error": "cannot back up %s: %s" % (p, exc)}

    tmp = ""
    try:
        handle, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp",
                                       dir=str(p.parent))
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
        # Same directory, so this is a rename and not a copy.
        os.replace(tmp, p)
        tmp = ""
    except OSError as exc:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return {"ok": False, "error": "cannot write %s: %s" % (p, exc)}

    return {"ok": True, "path": str(p), "backup": backup}


def restore_from_backup(path) -> dict:
    """Put the backup back over the config. Returns what it wrote."""
    p = Path(path).expanduser()
    bak = backup_path(p)
    if not bak.exists():
        return {"ok": False, "error": "no backup to restore at %s" % bak}
    try:
        body = bak.read_text(encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "error": "cannot read %s: %s" % (bak, exc)}
    return atomic_write_json(p, json.loads(body), keep_backup=False)


def apply_config(path, mutate, *, validator=None, keep_backup: bool = True) -> dict:
    """Change a configuration through *mutate*, atomically and reversibly.

    *mutate* receives a COPY of the document and changes it in place. It
    is called on a copy so that a change which raises half way through
    cannot leave the document half-changed: the copy is discarded and
    the file on disk is untouched.

    *validator* is called with the changed copy before anything is
    written. If it returns a string, that string is the error and
    nothing is written.

    The result is ``{"ok": True, "config": {...}, "path": ...,
    "backup": ...}`` or ``{"ok": False, "error": ...}``.
    """
    try:
        current = read_config(path)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    import copy
    draft = copy.deepcopy(current)
    try:
        mutate(draft)
    except Exception as exc:  # noqa: BLE001 - a failed change is a refusal
        return {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc)}

    if validator is not None:
        problem = validator(draft)
        if problem:
            return {"ok": False, "error": problem}

    written = atomic_write_json(path, draft, keep_backup=keep_backup)
    if not written.get("ok"):
        return written
    written["config"] = draft
    return written


# --------------------------------------------------------------------------
# The documents the change functions operate on
#
# These are pure functions over a configuration document. They do not
# read or write anything, which is what makes them testable without a
# filesystem and safe to use from more than one place.
# --------------------------------------------------------------------------

def target_spec(doc: dict, target_id: str):
    """One target's spec from *doc*, or None."""
    targets = doc.get("targets")
    if not isinstance(targets, dict):
        return None
    spec = targets.get(target_id)
    return spec if isinstance(spec, dict) else None


def set_target_enabled(doc: dict, target_id: str, enabled: bool) -> None:
    """Switch one target on or off. Raises if the target is not there."""
    targets = doc.get("targets")
    if not isinstance(targets, dict) or target_id not in targets:
        raise KeyError("no target named %r in the config" % target_id)
    spec = targets[target_id]
    if not isinstance(spec, dict):
        raise ValueError("target %r is not an object" % target_id)
    spec["enabled"] = bool(enabled)


def remove_target(doc: dict, target_id: str) -> None:
    """Remove one target. Raises if the target is not there."""
    targets = doc.get("targets")
    if not isinstance(targets, dict) or target_id not in targets:
        raise KeyError("no target named %r in the config" % target_id)
    del targets[target_id]


def upsert_target(doc: dict, target_id: str, spec: dict) -> None:
    """Add a target, or replace the spec of one that is already there."""
    targets = doc.get("targets")
    if not isinstance(targets, dict):
        targets = {}
        doc["targets"] = targets
    existing = targets.get(target_id)
    merged = dict(existing) if isinstance(existing, dict) else {}
    merged.update(spec)
    targets[target_id] = merged


# --------------------------------------------------------------------------
# The environment file: where a credential's VALUE lives
#
# The configuration names the credential by the NAME of an environment
# variable. The value lives in the environment file. Changing a value
# therefore means changing that file, and the value must never come
# back out of it.
# --------------------------------------------------------------------------

def env_value_present(env_path, name: str) -> bool:
    """Is a value set for *name* in the environment file? A yes or no.

    The value itself is not read, not returned, and not logged. A
    credential's presence is a fact the panel needs; the credential is
    not.
    """
    p = Path(env_path).expanduser()
    if not p.exists():
        return False
    try:
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            if key.strip() == name:
                return bool(value.strip().strip('"').strip("'"))
    except OSError:
        return False
    return False


def set_env_value(env_path, name: str, value: str) -> dict:
    """Set one value in the environment file, keeping everything else.

    The value is written and is never returned. A name that is not a
    plain environment variable name is refused, because a name with a
    newline in it would put a second line into the file that reads as
    a different variable.
    """
    name = str(name or "").strip()
    if not name:
        return {"ok": False, "error": "a credential needs a name"}
    if not all(ch.isalnum() or ch == "_" for ch in name):
        return {"ok": False,
                "error": "a credential name may only hold letters, digits "
                         "and underscores"}
    if "\n" in value or "\r" in value:
        return {"ok": False, "error": "a credential value may not hold a newline"}

    p = Path(env_path).expanduser()
    lines = []
    if p.exists():
        try:
            lines = p.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            return {"ok": False, "error": "cannot read %s: %s" % (p, exc)}

    quoted = value
    if quoted.startswith(("'", '"')) and quoted.endswith(("'", '"')) \
            and len(quoted) > 1:
        quoted = quoted[1:-1]
    replaced = False
    out = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key == name:
                out.append("%s=%s" % (name, quoted))
                replaced = True
                continue
        out.append(line)
    if not replaced:
        out.append("%s=%s" % (name, quoted))

    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        handle, tmp = tempfile.mkstemp(prefix=p.name + ".", suffix=".tmp",
                                       dir=str(p.parent))
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            fh.write("\n".join(out) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, p)
        os.chmod(p, 0o600)
    except OSError as exc:
        return {"ok": False, "error": "cannot write %s: %s" % (p, exc)}

    return {"ok": True, "path": str(p), "name": name, "replaced": replaced}
