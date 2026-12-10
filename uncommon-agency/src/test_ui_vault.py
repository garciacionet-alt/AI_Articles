"""The Vaults tab's copy has to stay in step with what the mesh does.

A badge that says "observed" where the mesh means "unmanaged" is not a
wording problem: it tells the operator the wrong thing about whether a
source can be deleted. These tests fail the moment the two drift.
"""

import os
import re

HERE = os.path.dirname(os.path.abspath(__file__))
UI = os.path.join(HERE, "ui")

HTML = os.path.join(UI, "index.html")
JS = os.path.join(UI, "mesh-dashboard.js")
CSS = os.path.join(UI, "mesh-dashboard.css")


def _js():
    return open(JS, encoding="utf-8").read()


def _html():
    return open(HTML, encoding="utf-8").read()


def _css():
    return open(CSS, encoding="utf-8").read()


def _configured_subjects():
    """The subject names this installation is configured with.

    Read from the shipped configuration rather than written into the
    test, so the check follows the configuration instead of a snapshot
    of it. A subject named in the test would put the very string the
    test forbids into the published tree.
    """
    import json

    for name in ("config.example.json",
                 os.path.join("uncommon_agency", "config.example.json")):
        path = os.path.join(HERE, name)
        if not os.path.exists(path):
            continue
        try:
            data = json.loads(open(path, encoding="utf-8").read())
        except ValueError:
            continue
        vault = data.get("vault")
        subjects = vault.get("subjects") if isinstance(vault, dict) else None
        if isinstance(subjects, dict):
            return [str(k) for k in subjects if str(k)]
    return []


# ----------------------------------------------------------- custody badge


def test_the_badge_shows_custody_not_provenance():
    """The row badge must say managed/unmanaged.

    `by` is provenance - who WROTE the source. `managed` is custody - who
    is RESPONSIBLE for it. Only the second decides whether the source can
    be evicted, and a badge that shows the first answers the wrong
    question.
    """
    js = _js()
    body = js[js.index("function vaultLoadSources() {"):]
    body = body[:body.index("\n  function ")]
    assert 'rec.managed === "managed"' in body
    assert '"managed" : "unmanaged"' in body
    # The old label must be gone from the badge.
    assert '"owned" : "observed"' not in body


def test_the_badge_explains_custody_in_its_tooltip():
    js = _js()
    body = js[js.index("function vaultLoadSources() {"):]
    body = body[:body.index("\n  function ")]
    assert "evicted and deleted" in body
    assert "nobody is responsible" in body.lower() or "Nobody is responsible" in body


def test_the_inventory_counts_custody():
    js = _js()
    body = js[js.index("function vaultLoadSources() {"):]
    body = body[:body.index("\n  function ")]
    assert '"managed", fmtInt(data.managed)' in body
    assert '"unmanaged", fmtInt(data.unmanaged)' in body


def test_the_gateway_reports_custody_counts():
    """The counts the badge shows have to come from the gateway."""
    gw = open(os.path.join(HERE, "gateway.py"), encoding="utf-8").read()
    assert '"managed": sum(1 for r in records' in gw
    assert '"unmanaged": sum(1 for r in records' in gw


# ------------------------------------------------------------ guide button


def test_the_guide_button_is_on_the_vaults_tab():
    html = _html()
    panel = html[html.index('id="panel-vaults"'):html.index('id="panel-vaults"') + 6000]
    assert 'id="vault-guide-btn"' in panel


def test_the_guide_covers_every_point_it_promises():
    """The guide has to cover the things it is there to cover.

    Each string below is a promise the guide makes to the operator. If
    one goes missing, the guide is no longer answering the question it
    was written to answer.
    """
    js = _js()
    body = js[js.index("var VAULT_GUIDE = {"):]
    body = body[:body.index("\n  function ensureGuideDialog()")]
    # a. the vault is shared
    assert "TiinyOS" in body
    assert "semantic memory" in body
    # b. the use case - small coding models, current security threats
    assert "small coding model" in body
    assert "security" in body.lower()
    # c. public sources
    assert "OWASP" in body
    assert "DevDocs" in body
    assert "Open Source Vulnerabilities" in body
    # d. limited capacity, and filter before importing
    assert "limited storage capacity" in body
    assert "filter" in body
    # e. the companion skill, and sub-agents
    assert "skill" in body
    assert "sub-agent" in body
    # f. file names, with their source
    assert "Cheat_Sheet.md" in body
    assert "db.json" in body


def test_the_guide_names_no_subject():
    """The guide ships to the public tree, so it may not name a subject.

    The corpus in the demonstration is one user's choice, not the
    product's. A subject name in published copy would tell every reader
    which corpus the author happened to be using.

    The banned names are read from the shipped configuration rather
    than written into this test, so the rule keeps holding when the
    corpus changes and the test does not have to be rewritten with it.
    A name written into the test would be the very leak it forbids.
    """
    body = _js()[_js().index("var VAULT_GUIDE = {"):]
    body = body[:body.index("\n  function ensureGuideDialog()")]
    subjects = _configured_subjects()
    assert subjects, "no subject was found to check against"
    for subject in subjects:
        assert subject.lower() not in body.lower(), subject


def test_the_guide_dialog_is_a_real_modal():
    js = _js()
    body = js[js.index("function ensureGuideDialog() {"):]
    body = body[:body.index("\n  function ")]
    assert "showModal" in js
    assert "guide-dialog" in body
    assert 'addEventListener("close"' in body


