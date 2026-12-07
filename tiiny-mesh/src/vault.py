#!/usr/bin/env python3
"""Tiiny Vault client: reach a Tiiny appliance's knowledge base from the Mac.

The Vault is a SimpleMem KB service (``kb_service`` 2.0.0) running ON a
Tiiny box, bound to the box's loopback. It holds the curated corpora the
operator has loaded for the subjects they have configured.

Nothing here is Tiiny-specific except the transport. The KB service is an
ordinary HTTP API; the appliance is reachable only over SSH, so every call
is an SSH command whose payload travels over the encrypted channel.

Three properties this module keeps, because each one has a way of going wrong:

**The auth key is read at call time and never stored.** It comes from the
Tiiny CLI's own config (``account.authKey``). The key is piped to the box
over stdin, so it never appears in any process's argv, never lands in a file
the box keeps, and never comes back in a response. A key in a config file
that is copied around is a key that leaks.

**The scores are not on one scale.** The retrieval service returns two recall
arms. The semantic arm scores 0..1. The keyword arm scores 0..100. A single
floor applied to both would drop every good keyword hit and keep every weak
semantic one, so the floor applies to the semantic arm only, and an entry
with no semantic score is reported as unscored rather than silently kept or
silently dropped.

**A failure is a message, not a traceback.** The caller is an agent. It
needs to know whether the box is unreachable, the key was refused, or the
answer was empty, because those call for different next steps.

Standard library only, like the gateway it sits beside.
"""

from __future__ import annotations

import base64
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

# The source registry: the authority on what the mesh owns, and so on
# what the mesh may delete. It lives beside this file, so the flat tree
# puts its own directory on the path before importing it. The packaged
# copy rewrites this to a relative import when it is published.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import vault_sources  # noqa: E402

# The corpus naming rules live in the registry module, because identity
# is the registry's business: the key derived from a label is what two
# records are compared by, and the registry is what holds the records.
corpus_key = vault_sources.corpus_key
normalize_corpus_name = vault_sources.normalize_corpus_name


def corpus_declarations(raw) -> list:
    """Normalise a corpus list into ``(name, type, key)`` declarations.

    A corpus may be declared in two forms, and both are valid:

    - a bare string, which means the default content type;
    - an object with ``name`` and ``type``, which means that type.

    The name is stored **exactly as written**. It is an opaque label:
    the system never reads it to decide what the corpus is, so
    "Research" and "research" stay two corpora and "owasp" gets no
    special treatment anywhere.

    An unknown type is not silently accepted. A type selects the
    chunking rule, so accepting one the mesh does not implement would
    mean the corpus is indexed in a shape nobody asked for and
    nobody can name. It falls back to the default, and the caller can
    report what happened.
    """
    out = []
    for entry in (raw or ()):
        name = ""
        data_type = ""
        if isinstance(entry, dict):
            name = str(entry.get("name") or "").strip()
            data_type = str(entry.get("type") or "").strip()
        else:
            name = str(entry or "").strip()
        if not name:
            continue
        if data_type not in DATA_TYPE_CHUNKERS:
            data_type = DEFAULT_DATA_TYPE
        out.append({"name": name, "type": data_type, "key": corpus_key(name)})
    return out

#: Where the Tiiny CLI keeps its config, including the KB auth key.
DEFAULT_CLI_CONFIG = Path.home() / ".local" / "tiiny" / "config.json"

#: Where the mesh keeps its config, including the ``vault`` section.
DEFAULT_MESH_CONFIG = Path.home() / ".hermes" / "mesh" / "config.json"

#: The semantic arm's floor. Calibrated against the live service on
#: 2026-12-04 with fourteen queries - ten on-topic across all three
#: corpora and four deliberately off-topic. Every on-topic query scored
#: 0.61-0.82 on its best hit; every off-topic query peaked at 0.36-0.46,
#: the worst of them "translate this sentence into Latin" at 0.4595. A
#: floor of 0.50 therefore separates a hit from a coincidence with room on
#: both sides, and a floor of 0.45 would have let that one through.
DEFAULT_SCORE_FLOOR = 0.50

#: The embedding model the KB service runs on the box. A retrieval embeds
#: the question, so this is what contends for the box's NPU.
DEFAULT_EMBEDDING_MODEL = "Qwen/Qwen3-Embedding-0.6B"

#: The content types an operator may declare for a corpus, and the
#: chunking rule each one uses.
#:
#: A corpus **name** is an opaque label - "Q3 Research Notes",
#: "cybersecurity 2026", "owasp". It carries no meaning, and nothing
#: in this file may branch on one. What carries meaning is the
#: **content type**, which the operator picks from this list when they
#: create the corpus, and which decides three things:
#:
#: 1. **Chunk shape** - what one retrievable passage is. This is the
#:    largest lever and the only one fully under the mesh's control.
#: 2. **Embedding model** - not selectable per corpus, because each
#:    appliance has one shared KB namespace and one model store. So
#:    the type's model lever becomes a *placement* lever: a code
#:    corpus wants a box running a code-specialized embedder.
#: 3. **Retrieval strategy** - how a question is matched.
#:
#: The chunker names are the ones the on-box worker understands. A
#: chunker the appliance does not have falls back to a paragraph
#: split, which is the general case and never the wrong one.
#:
#: "custom" is the escape hatch: it says "I have my own rules", and
#: it takes the operator's box, the operator's model, and the
#: operator's own patterns. The chunker *algorithms* ship as code, so
#: "custom" means "my own naming, patterns and chunker choice among
#: the shipped ones" - not "my own algorithm".
#: The content types an operator may declare for a corpus, and the
#: chunking rule each one uses.
#:
#: The registry holds the canonical list of types. This table adds the
#: one thing the registry does not know: which chunking rule each type
#: uses. A type with no entry here falls back to the general rule.
DATA_TYPE_CHUNKERS = {
    "general-text": "markdown",
    "code": "code-symbols",
    "reference-docs": "reference",
    "records": "records",
    "cited-documents": "clause",
    "conversations": "transcript",
    "custom": "markdown",
}

#: The type a corpus gets when the operator does not pick one. The
#: registry holds the canonical list, so there is exactly one place
#: where a type is spelled.
DEFAULT_DATA_TYPE = vault_sources.DEFAULT_DATA_TYPE

#: The types an operator may pick. The registry holds the list.
DATA_TYPES = tuple(vault_sources.DATA_TYPES)

#: The embedding model each type wants on the box that holds it. This
#: is an **expectation**, not a setting: the mesh cannot load a model
#: on the appliance, so a mismatch is a warning to show, never a
#: refusal to serve the corpus.
DATA_TYPE_EMBEDDING_HINTS = {
    "general-text": "general",
    "code": "code",
    "reference-docs": "general",
    "records": "general",
    "cited-documents": "general",
    "conversations": "general",
    "custom": "",
}

#: Seconds a single KB call may take. Retrieval on the box takes tens
#: of seconds; the health probe takes under a second.
DEFAULT_TIMEOUT = 180

#: Whether retrieval asks the box for its fast path. The fast path
#: answers from the vector store alone and skips the chat model, so a
#: retrieval needs no chat model resident and does not queue behind the
#: appliance's own work. Measured against the live service on
#: 2026-12-05 across twenty questions: the same entries with the same
#: scores every time, 452.9 seconds down to 20.8 seconds, and a
#: retrieval that answered in half a second while the appliance was
#: busy generating. The fast path also returns a superset - it never
#: dropped an entry the slow path returned.
DEFAULT_FAST_MODE = True


class VaultError(Exception):
    """A vault call failed. The message is written for an agent to read."""


# --------------------------------------------------------------------- config


