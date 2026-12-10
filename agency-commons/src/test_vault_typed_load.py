#!/usr/bin/env python3
"""Tests for the typed managed load - D7.

A corpus has a declared content type, and the type decides the shape of
the passages. That shape has to be the same whether the corpus arrives
through a bundle or through a refresh on the box, or the same question
gets two different answers depending on how the corpus was loaded.

So the typed route chunks the text HERE, in the mesh, with the rule the
declared type asks for, and writes the passages through /kb/add-batch.
The appliance is never asked to chunk anything.

/kb/add-batch APPENDS and never answers 409, which means the mesh has to
know what is already indexed before it writes. That knowledge is the
source-id index, read once when the job starts.

These tests are offline. No appliance is contacted, the live registry is
never touched, and every registry path points at a temporary directory.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import re
import sys
import tempfile
from pathlib import Path
from unittest import TestCase, main
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import vault  # noqa: E402
import vault_catalog  # noqa: E402
import vault_ingest  # noqa: E402
import vault_load  # noqa: E402
import vault_upload  # noqa: E402


# ---------------------------------------------------------------- helpers


def _make_bundle(tmp_dir: Path, n_files: int = 2,
                 content: str | None = None) -> Path:
    """Create a minimal bundle in tmp_dir and return the manifest path."""
    sources = []
    for i in range(n_files):
        fname = f"file-{i}.md"
        body = (content if content is not None
                else f"# File {i}\n\nThis is the content of file {i}.\n")
        raw = body.encode("utf-8")
        (tmp_dir / fname).write_bytes(raw)
        sources.append({
            "filename": fname,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
            "published_at": "2026-12-01T00:00:00+0000",
            "source_url": f"https://example.com/{fname}",
            "publisher": "Test Publisher",
        })
    manifest = {
        "box_id": "test-box",
        "corpus": "test-corpus",
        "subject": "test-subject",
        "sources": sources,
    }
    path = tmp_dir / "bundle.json"
    path.write_text(json.dumps(manifest, indent=2))
    return path


def _make_runner(tmp_dir: Path, **kwargs) -> vault_load.LoadRunner:
    """A LoadRunner whose registry and job records live in tmp_dir."""
    return vault_load.LoadRunner(
        base_url="http://127.0.0.1:5003",
        auth_key="test-key-12345",
        registry_path=str(tmp_dir / "registry.json"),
        allow_live=True,
        **kwargs,
    )


def _records(tmp_dir: Path) -> list[dict]:
    """The registry's source records, read back from disk."""
    path = tmp_dir / "registry.json"
    if not path.exists():
        return []
    registry = json.loads(path.read_text())
    sources = registry.get("sources")
    return list(sources) if isinstance(sources, list) else []


class _Recorder:
    """Records what the typed route handed to the appliance."""

    def __init__(self, result=None, status: int = 200):
        self.calls: list[dict] = []
        self._result = result
        self._status = status

    def __call__(self, base_url, key, filename, chunks, source_id=None):
        self.calls.append({
            "base_url": base_url,
            "key": key,
            "filename": filename,
            "chunks": list(chunks),
            "source_id": source_id,
        })
        if self._result is not None:
            return self._result, self._status
        return ({"source_id": source_id or "",
                 "filename": filename,
                 "chunk_count": len(chunks)}, self._status)

    @property
    def filenames(self) -> list[str]:
        return [call["filename"] for call in self.calls]


def _stub_legacy(base_url, key, filename, content, source_id=None,
                 timestamp=None):
    """The legacy injectable: (result_dict, 200)."""
    return ({"source_id": source_id or "",
             "filename": filename,
             "sha256": hashlib.sha256(content).hexdigest(),
             "bytes": len(content)}, 200)


def _known_chunkers() -> set:
    """The chunking rules the shared chunker actually implements.

    Read out of the chunker's own source rather than from a second list
    kept beside it: a list kept beside it could fall behind, and then
    this test would check the map against a rule that no longer exists.
    """
    source = inspect.getsource(vault_ingest.chunk_text)
    return set(re.findall(r'kind == "([a-z\-]+)"', source))


# ---------------------------------------------------------------- the route


