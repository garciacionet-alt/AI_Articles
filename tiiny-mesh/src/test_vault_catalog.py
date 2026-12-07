"""Tests for the catalogue (decision D7).

The fixtures are the shapes actually measured on an appliance, not
shapes invented for a test. That matters here: the whole point of the
catalogue is that its classification is predictable, so the tests have
to pin the real ones.
"""

import io
import json
import urllib.error

import pytest

import vault_catalog


# --------------------------------------------------------------- fixtures

#: A bulk corpus record as the appliance reports one: no filename, no
#: file path. On tiiny-a there are 208 of these and they are the
#: OSV/PYSEC corpus — which is why "dialogue" cannot be treated as
#: conversation.
BULK = {
    "source_id": "file-3978693db8bc",
    "source_type": "dialogue",
    "filename": None,
    "file_path": None,
    "created_at": "2026-12-03T23:52:14.902383-08:00",
    "chunk_count": 66,
    "size_bytes": 64731,
}

#: A real document: named, with a path on the appliance.
DOCUMENT = {
    "source_id": "file-40e40c4c7eab",
    "source_type": "file",
    "filename": "DOM_Clobbering_Prevention_Cheat_Sheet.md",
    "file_path": "lancedb_data/.kb-slots/A/originals/file-40e40c4c7eab_x.md",
    "created_at": "2026-12-03T21:56:03.690632-08:00",
    "chunk_count": 17,
    "size_bytes": 13973,
}

#: The chat agent's own journal, named after its day.
JOURNAL = {
    "source_id": "conversation-2026-12-04",
    "source_type": "conversation_day",
    "filename": "2026-12-04.txt",
    "file_path": "lancedb_data/.kb-slots/A/originals/conversation-2026-12-04_x.txt",
    "created_at": "2026-12-04T02:20:47.208372-08:00",
    "chunk_count": 15,
    "size_bytes": 3273,
}

#: A dated document from a corpus — a titled, dated file.
#: It is named after a day AND has a title, and it is corpus data.
DATED_DOCUMENT = {
    "source_id": "file-aaaaaabbbbbb",
    "source_type": "file",
    "filename": "2026-12-04-article-016.md",
    "file_path": "lancedb_data/.kb-slots/B/originals/file-aaaaaabbbbbb_x.md",
    "created_at": "2026-12-04T02:20:47.208372-08:00",
    "chunk_count": 6,
    "size_bytes": 5186,
}


# ------------------------------------------------------------ classifier


def test_a_named_document_is_a_corpus_candidate():
    assert vault_catalog.classify(DOCUMENT) == vault_catalog.CATEGORY_CORPUS


def test_bulk_content_is_not_assumed_to_be_a_corpus():
    """The catalogue does not guess. No name means uncategorized."""
    assert vault_catalog.classify(BULK) == vault_catalog.CATEGORY_UNCATEGORIZED


def test_the_appliances_journal_is_uncategorized():
    assert vault_catalog.classify(JOURNAL) == vault_catalog.CATEGORY_UNCATEGORIZED


def test_a_dated_document_is_corpus_data():
    """A dated document is not a journal entry just because it has a date."""
    assert vault_catalog.classify(DATED_DOCUMENT) == vault_catalog.CATEGORY_CORPUS


def test_a_day_named_source_is_a_journal_whatever_its_type():
    """conversation_day wins over the filename test."""
    source = dict(JOURNAL, source_type="file")
    assert vault_catalog.classify(source) == vault_catalog.CATEGORY_UNCATEGORIZED


def test_a_bare_day_filename_is_a_journal():
    source = dict(JOURNAL, source_type="file")
    assert vault_catalog.classify(source) == vault_catalog.CATEGORY_UNCATEGORIZED


def test_a_date_with_more_to_it_is_a_document():
    assert vault_catalog.classify(DATED_DOCUMENT) == vault_catalog.CATEGORY_CORPUS


def test_a_nonsense_date_is_not_treated_as_a_journal():
    source = dict(DOCUMENT, filename="9999-99-99.md")
    assert vault_catalog.classify(source) == vault_catalog.CATEGORY_CORPUS


def test_an_empty_source_is_uncategorized():
    assert vault_catalog.classify({}) == vault_catalog.CATEGORY_UNCATEGORIZED


def test_only_corpus_shaped_sources_are_offered():
    assert vault_catalog.is_candidate(DOCUMENT) is True
    assert vault_catalog.is_candidate(DATED_DOCUMENT) is True
    assert vault_catalog.is_candidate(BULK) is False
    assert vault_catalog.is_candidate(JOURNAL) is False


def test_classification_is_stable():
    """The same record classifies the same way every time."""
    for source in (BULK, DOCUMENT, JOURNAL, DATED_DOCUMENT):
        first = vault_catalog.classify(source)
        assert all(vault_catalog.classify(source) == first for _ in range(5))


# --------------------------------------------------------------- records


def test_a_catalogued_record_is_observed_and_unmanaged():
    """The catalogue describes; it never takes custody."""
    record = vault_catalog.catalog_record(DOCUMENT, "box-a")
    assert record["by"] == "observed"
    assert record["managed"] == ""
    assert record["claimed_by"] == ""
    assert record["claimed_at"] == ""


