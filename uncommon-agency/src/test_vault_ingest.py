#!/usr/bin/env python3
"""Tests for the on-box Vault ingest worker.

The worker runs on the appliance, so its HTTP calls are faked here. The
rule worth testing is the finalize flag: without it the box refuses the
finalize and the source waits in the queue for an embedding model that
somebody has to start by hand.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import vault_ingest  # noqa: E402


class _FakeResponse:
    def __init__(self, payload):
        self._payload = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _capture(monkey_payloads):
    """A ``post`` that records what it was asked to send and answers 200."""
    def post(base, path, payload, token, timeout=600):
        monkey_payloads.append({"base": base, "path": path,
                                "payload": payload, "token": token})
        return {"generated_entries": 1, "vectorize_status": "success"}
    return post


def _job(directory, name="doc.md"):
    return {
        "corpus_dir": directory,
        "chunker": "markdown",
        "kb_port": 5003,
        "token": "kb-token",
        "batch_size": 100,
        "targets": [{"filename": name, "source_id": "file-abc123"}],
    }


def test_the_ingest_asks_the_box_to_load_the_embedding_model():
    # The box loads the embedding model on request. Without this flag
    # the finalize is refused with 503 and the source sits in the queue
    # until a model is started by hand - on an appliance nobody is
    # sitting in front of, that means the corpus is indexed long after
    # it was uploaded.
    payloads = []
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "doc.md")
        path.write_text("# Title\n\nA line of prose.\n", encoding="utf-8")
        original = vault_ingest.post
        vault_ingest.post = _capture(payloads)
        try:
            out = vault_ingest.do_ingest(_job(tmp))
        finally:
            vault_ingest.post = original
    assert out["results"][0]["error"] is None
    finalizes = [p for p in payloads if p["path"].endswith("/kb/finalize")]
    assert len(finalizes) == 1
    body = finalizes[0]["payload"]
    assert body["source_id"] == "file-abc123"
    assert body["auto_load_embedding_model"] is True


def test_the_ingest_never_puts_the_token_in_a_url():
    # The bearer travels in the header, not in the address, and never
    # in anything the job file or the log can see.
    payloads = []
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "doc.md")
        path.write_text("# Title\n\nA line of prose.\n", encoding="utf-8")
        original = vault_ingest.post
        vault_ingest.post = _capture(payloads)
        try:
            vault_ingest.do_ingest(_job(tmp))
        finally:
            vault_ingest.post = original
    for call in payloads:
        assert "kb-token" not in call["base"]
        assert "kb-token" not in json.dumps(call["payload"])
        assert call["token"] == "kb-token"


def test_a_finalize_that_is_refused_is_reported_as_an_error():
    # A refusal has to surface as an error on that file, not as a
    # silent success with no entries.
    def refuse(base, path, payload, token, timeout=600):
        if path.endswith("/kb/finalize"):
            raise RuntimeError("/kb/finalize failed: HTTP 503")
        return {"ok": True}
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "doc.md")
        path.write_text("# Title\n\nA line of prose.\n", encoding="utf-8")
        original = vault_ingest.post
        vault_ingest.post = refuse
        try:
            out = vault_ingest.do_ingest(_job(tmp))
        finally:
            vault_ingest.post = original
    assert out["results"][0]["error"] is not None
    assert "503" in out["results"][0]["error"]


if __name__ == "__main__":
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                print(f"FAIL {name}: {exc}")
    print(f"\n{failures} failure(s)")
    raise SystemExit(1 if failures else 0)


# ====================================================================== code-symbols chunker


def test_code_symbols_preamble_and_two_symbols():
    # A python source with a module preamble, two top-level functions
    # and one top-level class produces: one preamble chunk whose text
    # starts with the file path and "imports / preamble", one chunk
    # per top-level symbol, and each symbol chunk's text contains the
    # path and the signature line.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "app.py")
        path.write_text(
            '"""Module docstring."""\n\nimport os\nimport sys\n\n\ndef main():\n    pass\n\n\nclass App:\n    pass\n\n\ndef helper():\n    pass\n',
            encoding="utf-8",
        )
        chunks = vault_ingest.chunk_code_symbols(path.read_text(encoding="utf-8"), "app.py")
        # preamble + def main + class App + def helper
        assert len(chunks) == 4, f"expected 4 chunks, got {len(chunks)}"
        # Preamble
        assert "imports / preamble" in chunks[0]
        assert "app.py" in chunks[0]
        # First function
        assert "app.py" in chunks[1]
        assert "def main():" in chunks[1]
        # Class
        assert "class App:" in chunks[2]
        # Second function
        assert "def helper():" in chunks[3]


def test_indented_def_inside_class_does_not_become_own_chunk():
    # An indented `def` inside a class does NOT create its own chunk
    # (no chunk starts with the indented signature).
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "service.py")
        path.write_text(
            "class Service:\n\n    def __init__(self):\n        pass\n\n    def run(self):\n        pass\n",
            encoding="utf-8",
        )
        chunks = vault_ingest.chunk_code_symbols(
            path.read_text(encoding="utf-8"), "service.py"
        )
        # Only the preamble (empty, so none) and one class chunk.
        # No separate chunk for __init__ or run.
        for chunk in chunks:
            assert "    def __init__" not in chunk.split("\n")[0].strip() or "class" in chunks[0]
        # The only chunk should be the class chunk.
        assert len(chunks) == 1
        assert "class Service:" in chunks[0]


def test_file_no_top_level_symbol_falls_back_with_path_prefix():
    # A text file with no top-level symbol yields chunks that all
    # contain the path prefix.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "notes.txt")
        path.write_text("Just plain prose.\n\nNo symbols here.\n", encoding="utf-8")
        chunks = vault_ingest.chunk_code_symbols(
            path.read_text(encoding="utf-8"), "notes.txt"
        )
        for chunk in chunks:
            assert chunk.startswith("# notes.txt")


# ====================================================================== transcript chunker


def test_transcript_three_turns():
    # A transcript with three "Speaker: text" turns yields three
    # chunks, each prefixed with "[Speaker]".
    text = "Alice: Hello\nBob: Hi Alice\nAlice: How are you?\n"
    chunks = vault_ingest.chunk_transcript(text)
    assert len(chunks) == 3
    assert chunks[0].startswith("[Alice]")
    assert "Hello" in chunks[0]
    assert chunks[1].startswith("[Bob]")
    assert "Hi Alice" in chunks[1]
    assert chunks[2].startswith("[Alice]")


def test_transcript_no_turn_markers_falls_back():
    # A transcript with no turn markers falls back to split_long.
    text = "Just a paragraph of prose.\n\nAnother paragraph.\n"
    chunks = vault_ingest.chunk_transcript(text)
    # Must be the plain split_long result (no "[preamble]" prefix,
    # no bracket-prefixed chunks).
    assert all(not c.startswith("[") for c in chunks)


def test_transcript_with_timestamp():
    # A turn with a timestamp in brackets includes it in the label.
    text = "[2026-05-01 10:22] Alice: Meeting start\n"
    chunks = vault_ingest.chunk_transcript(text)
    assert len(chunks) == 1
    assert "[Alice]" in chunks[0]
    assert "2026-05-01 10:22" in chunks[0]


def test_transcript_preamble():
    # Text before the first turn marker becomes its own chunk prefixed with "[preamble]".
    text = "Welcome to the session.\n\nAlice: Let's begin.\nBob: OK\n"
    chunks = vault_ingest.chunk_transcript(text)
    assert len(chunks) == 3
    assert chunks[0].startswith("[preamble]")
    assert "Welcome to the session" in chunks[0]


# ====================================================================== chunk_file dispatch


def test_chunk_file_dispatches_code_symbols():
    # chunk_file with kind "code-symbols" dispatches to chunk_code_symbols.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "mod.py")
        path.write_text(
            '"""Doc."""\n\nimport os\n\ndef hello():\n    print("hi")\n',
            encoding="utf-8",
        )
        chunks = vault_ingest.chunk_file(str(path), "code-symbols")
        assert len(chunks) == 2  # preamble + def hello
        assert "imports / preamble" in chunks[0]
        assert "def hello():" in chunks[1]


def test_chunk_file_dispatches_transcript():
    # chunk_file with kind "transcript" dispatches to chunk_transcript.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "log.txt")
        path.write_text("Alice: hello\n", encoding="utf-8")
        chunks = vault_ingest.chunk_file(str(path), "transcript")
        assert len(chunks) == 1
        assert chunks[0].startswith("[Alice]")


def test_chunk_file_unchanged_markdown():
    # kind "markdown" behaves exactly as before: ## headers produce chunks.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "doc.md")
        path.write_text("# Title\n\nA line.\n\n## Section\n\nBody.\n", encoding="utf-8")
        chunks = vault_ingest.chunk_file(str(path), "markdown")
        # Should produce at least two chunks (title and section).
        assert len(chunks) >= 2
        assert "# Title" in chunks[0]
        assert "## Section" in chunks[1] or "# Title" in chunks[1]


def test_chunk_file_unchanged_devdocs():
    # kind "devdocs" splits on "# path" entries.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "devdocs.txt")
        path.write_text("# python.org/os\n\nos docs\n\n# python.org/sys\n\nsys docs\n", encoding="utf-8")
        chunks = vault_ingest.chunk_file(str(path), "devdocs")
        assert len(chunks) == 2
        assert "os docs" in chunks[0]
        assert "sys docs" in chunks[1]


def test_chunk_file_unchanged_osv():
    # kind "osv" splits on the record separator.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp, "osv-1.json")
        path.write_text('{"id": "1"}\n\n---\n\n{"id": "2"}\n', encoding="utf-8")
        chunks = vault_ingest.chunk_file(str(path), "osv")
        assert len(chunks) == 2
        assert '"id": "1"' in chunks[0]
        assert '"id": "2"' in chunks[1]


# ====================================================================== type-driven chunkers
#
# The chunker follows the content TYPE the operator declared, not the
# name of the corpus. These three are the rules the taxonomy names
# directly: reference documentation, structured records, and documents
# that get cited by section.


def test_reference_chunk_carries_the_path():
    # A reference doc splits on its headings, and every chunk says
    # which page it came from.
    text = "# os.path.join\n\nJoin two path parts.\n\n# os.path.split\n\nSplit a path.\n"
    chunks = vault_ingest.chunk_reference(text, "python/os.path")
    assert len(chunks) == 2
    for chunk in chunks:
        assert chunk.startswith("# python/os.path")
    assert "os.path.join" in chunks[0]
    assert "Join two path parts." in chunks[0]
    assert "os.path.split" in chunks[1]
    assert "Split a path." in chunks[1]


def test_reference_chunk_nests_on_any_heading_level():
    # Reference material nests, so a deeper heading is its own entry.
    text = "# Top\n\nIntro.\n\n## Nested\n\nDetail.\n\n### Deeper\n\nMore.\n"
    chunks = vault_ingest.chunk_reference(text, "doc.md")
    assert len(chunks) == 3
    assert "Nested" in chunks[1]
    assert "Deeper" in chunks[2]


def test_reference_chunk_without_headings_falls_back():
    # No headings: the general paragraph split, still with the path.
    text = "First paragraph.\n\nSecond paragraph.\n"
    chunks = vault_ingest.chunk_reference(text, "doc.md")
    assert chunks
    assert all(c.startswith("# doc.md") for c in chunks)


def test_records_chunk_uses_the_record_identifier():
    # Each record is its own chunk, prefixed with its own id.
    text = '{"id": "CVE-2026-1", "summary": "first"}\n\n---\n\n{"id": "CVE-2026-2", "summary": "second"}\n'
    chunks = vault_ingest.chunk_records(text)
    assert len(chunks) == 2
    assert chunks[0].startswith("# CVE-2026-1")
    assert chunks[1].startswith("# CVE-2026-2")
    assert "first" in chunks[0]
    assert "second" in chunks[1]


def test_records_chunk_without_an_id_gets_a_stable_one():
    # A record with no id field still gets an identifier, and the same
    # record gets the same identifier every time.
    text = '{"summary": "no id here"}'
    first = vault_ingest.chunk_records(text)
    second = vault_ingest.chunk_records(text)
    assert len(first) == 1
    assert first[0].startswith("# ")
    assert first[0] == second[0]
    assert "no id here" in first[0]


def test_clause_chunk_keeps_the_section_number():
    # A cited document splits on its numbered clauses, and each chunk
    # carries the number so it can be cited back.
    text = "1. Purpose\n\nThis document exists.\n\n2. Scope\n\nIt covers this.\n"
    chunks = vault_ingest.chunk_clause(text)
    assert len(chunks) == 2
    assert chunks[0].startswith("# 1")
    assert "Purpose" in chunks[0]
    assert chunks[1].startswith("# 2")
    assert "Scope" in chunks[1]


def test_clause_chunk_without_numbers_falls_back():
    # A document with no numbered clauses is prose.
    text = "Just a paragraph.\n\nAnother one.\n"
    chunks = vault_ingest.chunk_clause(text)
    assert chunks
    assert all(not c.startswith("# ") for c in chunks)


def test_chunk_file_dispatches_the_type_rules():
    # chunk_file dispatches the three type-named rules.
    with tempfile.TemporaryDirectory() as tmp:
        ref = Path(tmp, "api.md")
        ref.write_text("# Entry\n\nBody.\n", encoding="utf-8")
        chunks = vault_ingest.chunk_file(str(ref), "reference")
        assert chunks[0].startswith("# api.md")

        rec = Path(tmp, "adv.json")
        rec.write_text('{"id": "ADV-1"}\n\n---\n\n{"id": "ADV-2"}\n', encoding="utf-8")
        chunks = vault_ingest.chunk_file(str(rec), "records")
        assert chunks[0].startswith("# ADV-1")

        cl = Path(tmp, "contract.md")
        cl.write_text("1. One\n\nA.\n\n2. Two\n\nB.\n", encoding="utf-8")
        chunks = vault_ingest.chunk_file(str(cl), "clause")
        assert chunks[0].startswith("# 1")