class TestRouteSelection(TestCase):
    """Which route a load takes.

    The route decides who chunks the text. The mesh chunks it on the
    typed route, so a corpus has one shape of passage everywhere. The
    legacy route hands the file to the appliance and lets the appliance
    chunk it, which is how a corpus stays a FILE source on the
    appliance.

    An injected seam is how a test asks for a route: the legacy seam
    means the legacy route, the typed seam means the typed route, and
    the typed seam wins when both are injected - the typed route is the
    stricter one, and a test that injects both is asking for the strict
    behaviour.
    """

    def test_the_typed_seam_selects_the_typed_route(self):
        with tempfile.TemporaryDirectory() as td:
            runner = _make_runner(Path(td), ingest_chunks=_Recorder())
            self.assertEqual(runner.resolve_route(""), vault_load.ROUTE_TYPED)

    def test_the_legacy_seam_selects_the_legacy_route(self):
        with tempfile.TemporaryDirectory() as td:
            runner = _make_runner(Path(td), ingest=_stub_legacy)
            self.assertEqual(runner.resolve_route(""), vault_load.ROUTE_LEGACY)

    def test_the_typed_seam_wins_when_both_are_injected(self):
        with tempfile.TemporaryDirectory() as td:
            runner = _make_runner(Path(td), ingest=_stub_legacy,
                                  ingest_chunks=_Recorder())
            self.assertEqual(runner.resolve_route(""), vault_load.ROUTE_TYPED)

    def test_a_load_with_no_seam_takes_the_typed_route(self):
        """The mesh owns the chunk shape, so the mesh chunks."""
        with tempfile.TemporaryDirectory() as td:
            runner = _make_runner(Path(td))
            self.assertEqual(runner.resolve_route(""), vault_load.ROUTE_TYPED)

    def test_a_caller_may_ask_for_the_legacy_route(self):
        with tempfile.TemporaryDirectory() as td:
            runner = _make_runner(Path(td))
            self.assertEqual(runner.resolve_route("legacy"),
                             vault_load.ROUTE_LEGACY)

    def test_a_caller_may_ask_for_the_typed_route(self):
        with tempfile.TemporaryDirectory() as td:
            runner = _make_runner(Path(td))
            self.assertEqual(runner.resolve_route("typed"),
                             vault_load.ROUTE_TYPED)

    def test_an_unknown_route_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            runner = _make_runner(Path(td))
            with self.assertRaises(ValueError) as caught:
                runner.resolve_route("sideways")
            self.assertIn("sideways", str(caught.exception))

    def test_a_job_that_asks_for_an_unknown_route_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir)
            runner = _make_runner(tmp_dir)
            with self.assertRaises(ValueError):
                runner.start(subject="s", corpus="c",
                             bundle_path=str(manifest), route="sideways")

    def test_the_job_record_says_which_route_it_took(self):
        """A job that says only what was ASKED for leaves the operator
        guessing which path wrote their corpus."""
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir)
            recorder = _Recorder()
            runner = _make_runner(tmp_dir, ingest_chunks=recorder,
                                  source_index=lambda *a: {})
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest))
            final = runner.wait(result["job_id"], timeout=15)
            self.assertEqual(final["effective_route"], vault_load.ROUTE_TYPED)
            self.assertEqual(final["route"], "")

    def test_the_job_record_says_the_legacy_route_when_that_is_what_ran(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir)
            runner = _make_runner(tmp_dir, ingest=_stub_legacy)
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest))
            final = runner.wait(result["job_id"], timeout=15)
            self.assertEqual(final["effective_route"],
                             vault_load.ROUTE_LEGACY)


# --------------------------------------------------------------- chunking