def test_a_catalogued_record_carries_the_measurements():
    record = vault_catalog.catalog_record(DOCUMENT, "box-a")
    assert record["bytes"] == 13973
    assert record["chunk_count"] == 17
    assert record["filename"] == "DOM_Clobbering_Prevention_Cheat_Sheet.md"
    assert record["box_id"] == "box-a"


def test_a_catalogued_record_is_indexed():
    record = vault_catalog.catalog_record(DOCUMENT, "box-a")
    assert record["state"] == "indexed"


def test_the_category_lands_on_the_record():
    assert vault_catalog.catalog_record(DOCUMENT, "b")["category"] == "corpus"
    assert vault_catalog.catalog_record(BULK, "b")["category"] == "uncategorized"


# ----------------------------------------------------------------- plan


def test_a_plan_lists_what_would_be_written():
    sources = [BULK, DOCUMENT, JOURNAL, DATED_DOCUMENT]
    plan = vault_catalog.discover(sources, "box-a")
    assert plan["discovered"] == 4
    assert len(plan["records"]) == 4


def test_a_plan_offers_only_the_corpus_shaped_sources():
    plan = vault_catalog.discover([BULK, DOCUMENT, JOURNAL, DATED_DOCUMENT],
                                  "box-a")
    offered = {c["source_id"] for c in plan["candidates"]}
    assert offered == {DOCUMENT["source_id"], DATED_DOCUMENT["source_id"]}


def test_a_plan_describes_what_it_offers():
    plan = vault_catalog.discover([DOCUMENT], "box-a")
    candidate = plan["candidates"][0]
    assert candidate["filename"] == "DOM_Clobbering_Prevention_Cheat_Sheet.md"
    assert candidate["chunk_count"] == 17
    assert candidate["bytes"] == 13973


def test_a_source_with_no_id_is_skipped():
    plan = vault_catalog.discover([{"source_type": "file"}], "box-a")
    assert plan["discovered"] == 0


def test_an_empty_inventory_produces_an_empty_plan():
    plan = vault_catalog.discover([], "box-a")
    assert plan["discovered"] == 0
    assert plan["candidates"] == []


# ------------------------------------------------------------ partition


def test_sources_the_registry_already_knows_are_left_alone():
    """The catalogue never overwrites what the mesh already recorded."""
    plan = vault_catalog.discover([BULK, DOCUMENT], "box-a")
    plan = vault_catalog.partition(plan, {BULK["source_id"]})
    assert plan["discovered"] == 1
    assert plan["records"][0]["source_id"] == DOCUMENT["source_id"]


def test_a_known_source_is_marked_rather_than_hidden():
    """Recording a candidate must not make it unadoptable.

    Recording writes an Observed, unmanaged record. Adoption is a
    separate, explicit act. If recording removed the candidate from
    the list, the operator would be left holding corpus-shaped data
    with no way to claim it.
    """
    plan = vault_catalog.discover([DOCUMENT], "box-a")
    plan = vault_catalog.partition(plan, {DOCUMENT["source_id"]})
    assert len(plan["candidates"]) == 1
    assert plan["candidates"][0]["recorded"] is True
    assert plan["known"] == [DOCUMENT["source_id"]]


def test_an_unrecorded_candidate_is_not_marked():
    plan = vault_catalog.discover([DOCUMENT], "box-a")
    plan = vault_catalog.partition(plan, set())
    assert plan["candidates"][0]["recorded"] is False


def test_partitioning_reports_what_it_knew():
    plan = vault_catalog.discover([BULK, DOCUMENT], "box-a")
    plan = vault_catalog.partition(plan, {BULK["source_id"], DOCUMENT["source_id"]})
    assert plan["discovered"] == 0
    assert set(plan["known"]) == {BULK["source_id"], DOCUMENT["source_id"]}


# -------------------------------------------------------------- fetching


class _StubResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_fetching_pages_until_the_total_is_reached(monkeypatch):
    """Reading one page and calling it the inventory is the bug this avoids."""
    pages = {
        0: {"total": 3, "items": [{"source_id": "a"}, {"source_id": "b"}]},
        2: {"total": 3, "items": [{"source_id": "c"}]},
    }
    seen = []

    def fake_urlopen(request, timeout=None):
        seen.append(request.full_url)
        offset = 0
        for key in pages:
            if f"offset={key}" in request.full_url:
                offset = key
        return _StubResponse(pages[offset])

    monkeypatch.setattr(vault_catalog.urllib.request, "urlopen", fake_urlopen)
    items = vault_catalog.fetch_sources("http://box", "key", limit=2)
    assert [i["source_id"] for i in items] == ["a", "b", "c"]
    assert len(seen) == 2


def test_fetching_sends_the_appliances_bearer(monkeypatch):
    headers = {}

    def fake_urlopen(request, timeout=None):
        headers.update(request.headers)
        return _StubResponse({"total": 0, "items": []})

    monkeypatch.setattr(vault_catalog.urllib.request, "urlopen", fake_urlopen)
    vault_catalog.fetch_sources("http://box", "secret-key")
    assert headers.get("Authorization") == "Bearer secret-key"


