#!/usr/bin/env python3
"""The generic agent skill must ship, load, and only promise real routes.

The skill is data, not code, so nothing imports it and nothing fails
loudly when it stops travelling: a package-data line is edited, the
mirror sync forgets a directory, or a route is renamed, and the first
person to notice is a reader whose agent was told to call an endpoint
that does not exist.

This suite therefore checks the shipped artifact itself, in whichever
layout it finds itself in:

- the flat tree (``skill/uncommon-agency/`` beside this file);
- the package mirror / installed wheel (the same relative path, because
  the mirror regenerates ``uncommon_agency/skill/`` from the flat tree);
- the published source tree (``src/skill/`` beside the flat modules).

What it can and cannot prove: exact routes against an allowlist (a child
of a real prefix does NOT pass), unshipped-behaviour tokens, generic
secret/address/path shapes, all three shipped files, frontmatter, snippet
compilation, and packaging declarations. It deliberately embeds no
particular estate's names, so it cannot detect a personal or device name
by identity -- that stays a review responsibility. Methods, status codes
and field semantics are likewise review, not grep.

``UA_SKILL_DIR`` and ``UA_GATEWAY_SOURCE`` exist only so the suite can be
run against a staging copy before it is integrated; a shipped run sets
neither. Standard library only, like everything else here: the
frontmatter is read with a deliberately small parser rather than a YAML
dependency.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

SKILL_DIR = Path(os.environ.get(
    "UA_SKILL_DIR", HERE / "skill" / "uncommon-agency"))
GATEWAY = Path(os.environ.get("UA_GATEWAY_SOURCE", HERE / "gateway.py"))

#: Every file that must ship. A missing guide or adapters table is a
#: broken package, not a smaller one.
_REQUIRED = ("uncommon-agency/SKILL.md", "AGENT-GUIDE.md", "ADAPTERS.md")

#: Old product names, allowed only in a migration note. Legacy
#: TIINY_MESH_* environment spellings are code and are not here.
_OLD_NAMES = ("TiinyMesh", "Tiiny Mesh", "tiiny_mesh", "Agency Commons",
              "agency_commons", "tiiny-model-routing", "tiiny-mesh-router",
              "tiinymesh")
#: Host tools/paths a harness-neutral skill must never require, in any
#: shipped file including the adapters table.
_HOST_COUPLING = ("delegate_task", ".hermes/skills", ".hermes/shared-skills",
                  "metadata.hermes")

#: Generic shapes that must never ship in a generic skill: credentials,
#: addresses, machine paths, serials. No estate names or fragments.
_FORBIDDEN_SHAPES = (
    ("IPv6 link-local/ULA", re.compile(
        r"(?i)\b(?:fe80|f[cd][0-9a-f]{2}):[0-9a-f:]+")),
    ("home path", re.compile(r"(?:/Users/|/home/|[A-Za-z]:\\Users\\)[^\s/`]+")),
    ("tilde path", re.compile(r"~/(?:\.|[\w.-]+/)")),
    ("config/key path", re.compile(
        r"\.hermes/|\bgateway_key\b|\bconfig\.json\b|\.ssh/|\.aws/")),
    ("device serial shape", re.compile(r"\b[A-Z]{2,}\d{8,}[A-Z0-9]*\b")),
    ("email address", re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b")),
    ("local hostname", re.compile(r"(?i)\b[a-z0-9-]+\.(?:local|ts\.net|lan|home)\b")),
    ("credential literal", re.compile(
        r"(?:Bearer\s+[A-Za-z0-9_\-]{24,}"
        r"|\bsk-(?:live|proj)?-?[A-Za-z0-9_\-]{16,}"
        r"|\bgh[pousr]_[A-Za-z0-9]{16,}|\bgithub_pat_[A-Za-z0-9_]{16,}"
        r"|\bxox[baprs]-[A-Za-z0-9-]{10,}|\bAKIA[0-9A-Z]{16}\b"
        r"|\bAIza[A-Za-z0-9_\-]{16,}|\bglpat-[A-Za-z0-9_\-]{12,}"
        r"|\bhf_[A-Za-z0-9]{16,}|\bpypi-[A-Za-z0-9_\-]{16,}"
        r"|\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\."
        r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
        r"|(?:KEY|TOKEN|SECRET|PASSWORD)\s*=\s*[A-Za-z0-9_\-]{16,}"
        r"|(?i:[\"']?(?:api[_-]?key|access[_-]?token|secret|password|token)"
        r"[\"']?\s*[:=]\s*[\"'][^\"'\s]{8,}[\"']))")),
    ("bare hex/UUID key", re.compile(
        r"\b[0-9a-fA-F]{32,}\b"
        r"|\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
        r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")),
)
_IPV4 = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
_ALLOWED_IPS = {"127.0.0.1"}

_ROUTE = re.compile(r"/(?:mesh|v1)/[A-Za-z0-9_\-/<>]+")
#: The exact routes the skill may document, mapped to the quoted string
#: the gateway source must contain. Adding a route here is a deliberate
#: contract change; a documented child of a real prefix (a renew, a
#: streaming, or a by-job child) is not in this map and fails.
_ALLOWED_ROUTES = {
    "/mesh/health": "/mesh/health",
    "/mesh/targets": "/mesh/targets",
    "/mesh/activity": "/mesh/activity",
    "/mesh/catalogue": "/mesh/catalogue",
    "/mesh/manifest": "/mesh/manifest",
    "/mesh/policy": "/mesh/policy",
    "/mesh/availability": "/mesh/availability",
    "/mesh/reservations": "/mesh/reservations",
    "/mesh/reservations/<id>": "/mesh/reservations/",
    "/mesh/ledger": "/mesh/ledger",
    "/v1/models": "/v1/models",
    "/v1/chat/completions": "/v1/chat/completions",
}

#: Unshipped behaviour. Tokens in the first group may not appear at all;
#: patterns in the second may appear only with a negation beside them,
#: because the skill must warn against them by name.
_FORBIDDEN_TOKENS = ("runnable_reason", "ENSURE_ON_ROUTE", "by_job",
                     "uncommon-agency doctor", "--for 20m")
_NEGATED_ONLY = (
    re.compile(r"(?i)stream\s*:\s*true|streaming[^.]{0,40}\bsupported\b"
               r"|server-sent events"),
    re.compile(r"\bjob_id\b|\bjob_name\b"),
    re.compile(r"\b403\b"),
    re.compile(r"(?i)renew endpoint"),
    re.compile(r"UNCOMMON_AGENCY_"),
    re.compile(r"(?i)by-job"),
    re.compile(r"(?i)keep-warm|keep_warm"),
    re.compile(r"(?i)auto-download"),
    re.compile(r"(?i)latched until|until (?:the )?gateway restart"),
    re.compile(r"(?i)default chat model|default model is"),
)
_NEGATION = re.compile(
    r"(?i)\b(?:no|not|never|none|without|cannot|can't|doesn't|don't|isn't|"
    r"aren't|unshipped|unsupported)\b")


def _skill_files():
    root = SKILL_DIR.parent
    assert SKILL_DIR.is_dir(), f"the skill did not ship: no {SKILL_DIR}"
    for rel in _REQUIRED:
        assert (root / rel).is_file(), f"shipped skill file missing: {rel}"
    return sorted(root.rglob("*.md"))


def _frontmatter(text):
    assert text.startswith("---\n"), "SKILL.md has no frontmatter"
    end = text.index("\n---\n", 4)
    fields = {}
    for line in text[4:end].splitlines():
        assert "\t" not in line, "frontmatter contains a tab"
        if not line.strip():
            continue
        # Deliberately small YAML subset: flat ``key: value`` only.
        match = re.fullmatch(r"([A-Za-z_][\w-]*):[ ]+(.+)", line)
        assert match, f"frontmatter line is not flat key: value: {line!r}"
        key, value = match.groups()
        assert key not in fields, f"duplicate frontmatter key {key}"
        fields[key] = value.strip().strip("\"'")
    return fields


def test_the_skill_ships_with_loadable_frontmatter():
    _skill_files()
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    fields = _frontmatter(text)
    # Directory = id = frontmatter name, or discovery finds one name and
    # loads another.
    assert fields.get("name") == "uncommon-agency" == SKILL_DIR.name
    assert len(fields.get("description", "")) >= 80, (
        "the description is the trigger; a stub will not be selected")
    assert re.fullmatch(r"\d+\.\d+\.\d+", fields.get("version", "")), fields
    assert fields.get("license"), "frontmatter has no license"
    assert "Uncommon Agency" in text


def test_no_secret_address_path_or_host_coupling_ships():
    for path in _skill_files():
        text = path.read_text(encoding="utf-8")
        for word in _HOST_COUPLING:
            assert word not in text, f"{path.name} ships {word!r}"
        for ip in _IPV4.findall(text):
            assert ip in _ALLOWED_IPS, f"{path.name} ships address {ip}"
        for label, pattern in _FORBIDDEN_SHAPES:
            match = pattern.search(text)
            assert not match, f"{path.name} ships a {label}: {match.group(0)!r}"


def test_old_names_survive_only_in_the_migration_note():
    for path in _skill_files():
        text = path.read_text(encoding="utf-8")
        body = re.split(r"(?im)^#{1,3}\s+migration\b", text, maxsplit=1)[0]
        for word in _OLD_NAMES:
            assert word not in body, (
                f"{path.name} says {word!r} outside its migration note")


def test_no_unshipped_behaviour_is_promised():
    for path in _skill_files():
        text = path.read_text(encoding="utf-8")
        for token in _FORBIDDEN_TOKENS:
            assert token not in text, f"{path.name} promises {token!r}"
        # Code may not send what prose warns against.
        for block in re.findall(r"```python\n(.*?)```", text, re.S):
            for token in ('"stream"', "'stream'", '"job_id"', '"job_name"',
                          '"metadata"', "runnable_reason"):
                assert token not in block, f"{path.name} code sends {token}"
        prose = re.sub(r"\s+", " ", re.sub(r"```.*?```", " ", text, flags=re.S))
        for pattern in _NEGATED_ONLY:
            for match in pattern.finditer(prose):
                # Same sentence only: a negation in a neighbouring
                # sentence must not launder a positive claim.
                start = max(prose.rfind(c, 0, match.start()) for c in ".!?|") + 1
                ends = [prose.find(c, match.end()) for c in ".!?|"]
                end = min([e for e in ends if e != -1] or [len(prose)])
                context = prose[start:end]
                assert _NEGATION.search(context), (
                    f"{path.name} states unshipped behaviour without a "
                    f"negation: ...{context}...")


def test_the_safety_disclosures_are_present():
    # The regressions that matter most: a skill that drops the configured
    # secondary, the capability check, or default-deny is unsafe even if
    # every route in it exists.
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    for needle in ("policy.chat.secondary", "429", "failover_from",
                   "/mesh/policy", "capabilities", '"chat"',
                   "Default-deny", "possibly paid/off-box",
                   "never disable TLS verification",
                   "device address"):
        assert needle.lower() in text.lower(), f"SKILL.md lost {needle!r}"
    guide = (SKILL_DIR.parent / "AGENT-GUIDE.md").read_text(encoding="utf-8")
    for needle in ("policy.chat.secondary", "capabilities", "429"):
        assert needle in guide, f"AGENT-GUIDE.md lost {needle!r}"


def test_every_documented_route_is_exactly_allowed_and_real():
    if not GATEWAY.exists():
        raise AssertionError(f"no gateway source to check against: {GATEWAY}")
    source = GATEWAY.read_text(encoding="utf-8")
    documented = set()
    for path in _skill_files():
        for route in _ROUTE.findall(path.read_text(encoding="utf-8")):
            documented.add(route.rstrip("/") or route)
    assert "/v1/chat/completions" in documented
    assert "/mesh/health" in documented
    extra = sorted(documented - set(_ALLOWED_ROUTES))
    assert not extra, f"routes outside the exact allowlist: {extra}"
    for route in sorted(documented):
        needle = _ALLOWED_ROUTES[route]
        assert f'"{needle}"' in source or f"'{needle}'" in source, (
            f"the skill promises {route}, absent from the gateway source")


def test_python_snippets_compile():
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    blocks = re.findall(r"```python\n(.*?)```", text, re.S)
    assert blocks, "the skill lost its executable examples"
    compile("\n".join(blocks), "SKILL.md snippets", "exec")


def test_package_data_carries_the_skill():
    # In a checkout, the declarations themselves are checked so the next
    # build cannot drop the skill. An installed wheel has no pyproject;
    # there the required-file checks are the proof, and that layout is
    # asserted explicitly rather than passed over in silence.
    for candidate in (HERE / "pyproject.toml", HERE.parent / "pyproject.toml"):
        if candidate.exists():
            text = candidate.read_text(encoding="utf-8")
            for glob in ("skill/*.md", "skill/uncommon-agency/*.md"):
                assert glob in text, f"pyproject package-data lacks {glob}"
            if (SKILL_DIR / "references").is_dir():
                assert "skill/uncommon-agency/references/*.md" in text
            manifest = candidate.parent / "MANIFEST.in"
            assert manifest.is_file(), "pyproject without MANIFEST.in"
            assert "uncommon_agency/skill" in manifest.read_text(
                encoding="utf-8"), "MANIFEST.in does not carry the skill"
            return
    assert (HERE / "__init__.py").is_file(), (
        "no pyproject and not an installed package: packaging unproven")
    _skill_files()