class TestTypedChunking(TestCase):
    """The declared type decides the shape of the passages.

    This is the whole point of D7: a corpus declared as code is chunked
    by symbol, a corpus declared as a conversation is chunked by turn,
    and the appliance is handed passages that are already shaped that
    way. The appliance never gets to decide.
    """

    def _chunks_for(self, data_type: str, body: str) -> list:
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=1, content=body)
            recorder = _Recorder()
            runner = _make_runner(tmp_dir, ingest_chunks=recorder,
                                  source_index=lambda *a: {})
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest),
                                  data_type=data_type)
            runner.wait(result["job_id"], timeout=15)
            self.assertEqual(len(recorder.calls), 1)
            return recorder.calls[0]["chunks"]

    def test_the_declared_type_picks_the_chunker(self):
        """The chunker the type asks for is the chunker that runs."""
        body = ("def alpha():\n    return 1\n\n"
                "def beta():\n    return 2\n\n"
                "def gamma():\n    return 3\n")
        code_chunks = self._chunks_for("code", body)
        text_chunks = self._chunks_for("general-text", body)
        self.assertNotEqual(code_chunks, text_chunks)
        # The code chunker splits on symbols, so each def is its own
        # passage. The markdown chunker would take the whole thing.
        self.assertGreaterEqual(len(code_chunks), 3)
        self.assertTrue(any("gamma" in chunk for chunk in code_chunks))

    def test_a_conversation_is_chunked_by_turn(self):
        body = ("Alice: Hello there.\n"
                "Bob: Hi Alice, how are you?\n"
                "Alice: Very well, thanks.\n")
        chunks = self._chunks_for("conversations", body)
        self.assertGreaterEqual(len(chunks), 2)
        self.assertTrue(any("Bob" in chunk for chunk in chunks))
        # The turn's speaker is the label on its passage.
        self.assertTrue(chunks[0].startswith("[Alice]"))

    def test_the_chunks_are_the_ones_the_shared_chunker_makes(self):
        """The typed route uses the SAME chunker the refresh path uses.

        Two copies of the chunking rules would drift, and a corpus
        refreshed after it was loaded would come back with different
        passages than it went in with.
        """
        body = "# Title\n\nSome text with a heading.\n\n## Section\n\nMore.\n"
        chunks = self._chunks_for("general-text", body)
        expected = vault_ingest.chunk_text(body, "markdown", "file-0.md")
        self.assertEqual(chunks, expected)

    def test_the_chunker_follows_the_type_not_the_name(self):
        """A corpus called "notes.md" declared as code is chunked as code.

        The name is the operator's; it says nothing about the content.
        """
        body = "def alpha():\n    return 1\n\ndef beta():\n    return 2\n"
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=1, content=body)
            recorder = _Recorder()
            runner = _make_runner(tmp_dir, ingest_chunks=recorder,
                                  source_index=lambda *a: {})
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest),
                                  data_type="code")
            runner.wait(result["job_id"], timeout=15)
            self.assertEqual(recorder.calls[0]["chunks"],
                             vault_ingest.chunk_text(body, "code-symbols",
                                                     "file-0.md"))

    def test_an_undeclared_type_falls_back_to_the_default(self):
        chunks = self._chunks_for("general-text", "# Title\n\nText.\n")
        self.assertTrue(chunks)

    def test_a_file_with_no_passages_is_written_with_zero_chunks(self):
        """A file whose content yields no passages is not a failure.

        The record is written with a count of zero, so the corpus's
        inventory stays honest, and the appliance is NOT sent a batch
        with nothing in it. Reporting a failure for a file that simply
        has nothing in it would train the operator to ignore failures.

        The type used here is one whose rule finds nothing in an empty
        file. The markdown rule does not: it yields one passage
        carrying the file's title, which is what the refresh path
        produces for the same file, and the typed path has to match it
        passage for passage.
        """
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=1, content="")
            recorder = _Recorder()
            runner = _make_runner(tmp_dir, ingest_chunks=recorder,
                                  source_index=lambda *a: {})
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest),
                                  data_type="reference-docs")
            final = runner.wait(result["job_id"], timeout=15)
            self.assertEqual(final["state"], "done")
            self.assertEqual(final["failed"], 0)
            self.assertEqual(final["succeeded"], 1)
            records = _records(tmp_dir)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["chunk_count"], 0)
            # Nothing to write, so nothing was written.
            self.assertEqual(recorder.calls, [])

    def test_the_markdown_rule_gives_an_empty_file_its_title_passage(self):
        """The typed route and the refresh path must agree, passage for
        passage, on the same file."""
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=1, content="")
            recorder = _Recorder()
            runner = _make_runner(tmp_dir, ingest_chunks=recorder,
                                  source_index=lambda *a: {})
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest),
                                  data_type="general-text")
            runner.wait(result["job_id"], timeout=15)
            self.assertEqual(recorder.calls[0]["chunks"],
                             vault_ingest.chunk_text("", "markdown",
                                                     "file-0.md"))


# ------------------------------------------------------------- attribution