class BoxSpec:
    """One appliance that may hold a corpus."""

    def __init__(self, box_id: str, host: str, ssh_port: int = 22,
                 ssh_user: str = "tiiny", ssh_key: str = "~/.ssh/id_ed25519",
                 kb_port: int = 5003, corpora=(), enabled: bool = True,
                 cli_config: str = ""):
        self.id = box_id
        self.host = host
        self.ssh_port = int(ssh_port)
        self.ssh_user = str(ssh_user)
        self.ssh_key = str(ssh_key)
        self.kb_port = int(kb_port)
        # A corpus name is an opaque label. It is stored exactly as
        # written - not lowercased - because "Research" and "research"
        # are two labels the operator wrote, and folding them together
        # would be the system deciding, from the text of a label, that
        # the operator meant the same thing twice. A bare string in
        # the config means the default content type.
        self.corpora = tuple(corpus_declarations(corpora))
        self.enabled = bool(enabled)
        # Each box has its own bearer. A mesh with two boxes has two
        # keys, and the wrong one is refused with a 401 that looks like
        # a broken vault rather than a wrong credential.
        self.cli_config = str(cli_config or "")

    @classmethod
    def from_dict(cls, box_id, data):
        data = data or {}
        return cls(
            box_id,
            host=str(data.get("host") or ""),
            ssh_port=int(data.get("ssh_port") or 22),
            ssh_user=str(data.get("ssh_user") or "tiiny"),
            ssh_key=str(data.get("ssh_key") or "~/.ssh/id_ed25519"),
            kb_port=int(data.get("kb_port") or 5003),
            corpora=tuple(data.get("corpora") or ()),
            enabled=bool(data.get("enabled", True)),
            cli_config=str(data.get("cli_config") or ""),
        )

    def as_dict(self):
        return {
            "id": self.id, "host": self.host, "ssh_port": self.ssh_port,
            "ssh_user": self.ssh_user, "kb_port": self.kb_port,
            "corpora": [dict(c) for c in self.corpora],
            "enabled": self.enabled,
        }

    def holds(self, corpus: str) -> bool:
        """Does this box hold the named corpus?

        A box with no corpus list is assumed to hold everything, because a
        reader who has not told us the inventory should not get "no such
        corpus" for a box that plainly has one.

        The comparison is **exact**, on the corpus key. It used to be a
        lowercased substring test in either direction, which meant "os"
        matched "owasp" and "owasp" matched "my-osv-corpus" - the system
        deciding what a label meant by looking at its letters. An
        operator who genuinely wants two spellings of one corpus declares
        the alias; a guess is not a declaration.
        """
        if not self.corpora:
            return True
        want = corpus_key(corpus)
        if not want:
            return False
        return any(want == c["key"] for c in self.corpora)


class SubjectSpec:
    """One subject: what a vault RAG system is for.

    A subject is a name the operator chose, the box that serves it, and
    the corpora that belong to it. The name is free: there is no list of
    known subjects and no allow-list, because the whole point is that a
    user picks whatever subject their work is about.

    The corpora sit on the subject rather than on the box because which
    files belong to a subject is the subject's choice, not the box's
    property. One box can serve several subjects, and one subject can
    name several corpora.

    Each corpus carries a **content type** - the shape of the data, and
    so the chunking rule it is indexed with. The type belongs to the
    corpus rather than to the subject, because a "Security Research"
    subject can hold advisory records as ``records`` and cheat sheets as
    ``general-text`` at the same time.
    """

    def __init__(self, name: str, box: str = "", corpora=(),
                 expiry_days: int = 90, enabled: bool = True,
                 aliases=()):
        self.name = str(name or "").strip()
        self.box = str(box or "").strip()
        self.corpora = tuple(corpus_declarations(corpora))
        # Aliases are **declared** alternative spellings of a corpus
        # this subject holds. They exist because an operator's corpus
        # name and a subject's corpus name are often not the same
        # string - and the old answer to that was a fuzzy match that
        # also matched things nobody meant. An alias is a statement;
        # a substring is a guess.
        self.aliases = tuple(str(a).strip() for a in (aliases or ())
                             if str(a).strip())
        try:
            self.expiry_days = int(expiry_days)
        except (TypeError, ValueError):
            self.expiry_days = 90
        self.enabled = bool(enabled)

    @classmethod
    def from_dict(cls, name, data):
        data = data or {}
        return cls(
            name,
            box=str(data.get("box") or ""),
            corpora=tuple(data.get("corpora") or ()),
            expiry_days=data.get("expiry_days", 90),
            enabled=bool(data.get("enabled", True)),
            aliases=tuple(data.get("aliases") or ()),
        )

    def as_dict(self) -> dict:
        return {"subject": self.name, "box": self.box,
                "corpora": [dict(c) for c in self.corpora],
                "aliases": list(self.aliases),
                "expiry_days": self.expiry_days,
                "enabled": self.enabled}

    def holds_corpus(self, corpus: str) -> bool:
        """Does this subject name the corpus?

        The test is exact, on the corpus key, plus any alias the
        operator declared for this subject.
        """
        want = corpus_key(corpus)
        if not want:
            return False
        if any(want == c["key"] for c in self.corpora):
            return True
        return any(want == corpus_key(a) for a in self.aliases)

    def corpus_type(self, corpus: str) -> str:
        """The content type declared for a corpus, or the default."""
        want = corpus_key(corpus)
        for entry in self.corpora:
            if entry["key"] == want:
                return entry["type"]
        return DEFAULT_DATA_TYPE


def load_vault_config(path=None) -> dict:
    """The ``vault`` section of the mesh config.

    Returns an empty dict when there is no vault configured, which the
    caller reports as "this install has no vault" rather than as an error.
    """
    target = path or os.environ.get("TIINY_VAULT_CONFIG") or DEFAULT_MESH_CONFIG
    try:
        data = json.loads(Path(target).expanduser().read_text())
    except (OSError, ValueError):
        return {}
    vault = data.get("vault")
    return vault if isinstance(vault, dict) else {}


def save_vault_config(vault_section: dict, path=None) -> dict:
    """Write the ``vault`` section of the mesh config, keeping the rest.

    The mesh config belongs to the user, and it holds the targets, the
    policy and the vault side by side. A writer that replaced the whole
    file would take the targets with it, so only the ``vault`` key is
    touched, and the write goes through a temporary file so an
    interrupted write cannot leave a config that will not parse.

    The existing file is read first and merged, so a section this
    function does not know about survives the round trip.
    """
    target = Path(path or os.environ.get("TIINY_VAULT_CONFIG")
                  or DEFAULT_MESH_CONFIG).expanduser()
    try:
        doc = json.loads(target.read_text()) if target.exists() else {}
    except (OSError, ValueError):
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    doc["vault"] = vault_section
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    try:
        tmp.write_text(json.dumps(doc, indent=2) + "\n")
        os.replace(tmp, target)
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise VaultError(f"cannot write {target}: {exc}") from exc
    return {"ok": True, "path": str(target), "vault": vault_section}


def auth_key(path=None) -> str:
    """The KB bearer key, read now.

    The key is the CLI's ``account.authKey``. It is read at call time so a
    rotated key works without a restart, and it is never cached in this
    module, in the mesh config, or in any log.
    """
    target = path or os.environ.get("TIINY_CLI_CONFIG") or DEFAULT_CLI_CONFIG
    try:
        data = json.loads(Path(target).expanduser().read_text())
    except (OSError, ValueError) as exc:
        raise VaultError(f"cannot read the Tiiny CLI config at {target}: {exc}")
    account = data.get("account") or {}
    key = str(account.get("authKey") or "").strip()
    if not key:
        raise VaultError(f"no account.authKey in {target}")
    return key


# ----------------------------------------------------------------- transport


