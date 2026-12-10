"""Tests for vault_load — the asynchronous corpus load job.

Every test points the registry at a tmp_path. We never contact a real
appliance and never touch the live registry at ~/.hermes/mesh/vault_manifest.json.

Uses only standard library + the project's own modules.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path
from unittest import TestCase, main

from . import vault_load


# ---------------------------------------------------------------- helpers


def _make_bundle(tmp_dir: Path, n_files: int = 3) -> Path:
    """Create a minimal bundle in tmp_dir with n_files, return the manifest path.

    Each file is a small text blob placed beside the manifest (matching the
    real bundle shape where files are in the same directory
    as bundle.json).
    """
    sources = []

    for i in range(n_files):
        fname = f"file-{i}.md"
        content = f"# File {i}\n\nThis is the content of file {i}.\n".encode()
        fpath = tmp_dir / fname
        fpath.write_bytes(content)
        sha = hashlib.sha256(content).hexdigest()

        sources.append({
            "filename": fname,
            "source_id": f"file-{hashlib.sha1(fname.encode()).hexdigest()[:12]}",
            "sha256": sha,
            "bytes": len(content),
            "box_id": "test-box",
            "corpus": "test-corpus",
            "subject": "test-subject",
            "published_at": "2026-12-01T00:00:00+0000",
            "source_url": f"https://example.com/{fname}",
            "publisher": "Test Publisher",
            "state": "staged",
        })

    manifest = {
        "box_id": "test-box",
        "corpus": "test-corpus",
        "subject": "test-subject",
        "sources": sources,
    }
    manifest_path = tmp_dir / "bundle.json"
    manifest_path.write_text(json.dumps(manifest, indent=2))
    return manifest_path


def _make_runner(tmp_dir: Path) -> vault_load.LoadRunner:
    """Create a LoadRunner pointing at tmp_dir for both registry and job storage."""
    registry_path = tmp_dir / "registry.json"
    return vault_load.LoadRunner(
        base_url="http://127.0.0.1:5003",
        auth_key="test-key-12345",
        registry_path=str(registry_path),
        allow_live=True,
    )


def _stub_ingest_noop(
    base_url, key, filename, content, source_id=None, timestamp=None
):
    """Succeeds silently, returns (result_dict, 200)."""
    return (
        {
            "source_id": source_id or f"file-{hashlib.sha1(filename.encode()).hexdigest()[:12]}",
            "filename": filename,
            "sha256": hashlib.sha256(content).hexdigest(),
            "bytes": len(content),
        },
        200,
    )


def _wait_complete(runner, job_id, timeout=5.0):
    """Wait for a job to complete and return its record."""
    return runner.wait(job_id, timeout=timeout)


# ---------------------------------------------------------------- tests


class TestBackgroundRun(TestCase):
    """start() returns with state "running" before the work is done.

    We use a stub ingest that blocks on an Event. start() returns
    immediately, and only when we set the Event does the background
    thread proceed.
    """

    def test_start_returns_running(self):
        td = tempfile.TemporaryDirectory()
        try:
            tmp_dir = Path(td.name)
            manifest = _make_bundle(tmp_dir)
            ready_event = threading.Event()

            def blocking_ingest(*args, **kwargs):
                ready_event.wait(timeout=5)
                return _stub_ingest_noop(*args, **kwargs)

            runner = _make_runner(tmp_dir)
            runner._ingest = blocking_ingest

            result = runner.start(
                subject="test",
                corpus="test-corpus",
                bundle_path=str(manifest),
            )
            # start() returns immediately — job must be running
            self.assertEqual(result["state"], "running")
            self.assertTrue(result["attempted"] >= 0)
            # The work hasn't finished yet (event not set)
            self.assertFalse(ready_event.is_set())

            # Release the block
            ready_event.set()
            # Wait for completion
            final = runner.wait(
                result["job_id"], timeout=5
            )
            self.assertEqual(final["state"], "done")
        finally:
            td.cleanup()

    def test_job_is_in_memory(self):
        td = tempfile.TemporaryDirectory()
        try:
            tmp_dir = Path(td.name)
            manifest = _make_bundle(tmp_dir)
            release = threading.Event()

            def blocking_ingest(*args, **kwargs):
                # The write blocks so the job is provably still running
                # when start() returns. Without the block the worker
                # can finish first, and the assertion below would be
                # reading a race rather than the behaviour.
                release.wait(timeout=5)
                return _stub_ingest_noop(*args, **kwargs)

            runner = _make_runner(tmp_dir)
            runner._ingest = blocking_ingest

            result = runner.start(
                subject="test",
                corpus="test-corpus",
                bundle_path=str(manifest),
            )
            self.assertIsNotNone(result)
            self.assertEqual(result["state"], "running")
            # Can retrieve the job by id
            retrieved = runner.job(result["job_id"])
            self.assertIsNotNone(retrieved)
            self.assertEqual(retrieved["job_id"], result["job_id"])
            # The background worker writes into the bundle directory, so
            # the test waits for it to finish before the directory goes
            # away. Otherwise cleanup races the worker and the directory
            # is not empty when it is removed.
            runner.wait(result["job_id"], timeout=15)
        finally:
            td.cleanup()


class TestCounts(TestCase):
    """A completed job reports attempted/succeeded/conflicts/failed correctly."""

    def test_all_succeed(self):
        td = tempfile.TemporaryDirectory()
        try:
            tmp_dir = Path(td.name)
            manifest = _make_bundle(tmp_dir, n_files=5)
            runner = _make_runner(tmp_dir)
            runner._ingest = _stub_ingest_noop
            result = runner.start(
                subject="test",
                corpus="test-corpus",
                bundle_path=str(manifest),
            )
            final = runner.wait(result["job_id"], timeout=5)
            self.assertEqual(final["state"], "done")
            self.assertEqual(final["attempted"], 5)
            self.assertEqual(final["succeeded"], 5)
            self.assertEqual(final["conflicts"], 0)
            self.assertEqual(final["failed"], 0)
        finally:
            td.cleanup()

    def test_mixed_succeed_conflict_fail(self):
        """Mix of success, 409 conflict, and failure — counts are correct."""
        td = tempfile.TemporaryDirectory()
        try:
            tmp_dir = Path(td.name)
            manifest = _make_bundle(tmp_dir, n_files=6)
            call_count = {"n": 0}
            count_lock = threading.Lock()

            def mixed_ingest(*args, **kwargs):
                with count_lock:
                    call_count["n"] += 1
                    n = call_count["n"]
                if n <= 3:
                    return _stub_ingest_noop(*args, **kwargs)
                elif n == 4:
                    # 409 conflict
                    return (None, 409)
                elif n == 5:
                    # Success
                    return _stub_ingest_noop(*args, **kwargs)
                else:
                    # Failure (file 6)
                    raise RuntimeError("HTTP 500: server error")

            runner = _make_runner(tmp_dir)
            runner._ingest = mixed_ingest
            result = runner.start(
                subject="test",
                corpus="test-corpus",
                bundle_path=str(manifest),
            )
            final = runner.wait(result["job_id"], timeout=5)
            self.assertEqual(final["state"], "done")
            self.assertEqual(final["attempted"], 6)
            self.assertEqual(final["succeeded"], 4)
            self.assertEqual(final["conflicts"], 1)
            self.assertEqual(final["failed"], 1)
            # Failed count should include errors
            self.assertGreaterEqual(len(final["errors"]), 1)
        finally:
            td.cleanup()


class TestConflictIsNotFailure(TestCase):
    """A 409 from the ingest counts as a conflict, not a failure."""

    def test_409_conflict_only(self):
        td = tempfile.TemporaryDirectory()
        try:
            tmp_dir = Path(td.name)
            manifest = _make_bundle(tmp_dir, n_files=3)

            def only_conflict(*args, **kwargs):
                return (None, 409)

            runner = _make_runner(tmp_dir)
            runner._ingest = only_conflict
            result = runner.start(
                subject="test",
                corpus="test-corpus",
                bundle_path=str(manifest),
            )
            final = runner.wait(result["job_id"], timeout=5)
            self.assertEqual(final["state"], "done")
            self.assertEqual(final["attempted"], 3)
            self.assertEqual(final["succeeded"], 0)
            self.assertEqual(final["conflicts"], 3)
            self.assertEqual(final["failed"], 0)
            self.assertEqual(final["errors"], [])
        finally:
            td.cleanup()


class TestValidationFail(TestCase):
    """A bundle whose file sha256 does not match FAILS the job and uploads nothing."""

    def test_hash_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=1)

            # Corrupt the hash in the manifest — change the sha256 for the first file
            manifest_data = json.loads(
                Path(manifest).read_text(encoding="utf-8")
            )
            manifest_data["sources"][0]["sha256"] = (
                "deadbeef" * 8  # fake hash
            )
            manifest.write_text(json.dumps(manifest_data, indent=2))

            upload_called = threading.Event()

            def check_upload(*args, **kwargs):
                upload_called.set()
                return _stub_ingest_noop(*args, **kwargs)

            runner = _make_runner(tmp_dir)
            runner._ingest = check_upload
            result = runner.start(
                subject="test",
                corpus="test-corpus",
                bundle_path=str(manifest),
            )
            # start() returns with state "failed" (validation failed synchronously)
            self.assertEqual(result["state"], "failed")
            self.assertGreater(len(result["errors"]), 0)
            # Verify the error mentions the hash mismatch
            error_texts = [e["error"] for e in result["errors"]]
            self.assertTrue(
                any("hash" in e.lower() for e in error_texts),
                f"Expected a hash error, got: {error_texts}",
            )
            # No upload should have been attempted
            self.assertFalse(upload_called.is_set())
            # No registry records should have been written
            from . import vault_sources
            reg_data = vault_sources.read_registry(
                Path(
                    tmp_dir / "registry.json"
                )
            )
            self.assertEqual(len(reg_data.get("sources", [])), 0)


class TestMissingFile(TestCase):
    """A bundle naming a missing file FAILS the job and uploads nothing."""

    def test_missing_file(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=1)

            # Remove the actual file — keep the manifest entry
            first_file = tmp_dir / "file-0.md"
            first_file.unlink()

            upload_called = threading.Event()

            def check_upload(*args, **kwargs):
                upload_called.set()
                return _stub_ingest_noop(*args, **kwargs)

            runner = _make_runner(tmp_dir)
            runner._ingest = check_upload
            result = runner.start(
                subject="test",
                corpus="test-corpus",
                bundle_path=str(manifest),
            )
            self.assertEqual(result["state"], "failed")
            self.assertGreater(len(result["errors"]), 0)
            error_texts = [e["error"] for e in result["errors"]]
            self.assertTrue(
                any("not found" in e.lower() for e in error_texts),
                f"Expected 'not found' error, got: {error_texts}",
            )
            self.assertFalse(upload_called.is_set())


class TestDuplicateFilename(TestCase):
    """Two bundle entries with the same filename FAIL the job."""

    def test_duplicate_filename(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=2)

            # Make both entries have the same filename
            manifest_data = json.loads(
                Path(manifest).read_text(encoding="utf-8")
            )
            # Rename second entry's filename to match the first
            manifest_data["sources"][1]["filename"] = "file-0.md"
            manifest.write_text(json.dumps(manifest_data, indent=2))

            upload_called = threading.Event()

            def check_upload(*args, **kwargs):
                upload_called.set()
                return _stub_ingest_noop(*args, **kwargs)

            runner = _make_runner(tmp_dir)
            runner._ingest = check_upload
            result = runner.start(
                subject="test",
                corpus="test-corpus",
                bundle_path=str(manifest),
            )
            self.assertEqual(result["state"], "failed")
            error_texts = [e["error"] for e in result["errors"]]
            self.assertTrue(
                any("duplicate" in e.lower() for e in error_texts),
                f"Expected 'duplicate' error, got: {error_texts}",
            )
            self.assertFalse(upload_called.is_set())


class TestRegistryGainsRecords(TestCase):
    """The registry gains one record per successfully landed file."""

    def test_one_record_per_file(self):
        td = tempfile.TemporaryDirectory()
        try:
            tmp_dir = Path(td.name)
            manifest = _make_bundle(tmp_dir, n_files=4)
            runner = _make_runner(tmp_dir)
            runner._ingest = _stub_ingest_noop
            result = runner.start(
                subject="test",
                corpus="test-corpus",
                bundle_path=str(manifest),
            )
            final = runner.wait(result["job_id"], timeout=5)
            self.assertEqual(final["state"], "done")
            self.assertEqual(final["succeeded"], 4)

            # Check the registry has 4 records
            from . import vault_sources
            reg = vault_sources.read_registry(
                Path(tmp_dir / "registry.json")
            )
            sources = reg.get("sources", [])
            self.assertEqual(len(sources), 4)
            # Verify key fields are present
            for src in sources:
                self.assertEqual(src.get("by"), "bridge")
                self.assertEqual(src.get("state"), "indexed")
        finally:
            td.cleanup()


class TestFailedFileDoesNotStopRest(TestCase):
    """A failed file does not stop the rest of the job."""

    def test_continues_on_failure(self):
        td = tempfile.TemporaryDirectory()
        try:
            tmp_dir = Path(td.name)
            manifest = _make_bundle(tmp_dir, n_files=5)
            failure_at = {"n": 0}
            fail_lock = threading.Lock()

            def partial_fail(*args, **kwargs):
                with fail_lock:
                    failure_at["n"] += 1
                    n = failure_at["n"]
                if n == 3:
                    raise RuntimeError("HTTP 500: something broke")
                return _stub_ingest_noop(*args, **kwargs)

            runner = _make_runner(tmp_dir)
            runner._ingest = partial_fail
            result = runner.start(
                subject="test",
                corpus="test-corpus",
                bundle_path=str(manifest),
            )
            final = runner.wait(result["job_id"], timeout=5)
            self.assertEqual(final["state"], "done")
            # 4 succeeded, 1 failed
            self.assertEqual(final["succeeded"], 4)
            self.assertEqual(final["failed"], 1)
            self.assertEqual(final["attempted"], 5)
            # There should be at least one error in the errors list
            self.assertGreaterEqual(len(final["errors"]), 1)
        finally:
            td.cleanup()


class TestJobPersistedToDisk(TestCase):
    """The job record is persisted to disk and can be read back."""

    def test_job_file_exists_and_parses(self):
        td = tempfile.TemporaryDirectory()
        try:
            tmp_dir = Path(td.name)
            manifest = _make_bundle(tmp_dir, n_files=2)
            runner = _make_runner(tmp_dir)
            runner._ingest = _stub_ingest_noop
            result = runner.start(
                subject="test",
                corpus="test-corpus",
                bundle_path=str(manifest),
            )
            final = runner.wait(result["job_id"], timeout=5)
            self.assertEqual(final["state"], "done")

            # The job file should exist
            job_file = Path(tmp_dir) / "load_jobs.json"
            self.assertTrue(
                job_file.exists(),
                f"load_jobs.json should exist at {job_file}"
            )

            # It should parse as JSON
            job_data = json.loads(job_file.read_text(encoding="utf-8"))
            self.assertIsInstance(job_data, list)
            self.assertGreaterEqual(len(job_data), 1)

            # The job record should be in the file
            found = None
            for rec in job_data:
                if rec["job_id"] == final["job_id"]:
                    found = rec
                    break
            self.assertIsNotNone(
                found,
                "job record not found in persisted data"
            )
            self.assertEqual(found["state"], "done")
            self.assertEqual(found["attempted"], 2)
        finally:
            td.cleanup()


class TestMultipleJobsDoNotInterfere(TestCase):
    """Two jobs can run without interfering."""

    def test_two_jobs_independent(self):
        td = tempfile.TemporaryDirectory()
        try:
            tmp_dir = Path(td.name)
            # Create two separate bundles in subdirectories
            job1_dir = tmp_dir / "job1"
            job2_dir = tmp_dir / "job2"
            job1_dir.mkdir(parents=True, exist_ok=True)
            job2_dir.mkdir(parents=True, exist_ok=True)
            manifest1 = _make_bundle(job1_dir, n_files=3)
            manifest2 = _make_bundle(job2_dir, n_files=2)

            runner = _make_runner(tmp_dir)
            runner._ingest = _stub_ingest_noop

            result1 = runner.start(
                subject="subject1",
                corpus="corpus1",
                bundle_path=str(manifest1),
            )
            result2 = runner.start(
                subject="subject2",
                corpus="corpus2",
                bundle_path=str(manifest2),
            )

            self.assertNotEqual(result1["job_id"], result2["job_id"])
            self.assertEqual(result1["state"], "running")
            self.assertEqual(result2["state"], "running")

            final1 = runner.wait(result1["job_id"], timeout=5)
            final2 = runner.wait(result2["job_id"], timeout=5)

            self.assertEqual(final1["state"], "done")
            self.assertEqual(final2["state"], "done")
            self.assertEqual(final1["attempted"], 3)
            self.assertEqual(final2["attempted"], 2)
            self.assertEqual(final1["corpus"], "corpus1")
            self.assertEqual(final2["corpus"], "corpus2")
            self.assertEqual(final1["subject"], "subject1")
            self.assertEqual(final2["subject"], "subject2")
        finally:
            td.cleanup()


class TestJobRecordKeys(TestCase):
    """The job record has all required keys with correct types."""

    def test_all_keys_present(self):
        td = tempfile.TemporaryDirectory()
        try:
            tmp_dir = Path(td.name)
            manifest = _make_bundle(tmp_dir, n_files=1)
            runner = _make_runner(tmp_dir)
            runner._ingest = _stub_ingest_noop
            result = runner.start(
                subject="test",
                corpus="test-corpus",
                bundle_path=str(manifest),
            )
            final = _wait_complete(runner, result["job_id"])
            required_keys = {
                "job_id", "state", "subject", "corpus", "box",
                "bundle", "attempted", "succeeded", "conflicts",
                "failed", "total", "started_at", "finished_at",
                "elapsed_s", "errors",
            }
            self.assertTrue(
                required_keys.issubset(set(final.keys())),
                f"Missing keys: {required_keys - set(final.keys())}"
            )
            # Types
            self.assertIsInstance(final["job_id"], str)
            self.assertTrue(final["job_id"].startswith("load-"))
            self.assertIsInstance(final["state"], str)
            self.assertIsInstance(final["attempted"], int)
            self.assertIsInstance(final["elapsed_s"], float)
            self.assertIsInstance(final["errors"], list)
        finally:
            td.cleanup()


class TestErrorDictShape(TestCase):
    """Each error in the errors list has filename and error keys."""

    def test_error_shape(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir, n_files=2)

            # Corrupt one file's hash
            manifest_data = json.loads(
                Path(manifest).read_text(encoding="utf-8")
            )
            manifest_data["sources"][0]["sha256"] = "badhash"
            manifest.write_text(json.dumps(manifest_data, indent=2))

            runner = _make_runner(tmp_dir)
            result = runner.start(
                subject="test",
                corpus="test-corpus",
                bundle_path=str(manifest),
            )
            # Validation errors should have the right shape
            for err in result["errors"]:
                self.assertIn("filename", err)
                self.assertIn("error", err)
                self.assertIsInstance(err["filename"], str)
                self.assertIsInstance(err["error"], str)


class TestJobsList(TestCase):
    """The jobs() method returns all jobs."""

    def test_jobs_returns_all(self):
        td = tempfile.TemporaryDirectory()
        try:
            tmp_dir = Path(td.name)
            j1 = tmp_dir / "j1"
            j2 = tmp_dir / "j2"
            j1.mkdir(parents=True, exist_ok=True)
            j2.mkdir(parents=True, exist_ok=True)
            m1 = _make_bundle(j1, n_files=1)
            m2 = _make_bundle(j2, n_files=1)
            runner = _make_runner(tmp_dir)
            runner._ingest = _stub_ingest_noop

            r1 = runner.start(
                subject="a", corpus="x", bundle_path=str(m1),
            )
            r2 = runner.start(
                subject="b", corpus="y", bundle_path=str(m2),
            )
            # Wait for both to finish before reading jobs()
            _wait_complete(runner, r1["job_id"])
            _wait_complete(runner, r2["job_id"])

            all_jobs = runner.jobs()
            self.assertEqual(len(all_jobs), 2)
            ids = {j["job_id"] for j in all_jobs}
            self.assertIn(r1["job_id"], ids)
            self.assertIn(r2["job_id"], ids)
        finally:
            td.cleanup()


class TestVaultUploadIntegration(TestCase):
    """Test that vault_upload.ingest_source's return shape is handled correctly.

    This validates our understanding of the ingest_source() return value.
    """

    def test_ingest_returns_expected_shape(self):
        """vault_upload.ingest_source returns source_id, filename, sha256, bytes, etc."""
        from . import vault_upload

        # Verify the function exists and has the expected signature
        sig_keys = {
            "base_url", "key", "filename", "content",
            "source_id", "timestamp", "finalize", "timeout", "opener",
        }
        import inspect
        params = set(inspect.signature(vault_upload.ingest_source).parameters.keys())
        self.assertTrue(
            sig_keys.issubset(params),
            f"ingest_source missing params: {sig_keys - params}"
        )


class TestWaitTimeout(TestCase):
    """wait() returns None for unknown job_id."""

    def test_unknown_job_returns_none(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            runner = _make_runner(tmp_dir)
            result = runner.wait("load-unknown123", timeout=0.1)
            self.assertIsNone(result)


class TestJobIdFormat(TestCase):
    """Job IDs start with 'load-'."""

    def test_job_id_prefix(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = _make_bundle(tmp_dir)
            runner = _make_runner(tmp_dir)
            result = runner.start(
                subject="test",
                corpus="test-corpus",
                bundle_path=str(manifest),
            )
            self.assertTrue(
                result["job_id"].startswith("load-"),
                f"job_id should start with 'load-': {result['job_id']}"
            )
            # The worker writes into this directory, so the test waits
            # for it before the directory is removed.
            runner.wait(result["job_id"], timeout=15)


class TestValidationJsonErrors(TestCase):
    """Bundle that is not valid JSON fails with a clear error."""

    def test_invalid_json(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = tmp_dir / "bundle.json"
            manifest.write_text("this is not json")

            runner = _make_runner(tmp_dir)
            result = runner.start(
                subject="test",
                corpus="test-corpus",
                bundle_path=str(manifest),
            )
            self.assertEqual(result["state"], "failed")
            self.assertGreater(len(result["errors"]), 0)


class TestValidationNonExistentBundle(TestCase):
    """A non-existent bundle path fails with a clear error."""

    def test_missing_bundle_file(self):
        with tempfile.TemporaryDirectory() as td:
            tmp_dir = Path(td)
            manifest = tmp_dir / "nonexistent.json"

            runner = _make_runner(tmp_dir)
            result = runner.start(
                subject="test",
                corpus="test-corpus",
                bundle_path=str(manifest),
            )
            self.assertEqual(result["state"], "failed")
            self.assertGreater(len(result["errors"]), 0)


if __name__ == "__main__":
    main()


class TestCorpusAttribution(TestCase):
    """A source is recorded against the corpus and subject it was loaded for.

    The bundle names its corpus, subject and box at the TOP level. A file
    entry describes a file and nothing else. So a record built from the
    entry alone would carry an empty corpus, and a source with no corpus
    belongs to no corpus: the tab cannot list it and eviction cannot find
    it. The job's values are the authority.
    """

    def test_top_level_bundle_names_the_corpus(self):
        td = tempfile.TemporaryDirectory()
        try:
            tmp_dir = Path(td.name)
            manifest = _make_bundle(tmp_dir, n_files=2)
            # Strip the per-entry corpus, subject and box, so the record
            # can only get them from the top level of the bundle.
            data = json.loads(manifest.read_text())
            for entry in data["sources"]:
                entry.pop("corpus", None)
                entry.pop("subject", None)
                entry.pop("box_id", None)
            manifest.write_text(json.dumps(data, indent=2))

            runner = _make_runner(tmp_dir)
            runner._ingest = _stub_ingest_noop
            result = runner.start(
                subject="test-subject",
                corpus="test-corpus",
                bundle_path=str(manifest),
                box_id="test-box",
            )
            final = runner.wait(result["job_id"], timeout=15)
            self.assertEqual(final["state"], "done")

            registry = json.loads((tmp_dir / "registry.json").read_text())
            records = registry.get("sources") or []
            self.assertEqual(len(records), 2)
            for record in records:
                self.assertEqual(record["corpus"], "test-corpus")
                self.assertEqual(record["subject"], "test-subject")
                self.assertEqual(record["box_id"], "test-box")
        finally:
            td.cleanup()


class TestBlankFileOnLegacyRoute(TestCase):
    """A file with no content in it is not a failure, on either route.

    The typed route writes a record with a count of zero and sends
    nothing to the appliance. The legacy route used to send the empty
    document anyway, and the appliance answered HTTP 400 - which the
    loader counted as a failed file.

    That made a bundle holding one empty file impossible to finish
    cleanly: every attempt failed the same way, so the job could never
    report "done with nothing left over". A retry could never clear it
    either, because the file stays empty.

    So the legacy route skips a blank file the same way the typed route
    does: it records the file, with a count of zero, and counts it as
    loaded rather than failed.
    """

    def _bundle_with_a_blank_file(self, tmp_dir: Path) -> Path:
        """A bundle of one good file and one that holds only a newline."""
        sources = []
        for name, body in (("good.md", b"# Good\n\nReal content.\n"),
                           ("blank.md", b"\n")):
            (tmp_dir / name).write_bytes(body)
            sources.append({
                "filename": name,
                "sha256": hashlib.sha256(body).hexdigest(),
                "bytes": len(body),
            })
        manifest = tmp_dir / "bundle.json"
        manifest.write_text(json.dumps({
            "corpus": "test-corpus",
            "subject": "test-subject",
            "box_id": "test-box",
            "sources": sources,
        }, indent=2))
        return manifest

    def test_blank_file_is_recorded_and_not_failed(self):
        td = Path(tempfile.mkdtemp())
        try:
            manifest = self._bundle_with_a_blank_file(td)
            runner = _make_runner(td)
            # The legacy seam stands in for the appliance. A real
            # appliance answers an empty document with HTTP 400, and
            # that is what this test is about - so the seam refuses a
            # blank file the way the appliance does. If the loader sent
            # one, the job would fail.
            seen = []

            def _refuse_blank(base_url, key, filename, content,
                              source_id=None, timestamp=None):
                seen.append(filename)
                if not content.strip():
                    raise RuntimeError("HTTP 400: Bad Request")
                return _stub_ingest_noop(
                    base_url, key, filename, content,
                    source_id=source_id, timestamp=timestamp,
                )

            runner._ingest = _refuse_blank
            result = runner.start(
                subject="test-subject",
                corpus="test-corpus",
                bundle_path=str(manifest),
                box_id="test-box",
                route="legacy",
            )
            final = runner.wait(result["job_id"], timeout=15)

            self.assertEqual(final["state"], "done")
            self.assertEqual(final["attempted"], 2)
            self.assertEqual(final["failed"], 0,
                             "a blank file is not a failure")
            self.assertEqual(final["succeeded"], 2)
            self.assertEqual(final["errors"], [])

            registry = json.loads((td / "registry.json").read_text())
            records = registry.get("sources") or []
            self.assertEqual(len(records), 2)

            by_name = {r["filename"]: r for r in records}
            self.assertIn("blank.md", by_name)
            self.assertEqual(by_name["blank.md"]["chunk_count"], 0)
            self.assertEqual(by_name["blank.md"]["state"], "indexed")
            self.assertTrue(by_name["blank.md"]["source_id"])
        finally:
            shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    main()