class TestTypedAttribution(TestCase):
    """A typed source is attributed to the mesh, not to the appliance.

    A source written through /kb/add-batch is a MEMORY on the
    appliance. It has no filename there and never appears in the
    appliance's file list, so the mesh's registry is the only thing that
    knows it exists. That makes the registry load-bearing: a source
    with no record cannot be refreshed, cannot be evicted, and cannot
    be attributed to a corpus.
    """

    def test_the_record_names_the_corpus_and_the_subject(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=2)
            runner = _make_runner(tmp_dir, ingest_chunks=_Recorder(),
                                  source_index=lambda *a: {})
            result = runner.start(subject="test-subject",
                                  corpus="test-corpus",
                                  bundle_path=str(manifest),
                                  box_id="test-box")
            runner.wait(result["job_id"], timeout=15)
            records = _records(tmp_dir)
            self.assertEqual(len(records), 2)
            for record in records:
                self.assertEqual(record["corpus"], "test-corpus")
                self.assertEqual(record["subject"], "test-subject")
                self.assertEqual(record["box_id"], "test-box")
                self.assertEqual(record["by"], "bridge")

    def test_the_record_carries_the_chunk_count(self):
        """The count is what a refresh compares against, and what an
        operator reads to see whether the corpus actually landed."""
        body = "# One\n\nFirst passage.\n\n# Two\n\nSecond passage.\n"
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=1, content=body)
            runner = _make_runner(tmp_dir, ingest_chunks=_Recorder(),
                                  source_index=lambda *a: {})
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest))
            runner.wait(result["job_id"], timeout=15)
            records = _records(tmp_dir)
            expected = len(vault_ingest.chunk_text(body, "markdown",
                                                    "file-0.md"))
            self.assertEqual(records[0]["chunk_count"], expected)
            self.assertGreater(expected, 0)

    def test_the_record_carries_the_declared_type(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir)
            runner = _make_runner(tmp_dir, ingest_chunks=_Recorder(),
                                  source_index=lambda *a: {})
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest),
                                  data_type="conversations")
            runner.wait(result["job_id"], timeout=15)
            records = _records(tmp_dir)
            self.assertEqual(records[0]["data_type"], "conversations")

    def test_the_record_has_a_source_id(self):
        """A source with no id cannot be evicted.

        Eviction addresses a source by its id, so an empty id is a
        source the mesh can find and the appliance cannot.
        """
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir)
            runner = _make_runner(tmp_dir, ingest_chunks=_Recorder(),
                                  source_index=lambda *a: {})
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest))
            runner.wait(result["job_id"], timeout=15)
            records = _records(tmp_dir)
            self.assertTrue(records)
            for record in records:
                self.assertTrue(record["source_id"])
                self.assertTrue(record["source_id"].startswith("file-"))

    def test_the_source_id_is_the_same_for_the_same_file(self):
        """The id is derived from the name, so a re-load recognises it."""
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=1)
            runner = _make_runner(tmp_dir, ingest_chunks=_Recorder(),
                                  source_index=lambda *a: {})
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest))
            runner.wait(result["job_id"], timeout=15)
            records = _records(tmp_dir)
            self.assertEqual(records[0]["source_id"],
                             vault_upload.source_id_for("file-0.md"))


# ------------------------------------------------------------ idempotency