def test_escape_closes_the_guide():
    js = _js()
    key = js[js.index('if (ev.key !== "Escape") return;'):]
    key = key[:key.index("\n  });")]
    assert "closeGuide()" in key


def test_the_guide_has_styling():
    css = _css()
    assert ".guide-dialog" in css
    assert ".guide-example" in css
    assert ".vault-guide-btn" in css


# ------------------------------------------------------------ vault contents


def test_the_vault_contents_section_exists_and_has_help():
    html = _html()
    assert 'aria-labelledby="h-vault-discover"' in html
    js = _js()
    assert '"h-vault-discover": {' in js


def test_the_scan_and_record_actions_are_separate():
    """A scan must not write anything.

    The operator sees the catalogue before it exists, so the scan is a
    read and the recording is a separate action.
    """
    js = _js()
    scan = js[js.index("function vaultScan() {"):]
    scan = scan[:scan.index("\n  function ")]
    assert "vaultGet(" in scan
    assert "vaultPost(" not in scan


def test_recording_never_claims():
    """Recording writes observed, unmanaged rows. Only adopting claims."""
    js = _js()
    catalog = js[js.index("function vaultCatalog() {"):]
    catalog = catalog[:catalog.index("\n  function ")]
    assert "/mesh/vault/catalog" in catalog
    # It must not call the adopt route. The word "adopt" may appear in
    # the message it shows the operator - what matters is which route it
    # calls.
    assert "/mesh/vault/adopt" not in catalog
    assert "/mesh/vault/claim" not in catalog


def test_adopting_asks_for_a_corpus_name():
    """A candidate is not a claim until it is named and claimed."""
    js = _js()
    adopt = js[js.index("var adopt = make("):]
    adopt = adopt[:adopt.index("\n      row.appendChild(adopt);")]
    assert "window.prompt" in adopt
    assert "/mesh/vault/adopt" in adopt


def test_the_capacity_is_read_from_the_appliance():
    """The budget is the appliance's own. The mesh cannot measure the
    disk without root, and a solution that needed root would not be
    installable by the people meant to use it."""
    js = _js()
    cap = js[js.index("function vaultCapacity() {"):]
    cap = cap[:cap.index("\n  function ")]
    assert "/mesh/vault/capacity" in cap
    gw = open(os.path.join(HERE, "gateway.py"), encoding="utf-8").read()
    assert "vault_catalog.fetch_health" in gw


def test_the_budget_line_says_it_is_a_limit():
    """The line has to say what it is. A bare number reads as a
    measurement, and the appliance reports configured limits."""
    js = _js()
    render = js[js.index("function vaultRenderCapacity(report) {"):]
    render = render[:render.index("\n  function ")]
    assert "budget" in render


# ------------------------------------------------------------------ helpers


def test_vault_files_are_listed_as_they_are():
    """The examples must name real files, or the guide is teaching a
    corpus that does not exist."""
    js = _js()
    body = js[js.index("var VAULT_GUIDE = {"):]
    body = body[:body.index("\n  function ensureGuideDialog()")]
    assert "DOM_Clobbering_Prevention_Cheat_Sheet.md" in body
    assert "python/db.json" in body


if __name__ == "__main__":
    import sys
    failures = 0
    for name, fn in sorted(list(globals().items())):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("PASS", name)
            except AssertionError as e:
                failures += 1
                print("FAIL", name, "->", e)
    sys.exit(1 if failures else 0)


# ------------------------------------------------- recorded vs adopted


def test_a_recorded_candidate_stays_in_the_list():
    """Recording must not make a candidate unadoptable.

    Recording writes an Observed, unmanaged record. Adoption is a
    separate, explicit act. If the candidate list were filtered to
    sources the registry had never seen, every candidate would vanish
    the moment it was recorded, and the operator would be left holding
    corpus data with no way to claim it.
    """
    js = _js()
    body = js[js.index("function vaultRenderCandidates("):]
    body = body[:body.index("\n  function ")]
    assert "recorded=c.get(\"source_id\") in known" not in body
    assert "c.recorded" in body


def test_the_candidate_row_says_whether_it_is_recorded():
    js = _js()
    body = js[js.index("function vaultRenderCandidates("):]
    body = body[:body.index("\n  function ")]
    assert '"recorded" : "not recorded"' in body


def test_adopting_an_unrecorded_candidate_records_it_first():
    """The adopt path records, then adopts - in that order.

    An unrecorded source has no registry row to adopt. Recording it
    first is what gives adoption something to claim.
    """
    js = _js()
    body = js[js.index("function vaultRenderCandidates("):]
    body = body[:body.index("\n  function ")]
    assert "/mesh/vault/catalog" in body
    assert "only: [c.source_id]" in body
    assert "/mesh/vault/adopt" in body
    # The catalog call must come first.
    assert body.index("/mesh/vault/catalog") < body.index("/mesh/vault/adopt")


def test_recording_the_whole_box_still_works():
    """The record button catalogues everything, not one source."""
    js = _js()
    body = js[js.index("function vaultCatalog() {"):]
    body = body[:body.index("\n  function ")]
    assert "/mesh/vault/catalog" in body
    assert "only:" not in body


def test_cataloguing_keeps_the_candidates_on_screen():
    """After recording, the plan is re-read, not thrown away."""
    js = _js()
    body = js[js.index("function vaultCatalog() {"):]
    body = body[:body.index("\n  function ")]
    assert "vaultState.scan = null" not in body
    assert "vaultScan();" in body