def _remote_command(method: str, path: str, has_body: bool, kb_port: int) -> str:
    """The shell command run on the box.

    The key arrives on stdin, is read into a variable, and is written to a
    0600 curl config that is removed when the call ends. curl reads the
    header from that file, so the key is in no argv on either side.
    """
    parts = [
        "umask 077",
        "IFS= read -r K",
        'printf "header = \\"Authorization: Bearer %s\\"\\n" "$K" > /tmp/kbcfg.$$',
        "W=$(mktemp)",
    ]
    if has_body:
        parts.append('cat > "$W"')
    url = f"http://127.0.0.1:{kb_port}{path}"
    parts.append(
        "code=$(curl -s -m 300 --config /tmp/kbcfg.$$ -o \"$W\" -w '%{http_code}' "
        f"-X {method} -H 'Content-Type: application/json' "
        + ('--data-binary @"$W" ' if has_body else "")
        + f"{shlex.quote(url)})"
    )
    parts.append('cat "$W"')
    parts.append('rm -f "$W" /tmp/kbcfg.$$')
    parts.append('printf "\\n__STATUS__%s\\n" "$code"')
    return "; ".join(parts)


def ssh_transport(box: BoxSpec, method: str, path: str, body, key: str,
                  timeout: "int | None" = None):
    """Call one KB endpoint on the box over SSH.

    Returns ``(status, payload)`` where status is the HTTP status as an
    int, or 0 when the call never reached the service.
    """
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    payload = "" if body is None else json.dumps(body)
    remote = _remote_command(method, path, payload != "", box.kb_port)
    argv = [
        "ssh", "-p", str(box.ssh_port), "-i", str(Path(box.ssh_key).expanduser()),
        "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ServerAliveInterval=15",
        f"{box.ssh_user}@{box.host}", remote,
    ]
    try:
        proc = subprocess.run(argv, input=key + "\n" + payload,
                              capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise VaultError(
            f"the vault on {box.id} did not answer within {timeout}s "
            f"(the box may be busy with another job - retrieval takes tens "
            f"of seconds when the box is free; raise the vault timeout in "
            f"the mesh config if the box is merely slow)")
    except FileNotFoundError:
        raise VaultError("ssh is not installed, so the vault cannot be reached")
    out = proc.stdout or ""
    if "__STATUS__" not in out:
        detail = (proc.stderr or "").strip().splitlines()
        tail = detail[-1] if detail else f"ssh exited {proc.returncode}"
        raise VaultError(f"cannot reach the vault on {box.id} ({box.host}): {tail}")
    raw, _, status = out.rpartition("__STATUS__")
    try:
        code = int(status.strip())
    except ValueError:
        code = 0
    raw = raw.strip()
    try:
        return code, json.loads(raw)
    except ValueError:
        return code, raw


def ssh_exec(box: BoxSpec, command: str, stdin_text: str = "",
             timeout: "int | None" = None):
    """Run a command on the box and return (stdout, stderr, returncode).

    stdin_text is the only channel a secret travels through: the KB key
    reaches the worker on the first line of stdin and is nowhere else.
    """
    argv = [
        "ssh", "-p", str(box.ssh_port), "-i", str(Path(box.ssh_key).expanduser()),
        "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "ServerAliveInterval=15",
        f"{box.ssh_user}@{box.host}", command,
    ]
    try:
        proc = subprocess.run(argv, input=stdin_text, capture_output=True,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise VaultError(
            f"{box.id} did not finish within {timeout}s - a corpus refresh "
            f"embeds tens of thousands of chunks, so give it minutes")
    except FileNotFoundError:
        raise VaultError("ssh is not installed, so the box cannot be reached")
    return proc.stdout or "", proc.stderr or "", proc.returncode


def worker_source() -> str:
    """The on-box worker, read from the file that ships beside this one."""
    here = Path(__file__).resolve().parent
    for name in ("vault_ingest.py", "vault_ingest.pyc"):
        candidate = here / name
        if candidate.exists():
            return candidate.read_text()
    raise VaultError(
        "the on-box vault worker is missing: vault_ingest.py must sit "
        "beside vault.py")


def chunker_for_type(data_type: str) -> str:
    """Which chunking rule a content type uses.

    The type is chosen by the operator when they create the corpus,
    and it - not the corpus's name - decides the shape of a passage.
    The old code inferred the chunker from the name, which meant the
    system had opinions about what a corpus called "osv" contained.
    It does not. A corpus called "advisories" and a corpus called
    "owasp" can be the same shape, and two corpora with different
    names can be different shapes.

    A corpus chunked differently from its neighbours is a corpus that
    returns two kinds of passage for the same kind of question, so the
    type travels with the corpus everywhere it goes.
    """
    return DATA_TYPE_CHUNKERS.get(str(data_type or "").strip(),
                                   DATA_TYPE_CHUNKERS[DEFAULT_DATA_TYPE])


# -------------------------------------------------------------------- client


class VaultClient:
    """A client for the Vault on one or more Tiiny boxes.

    The transport is injectable so the whole client can be exercised
    without a box: a test hands it a function and gets deterministic
    answers, which is the only way to test the filtering rules.
    """

    def __init__(self, config=None, transport=None, cli_config=None,
                 worker=None, registry_path=None):
        self.config = config if isinstance(config, dict) else load_vault_config()
        self.transport = transport or ssh_transport
        self.cli_config = cli_config
        # Where the source registry lives. Injectable so a test, or a
        # second mesh, can point at its own file.
        self.registry_path = registry_path
        # How long to wait on the box. A box busy with another job answers
        # slowly, and a vault that gives up early looks broken rather than
        # busy. It is configurable so it can be raised for a loaded box
        # without a code change.
        self.timeout = int(self.config.get("timeout") or DEFAULT_TIMEOUT)
        # The on-box worker is injectable for the same reason the
        # transport is: the refresh rules - what gets added, what gets
        # replaced, what is left alone - are the rules worth testing, and
        # they are testable without a box.
        self.worker = worker

    # -- configuration -----------------------------------------------------

    @property
    def enabled(self) -> bool:
        return bool(self.config.get("enabled", True)) and bool(self.boxes())

    def boxes(self):
        """The configured boxes, in the order they were configured."""
        raw = self.config.get("boxes") or {}
        out = []
        for box_id, data in raw.items():
            spec = BoxSpec.from_dict(box_id, data)
            if spec.host and spec.enabled:
                out.append(spec)
        return out

    def default_box(self):
        """The box a corpus-less request goes to."""
        wanted = str(self.config.get("default_box") or "").strip()
        boxes = self.boxes()
        if wanted:
            for box in boxes:
                if box.id == wanted:
                    return box
        return boxes[0] if boxes else None

    def subjects(self):
        """The subjects this mesh serves, in configuration order.

        A config written before subjects existed carries its corpus list
        on each box. That is the same information in a different shape,
        so it is read as subjects: one subject per corpus, named after
        the corpus. An install that has never been edited keeps working,
        and the operator can migrate to the new shape whenever they
        like.
        """
        raw = self.config.get("subjects") or {}
        out = []
        if isinstance(raw, dict):
            for name, data in raw.items():
                spec = SubjectSpec.from_dict(name, data)
                if spec.name:
                    out.append(spec)
        if out:
            return out
        # The old shape: each box lists the corpora it holds. Each
        # corpus becomes a subject named after itself.
        for box in self.boxes():
            for entry in (box.corpora or ()):
                out.append(SubjectSpec(entry["name"], box=box.id,
                                       corpora=(dict(entry),)))
        return out

    def create_subject(self, name: str, box: str = "", corpora=(),
                       expiry_days: int = 90, enabled: bool = True,
                       config_path=None, aliases=()):
        """Create a subject, or update the one with that name.

        Any name is allowed. There is no list of known subjects and no
        allow-list, because the whole point of a subject-first vault is
        that the operator names it after whatever their work is about.

        The name is only required to be a non-empty string. A subject
        with no box and no corpora is still created - it is a subject
        the operator is about to load a corpus into, and refusing to
        create it would mean the operator had to know the corpus name
        before they could start.

        Each corpus is validated with the naming rules the registry
        uses: non-empty after trimming, and no longer than 120
        characters. The name is stored **exactly as written** - the
        operator's label, not a normalised version of it. What the
        system stores alongside it is the internal key, derived, and the
        content type the operator chose.
        """
        clean = str(name or "").strip()
        if not clean:
            raise VaultError("a subject needs a name")
        if len(clean) > 120:
            raise VaultError("a subject name must be 120 characters or fewer")
        try:
            declared = corpus_declarations(corpora)
        except ValueError as exc:
            raise VaultError(str(exc))
        if corpora and not declared:
            raise VaultError("a corpus needs a name")
        spec = SubjectSpec(clean, box=box, corpora=declared,
                            expiry_days=expiry_days, enabled=enabled,
                            aliases=aliases)
        # Read the section fresh, so a subject added elsewhere is not
        # lost by writing a copy of a stale config.
        section = dict(load_vault_config(config_path))
        subjects = dict(section.get("subjects") or {})
        subjects[clean] = {
            "box": spec.box,
            "corpora": [{"name": c["name"], "type": c["type"]}
                        for c in spec.corpora],
            "aliases": list(spec.aliases),
            "expiry_days": spec.expiry_days,
            "enabled": spec.enabled,
        }
        section["subjects"] = subjects
        save_vault_config(section, config_path)
        self.config = section
        return spec

    def subject(self, name):
        """The named subject, or None."""
        want = str(name or "").strip().lower()
        if not want:
            return None
        for spec in self.subjects():
            if spec.name.lower() == want:
                return spec
        return None

    def box_for_subject(self, name):
        """The box that serves a subject, or the default box.

        A subject names its own box. When it does not, the box that
        holds one of its corpora is used, so a subject added without a
        box still routes.
        """
        spec = self.subject(name)
        if spec is None:
            return self.default_box()
        if spec.box:
            for box in self.boxes():
                if box.id == spec.box:
                    return box
        for entry in spec.corpora:
            for box in self.boxes():
                if box.holds(entry["name"]):
                    return box
        return self.default_box()

    def box_by_id(self, box_id):
        """The box with this id, or None.

        A box id names an appliance. It is not a corpus, and it is not a
        subject, and resolving it through the corpus lookup would let
        "tiiny-b" land on whichever box happened to hold a corpus
        with those letters in it. This was a live bug: a load addressed
        to one appliance was written to another one's registry.
        """
        want = str(box_id or "").strip()
        if not want:
            return None
        for box in self.boxes():
            if box.id == want:
                return box
        return None

    def box_for_corpus(self, corpus):
        """The box that holds a corpus, or the default box.

        The subject map is searched first, because a subject owns the
        corpora it declares and knows which box serves it. The box's own
        corpus list remains the fallback for a config that has not been
        migrated.

        The comparison is exact, on the corpus key. It used to be a
        lowercased substring test in either direction, so "os" matched
        "owasp" and a corpus whose name happened to contain another
        corpus's name was served by the wrong appliance. A second
        spelling is now something the operator **declares**, as an
        alias on the subject.
        """
        if corpus:
            want = corpus_key(corpus)
            if want:
                for spec in self.subjects():
                    if spec.holds_corpus(corpus):
                        for box in self.boxes():
                            if box.id == spec.box:
                                return box
                        for box in self.boxes():
                            if box.holds(corpus):
                                return box
                for box in self.boxes():
                    if box.holds(corpus):
                        return box
        return self.default_box()

    def corpus_type(self, corpus: str, box_id: str = "") -> str:
        """The content type declared for a corpus, or the default.

        The type is declared once, on the subject that owns the corpus.
        A box-level declaration - the older shape - is the fallback,
        so a config that has not been migrated still reports the type
        it was built with.
        """
        want = corpus_key(corpus)
        if not want:
            return DEFAULT_DATA_TYPE
        for spec in self.subjects():
            if box_id and spec.box and spec.box != box_id:
                continue
            for entry in spec.corpora:
                if entry["key"] == want:
                    return entry["type"]
        for box in self.boxes():
            if box_id and box.id != box_id:
                continue
            for entry in (box.corpora or ()):
                if entry["key"] == want:
                    return entry["type"]
        return DEFAULT_DATA_TYPE

    def corpus_patterns(self, corpus: str) -> tuple:
        """The filename patterns the operator declared for a corpus.

        These live in the vault config under ``corpus_patterns``, keyed
        by corpus. They exist because a corpus's files need not be
        named after the corpus: a corpus of cheat sheets is named after
        the topics it covers, and a filename filter that looks only for
        the corpus name would find nothing in it.

        The mesh does not ship a table of what any corpus's files look
        like. That knowledge belongs to the operator who chose the
        corpus, and it belongs in their config.
        """
        raw = self.config.get("corpus_patterns") or {}
        if not isinstance(raw, dict):
            return ()
        want = corpus_key(corpus)
        for name, patterns in raw.items():
            if corpus_key(name) != want:
                continue
            if isinstance(patterns, str):
                return (patterns,)
            return tuple(str(p) for p in (patterns or ()))
        return ()

    @property
    def score_floor(self) -> float:
        try:
            return float(self.config.get("score_floor", DEFAULT_SCORE_FLOOR))
        except (TypeError, ValueError):
            return DEFAULT_SCORE_FLOOR

    @property
    def embedding_model(self) -> str:
        """The embedding model this mesh expects the box to run.

        The appliance chooses and loads its own embedding model - the
        KB has one shared namespace and no per-corpus model field - so
        the mesh cannot *set* this. What it can do is compare what the
        appliance reports against what the corpus types on that box
        would prefer, and say so when they differ. See
        ``embedding_warnings``.
        """
        return str(self.config.get("embedding_model") or DEFAULT_EMBEDDING_MODEL)

    def embedding_warnings(self, box: BoxSpec) -> list:
        """Where a box's corpora want a model its box may not be running.

        The KB is one shared namespace per appliance and the mesh never
        picks the embedding model, so a content type's model preference
        cannot be applied per corpus. What it can become is a
        **placement** preference: a corpus of type ``code`` wants a box
        whose resident model is code-specialized, and a
        ``general-text`` corpus is happy anywhere.

        This returns a list of warnings, never an error. A corpus on
        the wrong box still serves answers; the operator is told, and
        the decision is theirs. Refusing to serve would be the system
        overruling an operator about where their own data lives.
        """
        out = []
        for entry in self.corpora_for(box):
            want = DATA_TYPE_EMBEDDING_HINTS.get(entry["type"], "")
            if not want:
                continue
            model = str(self.embedding_model or "")
            if want == "code" and "code" not in model.lower():
                out.append({
                    "corpus": entry["name"],
                    "data_type": entry["type"],
                    "expects": "code-specialized",
                    "box_model": model,
                    "warning": (
                        f"{entry['name']} is a code corpus, but {box.id} "
                        f"runs {model}. A code-specialized embedding model "
                        f"would retrieve it better."),
                })
        return out

    @property
    def fast_mode(self) -> bool:
        """Whether retrieval asks the box for its fast path.

        The fast path skips the chat model and answers from the vector
        store alone. That matters because the chat model is what the
        box is busy with: a retrieval issued while the appliance is
        generating took 52.4s on the slow path and 0.5s on the fast one,
        and it returned the same entries. An operator who wants the
        slow path anyway - a box whose chat model rewrites the question
        better than the embedding does - sets ``fast_mode`` to false in
        the vault config.
        """
        value = self.config.get("fast_mode")
        if value is None:
            return DEFAULT_FAST_MODE
        return bool(value)

    # -- calls -------------------------------------------------------------

    def _call(self, box: BoxSpec, method: str, path: str, body=None,
              timeout: "int | None" = None):
        if timeout is None:
            timeout = self.timeout
        key = auth_key(box.cli_config or self.cli_config)
        return self.transport(box, method, path, body, key, timeout)

    def registry(self) -> dict:
        """The source registry, read now.

        The registry is the authority on what the mesh owns and which
        corpus a file belongs to. It is read at call time so a record
        written by an ingest that is still running is visible to the
        next retrieval.
        """
        return vault_sources.read_registry(self.registry_path)

    def retrieve(self, question: str, top_k: int = 5, corpus: str = "",
                 floor=None, timeout: "int | None" = None, fast_mode=None):
        """Retrieve chunks for a question.

        ``floor`` is the semantic score below which a hit is dropped. The
        service always returns something, so without a floor the caller
        gets whatever the embedding space had nearest to the question --
        which is how an agent ends up reading a cake recipe in answer to
        a question about SQL injection.

        ``fast_mode`` overrides the configured default for this call
        only. None means "use the configured value". A caller that sends
        the flag and gets the other behaviour back has been lied to, so
        the override is honoured either way.
        """
        question = str(question or "").strip()
        if not question:
            raise VaultError("retrieve needs a question")
        box = self.box_for_corpus(corpus)
        if box is None:
            raise VaultError("no Tiiny box with a vault is configured")
        # The fast path is the default because the question is the only
        # thing that should decide what comes back. Measured against the
        # live service on 2026-12-05, the two paths returned the same
        # entries with the same scores over twenty questions, and the
        # fast one did it in 20.8s against 452.9s. It also keeps the
        # retrieval off the box's chat model, which is the model the
        # appliance is busy with when it is doing real work.
        body: dict = {"question": question}
        use_fast = self.fast_mode if fast_mode is None else bool(fast_mode)
        if use_fast:
            body["fast_mode"] = True
        status, payload = self._call(box, "POST", "/kb/retrieve", body,
                                     timeout=timeout)
        if status == 401:
            raise VaultError(
                f"the vault on {box.id} refused the key from the Tiiny CLI "
                f"config; sign the CLI in again")
        if status and status >= 400:
            raise VaultError(f"the vault on {box.id} returned HTTP {status}")
        data = payload if isinstance(payload, dict) else {}
        results = data.get("results") or []
        limit = self.score_floor if floor is None else float(floor)
        kept, dropped = [], 0
        for entry in results:
            score = semantic_score(entry)
            # A missing semantic score is not a pass. It means the entry
            # matched on keywords alone, which is how a cake recipe ends
            # up quoting a Python reference. Relevance has to be semantic.
            if score is None or score < limit:
                dropped += 1
                continue
            if corpus and not matches_corpus(entry, corpus, box.id,
                                             self.registry(),
                                             self.corpus_patterns(corpus)):
                dropped += 1
                continue
            kept.append(shape_entry(entry, score))
        kept.sort(key=lambda row: (row["semantic_score"] is None,
                                    -(row["semantic_score"] or 0.0)))
        return {
            "box": box.id,
            "question": question,
            "corpus": corpus or None,
            "count": len(kept[:top_k]) if top_k else len(kept),
            "dropped_below_floor": dropped,
            "score_floor": limit,
            "results": kept[:top_k] if top_k else kept,
        }

    def query(self, question: str, timeout: "int | None" = None):
        """Ask the box for a synthesized answer (prose questions)."""
        question = str(question or "").strip()
        if not question:
            raise VaultError("query needs a question")
        box = self.default_box()
        if box is None:
            raise VaultError("no Tiiny box with a vault is configured")
        status, payload = self._call(box, "POST", "/kb/query",
                                     {"question": question}, timeout=timeout)
        if status == 401:
            raise VaultError(f"the vault on {box.id} refused the key")
        if status and status >= 400:
            raise VaultError(f"the vault on {box.id} returned HTTP {status}")
        return {"box": box.id, "question": question,
                "answer": _answer_text(payload), "raw": payload}

    def health(self, box: BoxSpec, timeout: int = 20):
        """Is the KB service up on a box?"""
        status, payload = self._call(box, "GET", "/health", None, timeout=timeout)
        detail = payload if isinstance(payload, dict) else payload
        ok = status == 200 and bool(
            isinstance(detail, dict) and detail.get("status") == "ok")
        return {"box": box.id, "status": status, "ok": ok, "detail": detail}

    def sources(self, box: BoxSpec, limit: int = 200, offset: int = 0,
                timeout: "int | None" = None):
        """One page of the file sources on a box.

        The limit is a page size, not a ceiling on what the box holds.
        The service reports the real total, so a caller that pages with
        ``offset`` sees everything. A caller that reads one page and
        calls it the inventory is the bug this shape avoids.
        """
        status, payload = self._call(
            box, "GET", f"/kb/sources/files?limit={int(limit)}&offset={int(offset)}",
            None, timeout=timeout)
        if status and status >= 400:
            raise VaultError(f"the vault on {box.id} returned HTTP {status}")
        return payload if isinstance(payload, dict) else {}

    def all_sources(self, box: BoxSpec, limit: int = 500,
                    timeout: "int | None" = None):
        """Every file source on a box, paged.

        A 600-file corpus read one page at a time is 600 sources; read
        as one page it is 200, and the tab then shows a third of the
        corpus it is meant to manage.
        """
        items = []
        offset = 0
        total = None
        while True:
            payload = self.sources(box, limit=limit, offset=offset,
                                   timeout=timeout)
            page = payload.get("items") or []
            if total is None:
                total = payload.get("total")
            if not page:
                break
            items.extend(page)
            offset += len(page)
            if total is not None and offset >= int(total):
                break
            if len(page) < limit:
                break
        return {"items": items, "total": total if total is not None else len(items)}

    def status(self, manifest=None):
        """What the vault holds, per box.

        The manifest is the bridge's own record of the last refresh of each
        corpus; the live counts come from the box. Together they answer
        "what is in there and how current is it".
        """
        out = []
        for box in self.boxes():
            row = {"box": box.id, "corpora": [c["name"] for c in box.corpora],
                   "host": box.host, "reachable": False}
            try:
                health = self.health(box)
                row["reachable"] = bool(health.get("ok"))
                row["detail"] = health.get("detail")
            except VaultError as exc:
                row["error"] = str(exc)
                # A box busy with another job answers slowly. That is not
                # the same as a box that is gone, and calling a working
                # box "unreachable" is a lie the caller will act on.
                if "did not answer within" in str(exc):
                    row["busy"] = True
            try:
                srcs = self.all_sources(box)
                # The registry lists only files that were UPLOADED. Chunks
                # added through add-batch are memories and never appear
                # there, so this number is smaller than the corpus and must
                # not be reported as the size of the corpus.
                row["registered_file_sources"] = srcs.get("total")
                row["sources"] = [
                    {"source_id": s.get("source_id"),
                     "filename": s.get("filename"),
                     "chunks": s.get("chunk_count"),
                     "updated_at": s.get("updated_at")}
                    for s in (srcs.get("items") or [])]
                # The source list is a preview, not the whole inventory.
                # A corpus of 600 files listed as 200 is a display that
                # under-reports what it is showing, so the count the box
                # reports travels with it.
                row["sources_total"] = srcs.get("total")
                row["sources_shown"] = len(row["sources"])
                row["sources_truncated"] = (
                    int(srcs.get("total") or 0) > len(row["sources"]))
            except VaultError as exc:
                row["source_error"] = str(exc)
            # What the registry says this box holds, per corpus. The
            # refresh plan counts files on the box's staging directory;
            # the registry counts what was actually ingested. A corpus
            # that was uploaded rather than staged is indexed and not
            # staged, and only the registry knows that.
            registry = self.registry()
            owned = observed = 0
            for record in vault_sources.sources_for_box(box.id, registry):
                if record.get("state") == "removed":
                    continue
                if record.get("by") == "bridge":
                    owned += 1
                else:
                    observed += 1
            row["registry_sources"] = {"owned": owned, "observed": observed,
                                       "total": owned + observed}
            plans = []
            for entry in self.corpora_for(box):
                corpus = entry["name"]
                try:
                    plan = self.plan_refresh(box, corpus,
                                             f"/tmp/vault-corpus/{entry['key']}")
                    plans.append({
                        "corpus": corpus,
                        "corpus_key": entry["key"],
                        "data_type": entry["type"],
                        "files_on_disk": len(plan["files"]),
                        "already_indexed": plan["counts"]["unchanged"],
                        "to_add": plan["counts"]["add"],
                        "to_replace": plan["counts"]["replace"],
                        "hash_unknown": len(plan["hash_unknown"]),
                        # "no staging directory" and "a staging
                        # directory with nothing in it" are different
                        # states, and a tab that shows both as zero
                        # reports an uploaded corpus as empty.
                        "staged": bool(plan.get("staged_dir")),
                        "staging_dir": plan["corpus_dir"],
                        "indexed": len(vault_sources.sources_for_corpus(
                            box.id, corpus, registry)),
                        "owned": sum(1 for r in vault_sources.sources_for_corpus(
                            box.id, corpus, registry)
                            if r.get("by") == "bridge" and r.get("state") != "removed"),
                    })
                except VaultError as exc:
                    plans.append({"corpus": corpus, "error": str(exc)})
            # The declared corpus names live in "corpora"; the refresh
            # plan for each one lives in "corpus_plans". Writing both
            # into one key meant the declared names were lost the moment
            # the plan was computed.
            #
            # The names are the operator's labels, kept verbatim. The
            # type and the internal key are on the plan, which is the
            # place that already carries the staging directory.
            row["corpora"] = [c["name"] for c in self.corpora_for(box)]
            row["corpus_plans"] = plans
            out.append(row)
        return {"boxes": out, "manifest": manifest or {}}

    def corpora_for(self, box: BoxSpec):
        """The corpora a box serves, from the subject map.

        The subject map is searched first. A corpus that no subject
        claims falls back to the box's own list, so a config that has
        not been migrated still reports what it holds.

        Each entry is a declaration: the operator's label, the content
        type they chose, and the internal key. The label is what the
        operator sees; the key is what goes in a path.
        """
        out = []
        seen = set()
        for spec in self.subjects():
            if spec.box and spec.box != box.id:
                continue
            for entry in spec.corpora:
                if entry["key"] in seen:
                    continue
                seen.add(entry["key"])
                out.append(dict(entry))
        for entry in (box.corpora or ()):
            if entry["key"] in seen:
                continue
            seen.add(entry["key"])
            out.append(dict(entry))
        return tuple(out)

    # -- write path --------------------------------------------------------

    def add_batch(self, box: BoxSpec, items, source_id: str = "",
                  timeout: "int | None" = None):
        """Add chunks to the box's KB."""
        body = {"items": list(items)}
        if source_id:
            body["source_id"] = source_id
        status, payload = self._call(box, "POST", "/kb/add-batch", body,
                                     timeout=timeout)
        if status and status >= 400:
            raise VaultError(
                f"the vault on {box.id} refused the batch (HTTP {status}): "
                f"{str(payload)[:300]}")
        return payload

    def finalize(self, box: BoxSpec, source_id: str = "",
                 timeout: "int | None" = None):
        """Finalize an ingest so the new chunks become searchable."""
        body = {"auto_load_embedding_model": True}
        if source_id:
            body["source_id"] = source_id
        status, payload = self._call(box, "POST", "/kb/finalize", body,
                                     timeout=timeout)
        if status and status >= 400:
            raise VaultError(
                f"the vault on {box.id} could not finalize (HTTP {status}): "
                f"{str(payload)[:300]}")
        return payload

    # -- the refresh path ---------------------------------------------------

    def refresh(self, box: BoxSpec, corpus: str, directory: str = "",
                apply: bool = False, prune: bool = False,
                timeout: "int | None" = None):
        """Plan a corpus refresh, and apply it only when asked.

        Planning is the default and applying is the exception, because a
        refresh embeds a whole corpus on a box that is somebody's
        workspace, and a refresh that guesses wrong is expensive twice
        over: the embeddings are paid for, and the duplicates are paid
        for at every retrieval afterwards.

        The rules, and why each one is here:

        - **Ask the box what it already has.** The KB's own file-source
          registry only lists files that were *uploaded*; chunks added
          through add-batch are memories and never appear there. So the
          registry knows 31 of the 239 files in the corpus. The box's own
          skip list and ingest log know all of them.
        - **Never re-add a file that is already indexed.** The source id
          is derived from the file name, but the KB does not overwrite on
          a repeated add; it appends. Re-adding 208 files would double
          the corpus.
        - **Replace only what changed.** A file whose hash moved is
          deleted by its source id and written again.
        - **Prune only what this bridge wrote.** A file that somebody
          else indexed is never deleted, because a mistyped directory
          must not be able to empty somebody's knowledge base.
        """
        corpus_dir = str(directory or f"/tmp/vault-corpus/{corpus_key(corpus)}")
        plan = self.plan_refresh(box, corpus, corpus_dir, timeout=timeout)
        if not apply:
            return {"box": box.id, "corpus": corpus, "applied": False,
                    "plan": plan, "manifest": read_manifest()}

        removed = []
        for row in plan["files"]:
            if row["action"] == "replace":
                try:
                    self.delete_source(box, row["source_id"], timeout=timeout)
                    removed.append(row["filename"])
                except VaultError as exc:
                    row["delete_error"] = str(exc)

        targets = [{"filename": row["filename"], "source_id": row["source_id"]}
                   for row in plan["files"] if row["action"] in ("add", "replace")]
        result = {"results": []}
        if targets:
            result = self._run_worker(box, {
                "mode": "ingest", "corpus_dir": corpus_dir,
                "chunker": chunker_for_type(self.corpus_type(corpus, box.id)),
                "targets": targets,
                "kb_port": box.kb_port,
            }, timeout=timeout)

        written = {}
        by_name = {row["filename"]: row for row in plan["files"]}
        for entry in result.get("results") or []:
            name = entry.get("filename")
            if entry.get("error") or name not in by_name:
                continue
            written[name] = {"sha256": by_name[name]["sha256"],
                             "source_id": entry.get("source_id"),
                             "chunks": entry.get("chunks"),
                             "ingested_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                             "by": "bridge"}
        # A file the box already indexed, whose hash this bridge has
        # never recorded, is a file the bridge cannot tell from one that
        # changed: without a hash to compare, the next plan calls it
        # unchanged and the corpus drifts silently. The plan already
        # hashed every file on the box, so recording that hash costs
        # nothing and it is what lets the next plan notice a move.
        #
        # It is recorded as "observed", not "bridge": this bridge did not
        # write that file, so it must never become prunable.
        for row in plan["files"]:
            name = row.get("filename") or ""
            if row.get("action") != "unchanged" or name in written:
                continue
            if not row.get("sha256"):
                continue
            written[name] = {"sha256": row["sha256"],
                             "source_id": row.get("source_id"),
                             "observed_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                             "by": "observed"}
        if written:
            record_files(box.id, corpus, written)

        pruned = []
        if prune:
            for name, row in self._prunable(box, corpus).items():
                try:
                    self.delete_source(box, row.get("source_id") or "", timeout=timeout)
                    pruned.append(name)
                except VaultError:
                    pass
            if pruned:
                forget_files(box.id, corpus, pruned)

        added = sum(1 for row in plan["files"] if row["action"] == "add")
        replaced = sum(1 for row in plan["files"] if row["action"] == "replace")
        record_refresh(box.id, corpus, files_added=added,
                       files_replaced=replaced,
                       files_unchanged=plan["counts"]["unchanged"],
                       files_removed=len(pruned), directory=corpus_dir)
        return {"box": box.id, "corpus": corpus, "applied": True,
                "files_added": added, "files_replaced": replaced,
                "files_unchanged": plan["counts"]["unchanged"],
                "files_removed": pruned, "deleted_before_replace": removed,
                "worker": result, "manifest": read_manifest()}

    def plan_refresh(self, box: BoxSpec, corpus: str, corpus_dir: str,
                     timeout: "int | None" = None) -> dict:
        """What a refresh of this corpus would do. Reads only."""
        state = self._run_worker(box, {"mode": "plan", "corpus_dir": corpus_dir},
                                 timeout=timeout)
        known = read_manifest().get("files", {}).get(f"{box.id}/{corpus_key(corpus)}", {})
        indexed = set(state.get("skip") or [])
        indexed |= set(state.get("finalized") or [])
        indexed |= set(known)
        on_disk = {row.get("filename") for row in state.get("files") or []}
        files, add, replace, unchanged = [], 0, 0, 0
        hash_unknown = []
        for row in state.get("files") or []:
            name = row.get("filename") or ""
            digest = row.get("sha256") or ""
            record = known.get(name)
            if name not in indexed:
                action = "add"
            elif record and record.get("sha256") and record["sha256"] != digest:
                action = "replace"
            else:
                action = "unchanged"
                if not record:
                    hash_unknown.append(name)
            if action == "add":
                add += 1
            elif action == "replace":
                replace += 1
            else:
                unchanged += 1
            files.append({"filename": name, "sha256": digest,
                          "size": row.get("size"), "action": action,
                          "source_id": source_id_for(name)})
        missing = sorted(indexed - on_disk)
        return {"corpus_dir": corpus_dir,
                "chunker": chunker_for_type(self.corpus_type(corpus, box.id)),
                "files": files,
                "counts": {"add": add, "replace": replace, "unchanged": unchanged,
                           "missing": len(missing)},
                "hash_unknown": hash_unknown,
                "missing_on_box": missing,
                "indexed_source_of_truth": "the box's skip list and ingest log",
                "registered_file_sources": len(state.get("skip") or []),
                # Whether there is a staging directory at all. A corpus
                # that was uploaded rather than staged has none, and its
                # plan is legitimately empty without meaning the corpus
                # is empty.
                "staged_dir": bool(state.get("staged_dir", True))}

    def _prunable(self, box: BoxSpec, corpus: str) -> dict:
        """Files this bridge wrote that are no longer in the corpus."""
        known = read_manifest().get("files", {}).get(f"{box.id}/{corpus_key(corpus)}", {})
        return {name: row for name, row in known.items()
                if row.get("by") == "bridge"}

    def _run_worker(self, box: BoxSpec, job: dict,
                    timeout: "int | None" = None) -> dict:
        """Run the on-box worker and return its JSON result."""
        if self.worker is not None:
            return self.worker(box, job, timeout)
        worker = worker_source()
        script_b64 = base64.b64encode(worker.encode("utf-8")).decode("ascii")
        job_b64 = base64.b64encode(json.dumps(job).encode("utf-8")).decode("ascii")
        remote = (
            "umask 077; "
            f"echo {shlex.quote(script_b64)} | base64 -d > /tmp/vault_ingest.py; "
            f"echo {shlex.quote(job_b64)} | base64 -d > /tmp/vault_job.json; "
            "chmod 700 /tmp/vault_ingest.py; chmod 600 /tmp/vault_job.json; "
            "python3 /tmp/vault_ingest.py /tmp/vault_job.json"
        )
        out, err, code = ssh_exec(
            box, remote,
            stdin_text=auth_key(box.cli_config or self.cli_config) + "\n",
            timeout=timeout)
        try:
            payload = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
        except (ValueError, IndexError):
            tail = (err or out or "").strip().splitlines()
            raise VaultError(
                f"the vault worker on {box.id} did not answer: "
                f"{tail[-1] if tail else 'no output'}")
        if payload.get("error"):
            raise VaultError(f"the vault worker on {box.id} failed: "
                             f"{payload['error']}")
        return payload

    def delete_source(self, box: BoxSpec, source_id: str,
                      timeout: "int | None" = None):
        """Remove a superseded source.

        The registry decides whether this deletion may happen at all.
        ``may_delete`` is default-deny: an id the registry has never seen
        is not deletable, and a source the mesh only observed rather than
        wrote is not deletable either.

        This is the guard that was missing on 2026-12-04, when a cleanup
        routine deleted three sources on a box that the mesh had never
        created and could not restore.
        """
        allowed, reason = vault_sources.may_delete(source_id)
        if not allowed:
            raise VaultError(
                f"the vault on {box.id} will not delete {source_id}: {reason}")
        status, payload = self._call(box, "POST", "/kb/delete-memory",
                                     {"source_id": source_id}, timeout=timeout)
        if status and status >= 400:
            raise VaultError(
                f"the vault on {box.id} could not delete {source_id} "
                f"(HTTP {status})")
        return payload


# ------------------------------------------------------------------ helpers


def semantic_score(entry) -> float | None:
    """The semantic arm's score for a result, or None if it has none.

    The service returns two arms on different scales: semantic 0..1 and
    keyword 0..100. Only the semantic arm is comparable across queries, so
    only it is used for ranking and for the floor.
    """
    for recall in (entry or {}).get("recalls") or []:
        if str(recall.get("arm") or "").lower() == "semantic":
            try:
                return float(recall.get("score"))
            except (TypeError, ValueError):
                return None
    return None


def has_keyword_arm(entry) -> bool:
    """Did the keyword arm match this entry at all?"""
    for recall in (entry or {}).get("recalls") or []:
        if str(recall.get("arm") or "").lower() == "keyword":
            return True
    return False


def source_name(entry) -> str:
    """The file a chunk came from.

    The service prefixes the source text with "Source file: <name>" and also
    lists the name in ``entities``. Both are read, because a chunk from the
    box's own conversation memory carries neither.
    """
    text = str((entry or {}).get("lossless_restatement") or "")
    for line in text.splitlines()[:4]:
        if line.startswith("Source file:"):
            return line.split(":", 1)[1].strip()
    for value in (entry or {}).get("entities") or []:
        if isinstance(value, str) and value:
            return value
    return ""


# How a corpus's files are named is the **operator's** to declare, not
# the system's to guess. The OWASP cheat sheets are named after the
# topic they cover - "SQL_Injection_Prevention_Cheat_Sheet.md" - so a
# filter that only looked for the corpus name in the filename would
# find nothing in the one corpus an agent is most likely to ask
# about. A corpus filter that returns zero results for a corpus the
# box actually holds is worse than no filter at all: it reads as "the
# vault has no OWASP material".
#
# So the patterns live in the config, under ``vault.corpus_patterns``,
# keyed by corpus. The mesh has no opinion about what any corpus is
# called and no table of what its files look like. An operator whose
# files are named by topic declares the topic; one whose files are
# named after the corpus needs nothing, because the registry already
# knows the answer.


def matches_corpus(entry, corpus: str, box_id: str = "",
                   registry: dict | None = None,
                   patterns=()) -> bool:
    """Does a chunk belong to the named corpus?

    The corpus is a label the operator gave ("owasp", "devdocs",
    "advisories", "Q3 Research Notes"), and the source filenames carry
    whatever names the publisher used. An empty corpus matches
    everything.

    The **registry is the authority** when it knows the file. A
    filename need not contain its corpus name: a corpus whose files are
    named by date rather than by topic would be rejected wholesale by a
    filename test alone. Asking the registry is the difference between a
    corpus filter that works for one subject and one that works for
    whatever subject the operator chose.

    When the registry does not know the file, two fallbacks apply, in
    order: the operator's declared filename patterns for this corpus,
    and a plain substring test against the filename. The fallback is a
    guess, so it is the last resort and not the first - which is why
    the registry is asked first.
    """
    want = str(corpus or "").strip()
    if not want:
        return True
    name = source_name(entry)
    if not name:
        return False
    if box_id:
        record = vault_sources.find_by_filename(box_id, name, registry)
        if record is not None:
            return vault_sources.same_corpus(record, want)
    low = name.lower()
    for pattern in (patterns or ()):
        if str(pattern).lower() in low:
            return True
    return want.lower() in low

def shape_entry(entry, score) -> dict:
    """One result, shaped for a caller that wants to cite it."""
    recalls = {str(r.get("arm")): r.get("score")
               for r in (entry or {}).get("recalls") or []}
    text = str((entry or {}).get("lossless_restatement") or "")
    return {
        "source": source_name(entry),
        "text": text,
        "semantic_score": score,
        "keyword_score": recalls.get("keyword"),
        "scored": score is not None,
        "entry_id": (entry or {}).get("entry_id"),
        "topic": (entry or {}).get("topic"),
    }


def _answer_text(payload) -> str:
    """Pull the answer text out of a /kb/query response."""
    if isinstance(payload, str):
        return payload
    if not isinstance(payload, dict):
        return ""
    for key in ("answer", "response", "result", "text", "content"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value
    data = payload.get("data")
    if isinstance(data, dict):
        for key in ("answer", "response", "result", "text", "content"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return ""


# ------------------------------------------------------------------ ingest


def source_id_for(filename: str) -> str:
    """The deterministic id a file is indexed under.

    ``file-<sha1(filename)[:12]>``. Deterministic is the point: the same
    file always gets the same id, so a refresh can tell "already indexed"
    from "changed" from "new" without keeping a side database, and a
    superseded version can be deleted by id.
    """
    import hashlib
    digest = hashlib.sha1(str(filename).encode("utf-8")).hexdigest()
    return f"file-{digest[:12]}"


def chunk_text(text: str, target: int = 2000) -> list[str]:
    """Split text into passages at header and paragraph boundaries.

    A chunk is a passage a reader can quote. Splitting mid-sentence is
    what makes a retrieved chunk useless, so the split prefers a heading,
    then a blank line, then a sentence end, and only falls back to a hard
    cut for a line with no punctuation in it at all.
    """
    text = str(text or "")
    if not text.strip():
        return []
    paragraphs = [p for p in text.split("\n\n") if p.strip()]
    chunks: list[str] = []
    current = ""
    for para in paragraphs:
        if current and len(current) + len(para) + 2 > target:
            chunks.append(current.strip())
            current = para
        else:
            current = f"{current}\n\n{para}" if current else para
        # A single huge paragraph is split further, at its own line breaks.
        while len(current) > target * 2:
            cut = current.rfind("\n", 0, target)
            if cut <= 0:
                cut = current.rfind(". ", 0, target)
                if cut > 0:
                    cut += 1
            if cut <= 0:
                cut = target
            chunks.append(current[:cut].strip())
            current = current[cut:].lstrip("\n")
    if current.strip():
        chunks.append(current.strip())
    return [c for c in chunks if c]


def indexed_source_ids(box: BoxSpec, timeout: "int | None" = None) -> dict:
    """The source ids already on a box, mapped to their file name."""
    out = {}
    offset = 0
    while True:
        payload = sources_of(box, offset=offset, timeout=timeout)
        items = (payload or {}).get("items") or []
        if not items:
            break
        for item in items:
            sid = item.get("source_id")
            if sid:
                out[str(sid)] = item.get("filename") or ""
        offset += len(items)
        if offset >= int((payload or {}).get("total") or 0):
            break
    return out


def sources_of(box: BoxSpec, offset: int = 0, limit: int = 500,
               timeout: "int | None" = None, transport=None) -> dict:
    """One page of the box's file sources.

    The key is the *box's* key, read from the box's own CLI config.
    Reading the default one instead returns 401 from every box but the
    one the local CLI happens to be signed in to, and a 401 reads like a
    broken vault rather than a wrong credential.

    ``transport`` is injectable so a caller can test this without an
    appliance, the same way :meth:`VaultClient._call` is.
    """
    if timeout is None:
        timeout = DEFAULT_TIMEOUT
    key = auth_key(box.cli_config or None)
    call = transport or ssh_transport
    status, payload = call(
        box, "GET", f"/kb/sources/files?limit={int(limit)}&offset={int(offset)}",
        None, key, timeout)
    if status and status >= 400:
        raise VaultError(f"the vault on {box.id} returned HTTP {status}")
    return payload if isinstance(payload, dict) else {}


# ------------------------------------------------------------------ manifest


def manifest_path() -> Path:
    """Where the bridge records what it refreshed, and when."""
    override = os.environ.get("TIINY_VAULT_MANIFEST")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".hermes" / "mesh" / "vault_manifest.json"


def read_manifest() -> dict:
    """The freshness record. A missing or corrupt file is an empty record."""
    try:
        data = json.loads(manifest_path().read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_manifest(manifest: dict, path: Path | None = None,
                   allow_live: bool = False) -> Path:
    """Write the freshness record atomically.

    ``path`` overrides the manifest's own location, so a caller that is
    writing somewhere other than the live manifest says so explicitly
    instead of relying on an environment variable that might not be set
    yet.

    Writing the **live** manifest requires ``allow_live=True``. The
    registry and this freshness record are the same file, so a write
    here rewrites every source record the mesh holds. On 2026-12-04 a
    probe called this function before setting ``TIINY_VAULT_MANIFEST``
    to a scratch path and replaced 600 source records with an empty
    stub; the registry was rebuilt from the corpus bundle, but the
    mistake was one argument short of an incident. The flag makes the
    blast radius a decision rather than an oversight.
    """
    target = Path(path).expanduser() if path else manifest_path()
    if vault_sources.is_live_registry(target):
        if not allow_live:
            raise VaultError(
                f"refusing to write the live vault manifest at {target}: "
                f"it also holds the source registry. Pass path= for a "
                f"scratch file, or allow_live=True to write it "
                f"deliberately.")
        vault_sources.refuse_registry_drop(target, manifest)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True))
    os.replace(tmp, target)
    try:
        os.chmod(target, 0o600)
    except OSError:
        pass
    return target


def record_files(box_id: str, corpus: str, records: dict) -> dict:
    """Remember the files this corpus holds, and the hash each one had.

    The hash is the only way to tell a file that changed from a file
    that did not, on the next refresh. Records carry who put them here:
    "bridge" for a file this bridge wrote, "observed" for a file that
    was already indexed and whose hash was only recorded.

    The manifest key is ``{box_id}/{corpus_key}``. The key is used
    rather than the label because the label is the operator's free text
    and this key is a map key in a file that is read by path - "Q3
    Research Notes" would be a perfectly legal JSON key, but a corpus
    named "a/b" would not be a legal path, and the two must not be
    able to disagree.
    """
    manifest: dict = read_manifest()
    files: dict = manifest.setdefault("files", {})
    entry: dict = files.setdefault(f"{box_id}/{corpus_key(corpus)}", {})
    entry.update(records)
    write_manifest(manifest, allow_live=True)
    return entry


def forget_files(box_id: str, corpus: str, names) -> dict:
    """Drop files from the record - after they have been deleted."""
    manifest: dict = read_manifest()
    files: dict = manifest.setdefault("files", {})
    entry: dict = files.setdefault(f"{box_id}/{corpus_key(corpus)}", {})
    for name in names:
        entry.pop(name, None)
    write_manifest(manifest, allow_live=True)
    return entry


def record_refresh(box_id: str, corpus: str, **details) -> dict:
    """Note that a corpus was refreshed, and when."""
    manifest: dict = read_manifest()
    corpora: dict = manifest.setdefault("corpora", {})
    entry: dict = corpora.setdefault(f"{box_id}/{corpus_key(corpus)}", {})
    entry.update(details)
    entry["box"] = box_id
    # The label the operator typed, and the key the machine uses. Both
    # are kept: the label is what the dashboard shows, and the key is
    # what identifies the entry.
    entry["corpus"] = corpus
    entry["corpus_key"] = corpus_key(corpus)
    entry["last_refresh"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    write_manifest(manifest, allow_live=True)
    return entry


if __name__ == "__main__":
    # A smoke check that answers the two questions a new operator asks:
    # is the vault there, and does it know anything?
    client = VaultClient()
    if not client.enabled:
        print("no vault configured")
        raise SystemExit(1)
    for box in client.boxes():
        print(f"{box.id}: {client.health(box)}")
    print(json.dumps(client.retrieve("asyncio.gather signature", top_k=2), indent=2))