class TestTypedIdempotency(TestCase):
    """A repeated load does not duplicate the corpus.

    /kb/add-batch APPENDS. It never answers 409 for a source that is
    already there, so the mesh has to know what is already indexed
    before it writes. That knowledge is the source-id index, read once
    when the job starts.
    """

    def test_a_source_already_indexed_is_not_written_again(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=1)
            recorder = _Recorder()
            source_id = vault_upload.source_id_for("file-0.md")
            index = {source_id: {"source_id": source_id,
                                 "filename": "file-0.md",
                                 "chunk_count": 7}}
            runner = _make_runner(tmp_dir, ingest_chunks=recorder,
                                  source_index=lambda *a: index)
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest))
            final = runner.wait(result["job_id"], timeout=15)
            self.assertEqual(recorder.calls, [])
            self.assertEqual(final["conflicts"], 1)
            self.assertEqual(final["failed"], 0)
            self.assertEqual(final["succeeded"], 0)

    def test_a_skipped_source_is_still_recorded(self):
        """A source with no record cannot be refreshed or evicted.

        The appliance already holds the passages, but the mesh's
        registry is what attributes them to a corpus. Skipping the
        record would leave an indexed corpus that the mesh believes
        holds nothing.
        """
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=1)
            source_id = vault_upload.source_id_for("file-0.md")
            index = {source_id: {"source_id": source_id,
                                 "filename": "file-0.md",
                                 "chunk_count": 7}}
            runner = _make_runner(tmp_dir, ingest_chunks=_Recorder(),
                                  source_index=lambda *a: index)
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest))
            runner.wait(result["job_id"], timeout=15)
            records = _records(tmp_dir)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["source_id"], source_id)

    def test_a_skipped_source_keeps_the_appliances_chunk_count(self):
        """The appliance knows how many passages it holds.

        A record that said zero would be a lie about a source that is
        there with seven passages in it.
        """
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=1)
            source_id = vault_upload.source_id_for("file-0.md")
            index = {source_id: {"source_id": source_id,
                                 "filename": "file-0.md",
                                 "chunk_count": 7}}
            runner = _make_runner(tmp_dir, ingest_chunks=_Recorder(),
                                  source_index=lambda *a: index)
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest))
            runner.wait(result["job_id"], timeout=15)
            records = _records(tmp_dir)
            self.assertEqual(records[0]["chunk_count"], 7)

    def test_a_new_source_is_written_even_when_others_are_indexed(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=2)
            recorder = _Recorder()
            source_id = vault_upload.source_id_for("file-0.md")
            index = {source_id: {"source_id": source_id, "chunk_count": 3}}
            runner = _make_runner(tmp_dir, ingest_chunks=recorder,
                                  source_index=lambda *a: index)
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest))
            final = runner.wait(result["job_id"], timeout=15)
            self.assertEqual(recorder.filenames, ["file-1.md"])
            self.assertEqual(final["succeeded"], 1)
            self.assertEqual(final["conflicts"], 1)
            self.assertEqual(final["failed"], 0)

    def test_the_index_is_read_once_per_job(self):
        """Reading it per file would cost a full walk of the appliance's
        source list for every file in the corpus."""
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=3)
            reads = []

            def counting_index(base_url, key):
                reads.append((base_url, key))
                return {}

            runner = _make_runner(tmp_dir, ingest_chunks=_Recorder(),
                                  source_index=counting_index)
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest))
            runner.wait(result["job_id"], timeout=15)
            self.assertEqual(len(reads), 1)

    def test_a_job_that_cannot_read_the_index_does_not_write(self):
        """Without the index the mesh cannot tell what is already there,
        and /kb/add-batch would duplicate every passage. A load that
        cannot read the list stops; it does not guess."""
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=1)
            recorder = _Recorder()

            def broken_index(base_url, key):
                raise RuntimeError("the appliance is unreachable")

            runner = _make_runner(tmp_dir, ingest_chunks=recorder,
                                  source_index=broken_index)
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest))
            final = runner.wait(result["job_id"], timeout=15)
            self.assertEqual(final["state"], "failed")
            self.assertEqual(recorder.calls, [])
            self.assertTrue(final["errors"])
            self.assertIn("source list", str(final["errors"]))

    def test_the_legacy_route_does_not_need_the_index(self):
        """The legacy route gets its 409 from the appliance, so it does
        not read the source list at all."""
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=1)
            reads = []

            def counting_index(base_url, key):
                reads.append((base_url, key))
                return {}

            runner = _make_runner(tmp_dir, ingest=_stub_legacy,
                                  source_index=counting_index)
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest))
            runner.wait(result["job_id"], timeout=15)
            self.assertEqual(reads, [])


# ------------------------------------------------------------- the wire


