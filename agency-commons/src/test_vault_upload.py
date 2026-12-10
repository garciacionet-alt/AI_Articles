#!/usr/bin/env python3
"""Tests for the Tiiny Vault upload module.

These run without a Tiiny box: a fake opener records the requests and
returns canned responses, so the multipart body, error handling, and
full ingest flow are exercised against known answers.

A rule that cannot be shown to fail against a wrong answer is not a
rule — every test checks something concrete.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import vault_upload  # noqa: E402


# ----------------------------------------------------------------- fake


class _FakeResponse:
    """A minimal response object mirroring urllib.request.urlopen output."""

    def __init__(self, status: int, body: dict):
        self.status = status
        self._body = body

    def read(self) -> bytes:
        return json.dumps(self._body).encode("utf-8")


class _FakeOpener:
    """Record requests and return canned responses.

    Callers set .responses as a dict mapping path fragments to
    (status, body_dict) tuples. On each call we scan for the first
    matching path fragment and return the associated response.
    """

    def __init__(self):
        self.calls = []
        self.responses: dict = {}

    def __call__(self, request, timeout=None):
        self.calls.append({
            "url": request.full_url,
            "method": request.method,
            "headers": dict(request.headers),
            "data": request.data,
        })
        url = request.full_url
        for path_fragment, (status, body) in self.responses.items():
            if path_fragment in url:
                return _FakeResponse(status, body)
        return _FakeResponse(404, {"error": "no fake for " + url})


# ---------------------------------------------------------------- tests

KEY = "test-device-key-abc"
BASE_URL = "http://192.0.2.10"


def test_the_multipart_body_carries_the_file_and_the_fields():
    body, ct = vault_upload.build_multipart(
        {"source_id": "file-abc", "finalize_now": "false"},
        "test.md",
        b"hello world",
    )
    body_str = body.decode("utf-8")
    assert "Content-Disposition: form-data; name=\"file\"; filename=\"test.md\"" in body_str
    assert "hello world" in body_str
    assert 'name="source_id"' in body_str
    assert "file-abc" in body_str
    assert 'name="finalize_now"' in body_str
    assert "false" in body_str


def test_the_multipart_body_ends_with_the_closing_boundary():
    body, _ = vault_upload.build_multipart(
        {"source_id": "x"}, "f.md", b"data",
    )
    text = body.decode("utf-8")
    assert text.endswith("--" + text.split("----")[1].split("\r\n")[0] + "--\r\n")


def test_a_supplied_boundary_is_used_verbatim():
    boundary = "----MyPinnedBoundary123"
    body, ct = vault_upload.build_multipart(
        {}, "f.md", b"x", boundary=boundary,
    )
    assert f'boundary={boundary}' in ct
    text = body.decode("utf-8")
    assert f"--{boundary}\r\n" in text
    assert f"--{boundary}--\r\n" in text


def test_a_none_timestamp_omits_the_field_entirely():
    body, _ = vault_upload.build_multipart(
        {"source_id": "file-abc"}, "f.md", b"data",
    )
    text = body.decode("utf-8")
    assert "name=\"timestamp\"" not in text


def test_the_source_id_is_derived_from_the_filename():
    sid = vault_upload.source_id_for("my-report.md")
    assert sid.startswith("file-")
    assert len(sid) == 17  # file- + 12 hex chars


def test_the_source_id_is_the_same_for_the_same_filename():
    assert vault_upload.source_id_for("report.md") == vault_upload.source_id_for("report.md")


def test_an_explicit_source_id_is_used_verbatim():
    fake = _FakeOpener()
    fake.responses = {"/kb/upload": (200, {"ok": True})}
    result = vault_upload.upload_source(
        BASE_URL, KEY, "f.md", b"x",
        source_id="file-mycustom", opener=fake,
    )
    body_str = fake.calls[0]["data"].decode("utf-8")
    assert "file-mycustom" in body_str


def test_a_refused_key_raises_permission_error():
    fake = _FakeOpener()
    fake.responses = {"/kb/upload": (401, {"error": "unauthorized"})}
    try:
        vault_upload.upload_source(
            BASE_URL, KEY, "f.md", b"x", opener=fake,
        )
    except PermissionError as exc:
        assert KEY not in str(exc)
    else:
        raise AssertionError("401 should raise PermissionError")


def test_a_server_error_names_the_status():
    fake = _FakeOpener()
    fake.responses = {"/kb/upload": (500, {"error": "boom"})}
    try:
        vault_upload.upload_source(
            BASE_URL, KEY, "f.md", b"x", opener=fake,
        )
    except RuntimeError as exc:
        assert "500" in str(exc)
    else:
        raise AssertionError("500 should raise RuntimeError")


def test_the_key_never_appears_in_an_error_message():
    fake = _FakeOpener()
    fake.responses = {"/kb/upload": (401, {"error": f"key {KEY} is bad"})}
    try:
        vault_upload.upload_source(
            BASE_URL, KEY, "f.md", b"x", opener=fake,
        )
    except PermissionError as exc:
        assert KEY not in str(exc)
    else:
        raise AssertionError("should have raised")


def test_the_upload_posts_to_the_kb_upload_path():
    fake = _FakeOpener()
    fake.responses = {"/kb/upload": (200, {"ok": True})}
    vault_upload.upload_source(
        BASE_URL, KEY, "f.md", b"x", opener=fake,
    )
    assert fake.calls[0]["url"].endswith("/kb/upload")


def test_the_upload_sends_a_bearer_authorization_header():
    fake = _FakeOpener()
    fake.responses = {"/kb/upload": (200, {"ok": True})}
    vault_upload.upload_source(
        BASE_URL, KEY, "f.md", b"x", opener=fake,
    )
    auth = fake.calls[0]["headers"].get("Authorization", "")
    assert auth.startswith("Bearer ")


def test_finalize_posts_the_source_id_and_the_model_flag():
    fake = _FakeOpener()
    fake.responses = {"/kb/finalize": (200, {"ok": True})}
    vault_upload.finalize_source(
        BASE_URL, KEY, "file-abc",
        auto_load_embedding_model=True, opener=fake,
    )
    data = json.loads(fake.calls[0]["data"])
    assert data["source_id"] == "file-abc"
    assert data["auto_load_embedding_model"] is True


def test_verify_reads_the_source_record():
    # There is no GET /kb/sources/{id} on the service - it answers 405.
    # The record is read from the file-source list instead.
    fake = _FakeOpener()
    fake.responses = {"/kb/sources/files": (200, {"items": [
        {"source_id": "file-zzz", "filename": "other.md"},
        {"source_id": "file-abc", "filename": "f.md",
         "vectorize_status": "done", "source_timestamp": "2026-12-01"},
    ]})}
    result = vault_upload.verify_source(
        BASE_URL, KEY, "file-abc", opener=fake,
    )
    assert result["source_id"] == "file-abc"
    assert result["vectorize_status"] == "done"
    assert fake.calls[0]["url"].startswith(BASE_URL + "/kb/sources/files")


def test_verify_refuses_a_source_that_is_not_in_the_list():
    fake = _FakeOpener()
    fake.responses = {"/kb/sources/files": (200, {"items": [
        {"source_id": "file-zzz"},
    ]})}
    try:
        vault_upload.verify_source(BASE_URL, KEY, "file-abc", opener=fake)
    except RuntimeError as exc:
        assert "file-abc" in str(exc)
    else:
        raise AssertionError("a source absent from the list must not verify")


def test_ingest_uploads_then_finalizes_then_verifies():
    fake = _FakeOpener()
    fake.responses = {
        "/kb/upload": (200, {"source_id": "file-x"}),
        "/kb/finalize": (200, {"ok": True}),
        "/kb/sources/files": (200, {"items": [
            {"source_id": "file-x", "filename": "f.md"},
        ]}),
    }
    vault_upload.ingest_source(
        BASE_URL, KEY, "f.md", b"content",
        source_id="file-x", opener=fake,
    )
    urls = [c["url"] for c in fake.calls]
    assert urls[0].endswith("/kb/upload")
    assert urls[1].endswith("/kb/finalize")
    assert "/kb/sources/files" in urls[2]


def test_ingest_returns_the_hash_the_size_and_the_vectorize_status():
    fake = _fake_opener_for_ingest()
    result = vault_upload.ingest_source(
        BASE_URL, KEY, "report.md", b"abc",
        source_id="file-xyz", opener=fake,
    )
    assert result["source_id"] == "file-xyz"
    assert result["filename"] == "report.md"
    assert result["sha256"] == __import__("hashlib").sha256(b"abc").hexdigest()
    assert result["bytes"] == 3
    assert result["vectorize_status"] == "done"
    assert result["source_timestamp"] == "2026-12-01"
    assert result["uploaded"] is True
    assert result["finalized"] is True
    assert result["verified"] is True


# ------------------------------------------------------------------ helper


def _fake_opener_for_ingest():
    fake = _FakeOpener()
    fake.responses = {
        "/kb/upload": (200, {"source_id": "file-xyz"}),
        "/kb/finalize": (200, {"ok": True}),
        "/kb/sources/files": (200, {"items": [{
            "source_id": "file-xyz",
            "filename": "report.md",
            "vectorize_status": "done",
            "source_timestamp": "2026-12-01",
        }]}),
    }
    return fake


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