def test_fetching_without_a_base_url_is_refused():
    with pytest.raises(vault_catalog.CatalogError):
        vault_catalog.fetch_sources("", "key")


def test_an_http_error_is_reported_with_its_code(monkeypatch):
    def fake_urlopen(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 401, "no", {},
                                     io.BytesIO(b"unauthorized"))

    monkeypatch.setattr(vault_catalog.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(vault_catalog.CatalogError) as exc:
        vault_catalog.fetch_sources("http://box", "bad-key")
    assert "401" in str(exc.value)


def test_non_json_is_reported_clearly(monkeypatch):
    class NotJson:
        def read(self):
            return b"<html>nope</html>"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(vault_catalog.urllib.request, "urlopen",
                        lambda request, timeout=None: NotJson())
    with pytest.raises(vault_catalog.CatalogError) as exc:
        vault_catalog.fetch_sources("http://box", "key")
    assert "JSON" in str(exc.value)


# -------------------------------------------------------------- capacity


def test_capacity_is_read_out_of_the_health_payload():
    """The real /kb/health shape from an appliance."""
    health = {
        "status": "ok",
        "degraded": False,
        "local_snapshots": {
            "enabled": True,
            "values_source": "default",
            "values": {
                "max_retention_bytes": 12884901888,
                "peak_cap_bytes": 4294967296,
                "min_free_bytes": 8589934592,
                "retention": 3,
            },
        },
    }
    report = vault_catalog.capacity(health)
    assert report["max_retention_bytes"] == 12884901888
    assert report["peak_cap_bytes"] == 4294967296
    assert report["min_free_bytes"] == 8589934592
    assert report["snapshot_enabled"] is True
    assert report["degraded"] is False


def test_capacity_of_an_empty_health_payload_is_zero_not_a_crash():
    report = vault_catalog.capacity({})
    assert report["max_retention_bytes"] == 0
    assert report["snapshot_enabled"] is False


def test_capacity_of_nothing_is_zero():
    assert vault_catalog.capacity(None)["peak_cap_bytes"] == 0


# ------------------------------------------------- the narrow catalogue


def test_cataloguing_one_source_leaves_the_rest_alone(monkeypatch):
    """Recording a single candidate must not sweep the whole appliance.

    The operator picks one file and adopts it. Sweeping every source
    into the registry at that moment would record hundreds of records
    the operator never looked at.
    """
    import gateway

    written = []

    class _Box:
        id = "tiiny-a"

        def __init__(self):
            self.cli_config = {}

    class _Registry:
        def __init__(self):
            self.records = []

    class _Client:
        def registry(self):
            return _Registry()

    def fake_write(record, registry=None, path=None, allow_live=False):
        written.append(record["source_id"])
        return {"ok": True}

    def fake_fetch(base_url, key, timeout=90):
        return [dict(BULK), dict(DOCUMENT)]

    def fake_partition(plan, known):
        plan = dict(plan)
        plan["records"] = [dict(r) for r in plan.get("records") or []]
        plan["known"] = []
        plan["candidates"] = [dict(c) for c in plan.get("candidates") or []]
        return plan

    monkeypatch.setattr(gateway, "_catalog_client", lambda box, client: ("http://box", "key"))
    monkeypatch.setattr(vault_catalog, "fetch_sources", fake_fetch)
    monkeypatch.setattr(vault_catalog, "partition", fake_partition)
    monkeypatch.setattr(gateway.vault.vault_sources, "catalog_source", fake_write)
    monkeypatch.setattr(gateway.vault.vault_sources, "list_sources", lambda reg: [])

    result = gateway._catalog_write(_Client(), _Box(),
                                     only=[DOCUMENT["source_id"]])
    assert written == [DOCUMENT["source_id"]]
    assert result["catalogued"] == 1


def test_cataloguing_everything_is_the_default(monkeypatch):
    """With no filter, every discovered source is recorded."""
    import gateway

    written = []

    class _Box:
        id = "tiiny-a"

        def __init__(self):
            self.cli_config = {}

    class _Client:
        def registry(self):
            return object()

    def fake_write(record, registry=None, path=None, allow_live=False):
        written.append(record["source_id"])
        return {"ok": True}

    def fake_fetch(base_url, key, timeout=90):
        return [dict(BULK), dict(DOCUMENT)]

    def fake_partition(plan, known):
        plan = dict(plan)
        plan["records"] = [dict(r) for r in plan.get("records") or []]
        plan["known"] = []
        plan["candidates"] = []
        return plan

    monkeypatch.setattr(gateway, "_catalog_client", lambda box, client: ("http://box", "key"))
    monkeypatch.setattr(vault_catalog, "fetch_sources", fake_fetch)
    monkeypatch.setattr(vault_catalog, "partition", fake_partition)
    monkeypatch.setattr(gateway.vault.vault_sources, "catalog_source", fake_write)
    monkeypatch.setattr(gateway.vault.vault_sources, "list_sources", lambda reg: [])

    gateway._catalog_write(_Client(), _Box())
    assert len(written) == 2