class TestTypedWire(TestCase):
    """The request the typed route sends.

    The body is the one the on-box refresh worker sends, copied rather
    than paraphrased. A corpus loaded from a bundle and the same corpus
    refreshed on the box have to produce the same passages, so the two
    requests have to be the same request.
    """

    def test_the_source_id_is_derived_from_the_name(self):
        """The id comes from the NAME the appliance knows the source by.

        A bundle may carry "reports/2026/q1.md"; the appliance stores
        the passage as a memory with no filename at all, and a refresh
        of the same corpus on the box derives its id from the flat
        name in the staging directory. Deriving it from the
        bundle-relative path would give one file two ids and a corpus
        loaded twice.
        """
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=1)
            recorder = _Recorder()
            runner = _make_runner(tmp_dir, ingest_chunks=recorder,
                                  source_index=lambda *a: {})
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest))
            runner.wait(result["job_id"], timeout=15)
            self.assertEqual(recorder.calls[0]["source_id"],
                             vault_upload.source_id_for("file-0.md"))

    def test_the_appliance_is_handed_the_flat_name(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=1)
            recorder = _Recorder()
            runner = _make_runner(tmp_dir, ingest_chunks=recorder,
                                  source_index=lambda *a: {})
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest))
            runner.wait(result["job_id"], timeout=15)
            self.assertEqual(recorder.filenames, ["file-0.md"])

    def test_the_legacy_route_still_hands_over_the_whole_file(self):
        """The legacy route uploads a file. It does not chunk, and it
        does not refuse a source that is already there - the appliance
        answers 409 for that."""
        seen = {}

        def legacy(base_url, key, filename, content, source_id=None,
                   timestamp=None):
            seen["filename"] = filename
            seen["content"] = content
            return _stub_legacy(base_url, key, filename, content,
                                source_id=source_id, timestamp=timestamp)

        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=1)
            runner = _make_runner(tmp_dir, ingest=legacy)
            result = runner.start(subject="s", corpus="c",
                                  bundle_path=str(manifest))
            runner.wait(result["job_id"], timeout=15)
            self.assertEqual(seen["filename"], "file-0.md")
            self.assertIn(b"content of file", seen["content"])


class TestTypedChunkerMap(TestCase):
    """Every declared type has a chunker, and the map is the one the
    refresh path uses."""

    def test_every_declared_type_has_a_chunker(self):
        for data_type in vault.DATA_TYPES:
            chunker = vault.chunker_for_type(data_type)
            self.assertTrue(chunker, f"{data_type} has no chunker")

    def test_the_chunkers_are_the_ones_the_ingest_module_implements(self):
        """A type mapped to a rule the chunker does not have would fall
        through to the generic split, silently, and the corpus would be
        chunked by the wrong rule."""
        known = _known_chunkers()
        for data_type in vault.DATA_TYPES:
            chunker = vault.chunker_for_type(data_type)
            self.assertIn(chunker, known,
                          f"{data_type} maps to {chunker}, which the "
                          f"chunker does not implement")

    def test_an_unknown_type_falls_back_to_the_default(self):
        self.assertEqual(vault.chunker_for_type("not-a-type"), "markdown")

    def test_custom_still_maps_to_the_default(self):
        """A custom corpus is chunked as general text.

        Nothing in a declaration says how a custom corpus should be
        shaped, so the default is the honest answer. A second source of
        truth for the chunker - one that only "custom" honoured - would
        be a way for two loads of the same corpus to disagree.
        """
        self.assertEqual(vault.chunker_for_type("custom"), "markdown")


class _StubResponse:
    """A minimal response object mirroring urllib.request.urlopen output."""

    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")
        self.status = 200

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestSourceIdIndex(TestCase):
    """The index of what an appliance already holds.

    It is built from the GENERAL source list, not the file list: a
    source written through /kb/add-batch is a memory, and memories
    never appear in /kb/sources/files.
    """

    def test_the_index_is_keyed_by_source_id(self):
        payload = {"total": 2, "items": [
            {"source_id": "file-aaa", "chunk_count": 3},
            {"source_id": "file-bbb", "chunk_count": 4},
        ]}
        seen = []

        def fake_urlopen(request, timeout=None):
            seen.append(request.full_url)
            return _StubResponse(payload)

        with patch.object(vault_catalog.urllib.request, "urlopen",
                          fake_urlopen):
            index = vault_catalog.source_id_index("http://box", "key")
        self.assertEqual(sorted(index), ["file-aaa", "file-bbb"])
        self.assertEqual(index["file-aaa"]["chunk_count"], 3)
        self.assertTrue(seen)
        self.assertIn("/kb/sources", seen[0])

    def test_a_source_with_no_id_is_left_out(self):
        payload = {"total": 3, "items": [
            {"source_id": "file-aaa", "chunk_count": 3},
            {"source_id": "", "chunk_count": 9},
            {"chunk_count": 9},
        ]}

        def fake_urlopen(request, timeout=None):
            return _StubResponse(payload)

        with patch.object(vault_catalog.urllib.request, "urlopen",
                          fake_urlopen):
            index = vault_catalog.source_id_index("http://box", "key")
        self.assertEqual(list(index), ["file-aaa"])


if __name__ == "__main__":
    main()
