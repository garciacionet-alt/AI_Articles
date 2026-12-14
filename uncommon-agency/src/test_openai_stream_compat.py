#!/usr/bin/env python3
"""OpenAI streaming compatibility for the mesh gateway.

**The gap this file closes.** A streaming client - OpenCode, the
OpenAI SDK, anything that sends `stream: true` - expects SSE:
`data: {json}` frames, a `text/event-stream` content type, and a last
frame of `data: [DONE]`.

The gateway answered that request with the whole upstream body read in
one go and re-emitted as JSON. An event stream therefore came back as
a JSON STRING - which no client can read - under a content type that
said `application/json`, with the upstream's own headers thrown away
and the token counts in the final chunk never reaching the ledger.

**These tests drive the real Handler over a real socket**, against a
real (tiny) upstream server, so what is proved is the wire behaviour
and not a mock's idea of it. The mesh is the mesh's own class, with
one box pointed at that upstream: the routing, the admission claim
and the borrow are the production ones.

What is proved here:

1. a streaming request is answered with SSE, and the frames are the
   upstream's own chunks - `choices[0].delta`, never
   `choices[0].message`;
2. a non-streaming request still gets the whole JSON message it got
   before;
3. the content type follows the mode - `text/event-stream` for a
   stream, `application/json` for a whole body;
4. the usage in the final chunk reaches the ledger, the same way the
   buffered path records usage;
5. a second request for a box that is already serving the model is
   refused QUICKLY with the mesh's retryable 409, not queued behind
   the stream and not dropped.
"""

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import gateway  # noqa: E402
import lan_keys  # noqa: E402
import mesh as M  # noqa: E402
import reservations  # noqa: E402


#: The frames an OpenAI-compatible server sends for one answer: the
#: first carries the role, the second the content, the third the
#: finish reason AND the usage.
SSE_FRAMES = [
    {"id": "chatcmpl-1", "object": "chat.completion.chunk", "created": 1,
     "model": "mock-model",
     "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""},
                  "finish_reason": None}]},
    {"id": "chatcmpl-1", "object": "chat.completion.chunk", "created": 1,
     "model": "mock-model",
     "choices": [{"index": 0, "delta": {"content": "Hello"},
                  "finish_reason": None}]},
    {"id": "chatcmpl-1", "object": "chat.completion.chunk", "created": 1,
     "model": "mock-model",
     "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
     "usage": {"prompt_tokens": 7, "completion_tokens": 3,
               "total_tokens": 10}},
]


def _sse(chunks=None, done=True) -> bytes:
    """An SSE body, in the framing the OpenAI contract specifies."""
    out = b""
    for chunk in (SSE_FRAMES if chunks is None else chunks):
        out += ("data: " + json.dumps(chunk) + "\n\n").encode()
    if done:
        out += b"data: [DONE]\n\n"
    return out


def _frames(body: bytes) -> list:
    """The JSON payloads of an SSE body, in order."""
    out = []
    for frame in body.decode().split("\n\n"):
        for line in frame.splitlines():
            if not line.startswith("data:"):
                continue
            data = line[len("data:"):].strip()
            if data and data != "[DONE]":
                out.append(json.loads(data))
    return out


class _Upstream(BaseHTTPRequestHandler):
    """A tiny OpenAI-compatible upstream that speaks SSE.

    **The stream is held open until the test says so** (`release`), so
    a test can look at the wire while the answer is still being
    produced.
    """

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep the console readable
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode() or "{}")
        except Exception:
            body = {}
        self.server.bodies.append(body)
        if body.get("stream"):
            self._stream()
        else:
            self._whole(body)

    def _whole(self, body):
        payload = json.dumps({
            "id": "chatcmpl-2", "object": "chat.completion", "created": 1,
            "model": body.get("model") or "mock-model",
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "Hello"}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3,
                      "total_tokens": 10},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _stream(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        # The first frame goes out at once; the rest waits for the
        # test, so the stream can be seen while it is still open.
        self.wfile.write(_sse(SSE_FRAMES[:1], done=False))
        self.wfile.flush()
        self.server.first_frame.set()
        self.server.release.wait(30)
        self.wfile.write(_sse(SSE_FRAMES[1:]))
        self.wfile.flush()


@pytest.fixture()
def upstream():
    """A real HTTP server that speaks the OpenAI streaming contract."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
    server.bodies = []
    server.first_frame = threading.Event()
    server.release = threading.Event()
    server.release.set()          # by default the stream finishes at once
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.release.set()
        server.shutdown()
        server.server_close()


@pytest.fixture()
def mesh(tmp_path, upstream):
    """A mesh with one box, served by the fake upstream.

    The mesh is the mesh's own class: the routing, the admission claim
    and the borrow are the production ones. Only the two facts that
    would need the network are stubbed - the model is resident, and it
    is a big one (so the box serves one request at a time).
    """
    m = M.Mesh.__new__(M.Mesh)
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"targets": {}}, indent=2))
    m.config_path = str(path)
    m.raw = json.loads(path.read_text())
    m.targets = []
    m.by_id = {}
    m.policy = {}
    m.defaults = {}
    m.disabled_targets = set()
    m.agent = ""
    m._leases = {}
    m._default_lease = 300
    m._catalogue_cache = None
    m._find_cache = None
    target = M.Target(
        id="mock-box", kind="tiiny",
        base_url="http://127.0.0.1:%d/v1" % upstream.server_address[1],
        models=["mock-model"], priority=10, capabilities=["chat"],
        extra_body={"chat_template_kwargs": {"enable_thinking": False}})
    m.targets.append(target)
    m.by_id[target.id] = target
    # The model is resident: nothing is loaded and nothing is evicted.
    # These tests are about the stream, not about the borrow.
    m.borrow = lambda target, model: {"needed": False, "ok": True,
                                      "was_resident": []}
    # A big model: one request at a time for this box.
    m._model_footprint = lambda target, model: 48.0
    return m


@pytest.fixture()
def gateway_server(tmp_path, mesh, monkeypatch):
    """The real gateway Handler, over a real socket, stores scratched."""
    monkeypatch.setattr(gateway, "EXPOSED", False)
    monkeypatch.setattr(gateway, "KEY_FILE", str(tmp_path / "gateway_key"))
    monkeypatch.setattr(lan_keys, "keys_path",
                        lambda: tmp_path / "device_keys.json")
    monkeypatch.setattr(lan_keys, "audit_path",
                        lambda: tmp_path / "lan_audit.jsonl")
    monkeypatch.setattr(reservations, "RESERVATIONS_DIR", tmp_path)
    monkeypatch.setattr(reservations, "RESERVATIONS_FILE",
                        tmp_path / "reservations.json")
    monkeypatch.setattr(reservations, "TIINY_LOCKS_DIR", tmp_path / "locks")
    (tmp_path / "locks").mkdir()
    # The claims live beside the mesh's own config. The mesh here is a
    # fixture, so the claims go to the fixture's directory - and the
    # admission limit itself is the production one.
    monkeypatch.setattr(M, "_claims_dir", lambda: tmp_path / "claims")
    monkeypatch.setattr(gateway, "_load_mesh", lambda: mesh)

    server = ThreadingHTTPServer(("127.0.0.1", 0), gateway.Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield port
    finally:
        server.shutdown()
        server.server_close()


def _post(port, body, headers=None, timeout=30):
    """One chat request to the gateway under test."""
    data = json.dumps(body).encode()
    req = Request("http://127.0.0.1:%d/v1/chat/completions" % port, data=data,
                  headers={"Content-Type": "application/json",
                           "Authorization": "Bearer %s" % gateway._key(),
                           **(headers or {})},
                  method="POST")
    try:
        with urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers.items()), r.read()
    except HTTPError as exc:
        return exc.code, dict(exc.headers.items()), exc.read()


def _stream_request(port, timeout=60, sink=None):
    """A streaming chat request.

    `sink` is filled as soon as the RESPONSE HEADERS arrive - before
    the body is read - so a test can see that the client has an answer
    while the stream is still being produced.
    """
    req = Request("http://127.0.0.1:%d/v1/chat/completions" % port,
                  data=json.dumps({"model": "mock-box/mock-model",
                                   "messages": [{"role": "user",
                                                 "content": "hi"}],
                                   "stream": True}).encode(),
                  headers={"Content-Type": "application/json",
                           "Authorization": "Bearer %s" % gateway._key()},
                  method="POST")
    response = urlopen(req, timeout=timeout)
    status = response.status
    headers = dict(response.headers.items())
    if sink is not None:
        sink["status"] = status
        sink["headers"] = headers
    try:
        body = response.read()
    finally:
        response.close()
    return status, headers, body


# --- 1. a streaming client gets a stream -----------------------------------

def test_a_streaming_request_is_answered_with_sse(gateway_server):
    """The OpenAI contract: 200, `text/event-stream`, `data:` frames,
    and a last frame of `data: [DONE]`."""
    status, headers, body = _post(gateway_server, {
        "model": "mock-box/mock-model",
        "messages": [{"role": "user", "content": "hi"}],
        "stream": True,
    })
    assert status == 200, body
    assert headers.get("Content-Type") == "text/event-stream", headers
    text = body.decode()
    assert text.endswith("data: [DONE]\n\n"), text[-120:]
    assert len(_frames(body)) == 3, text


def test_the_frames_are_chunks_and_not_whole_messages(gateway_server):
    """A chunk carries a delta. Relabelling a chunk as a whole message
    is the bug: the client reads `choices[0].message` and finds
    nothing, and every token arrives as a finished answer."""
    _status, _headers, body = _post(gateway_server, {
        "model": "mock-box/mock-model",
        "messages": [{"role": "user", "content": "hi"}],
        "stream": True,
    })
    frames = _frames(body)
    for frame in frames:
        assert frame["object"] == "chat.completion.chunk", frame
        choice = frame["choices"][0]
        assert "delta" in choice, "a chunk carries a delta: %s" % choice
        assert "message" not in choice, \
            "a chunk is not a whole message: %s" % choice
    assert frames[0]["choices"][0]["delta"]["role"] == "assistant"
    assert frames[1]["choices"][0]["delta"]["content"] == "Hello"
    assert frames[2]["choices"][0]["finish_reason"] == "stop"


def test_the_accept_header_alone_asks_for_a_stream(gateway_server, upstream):
    """A client that says `Accept: text/event-stream` and nothing else
    still wants a stream - and the upstream is told to produce one."""
    status, headers, body = _post(
        gateway_server,
        {"model": "mock-box/mock-model", "messages": []},
        headers={"Accept": "text/event-stream"})
    assert status == 200, body
    assert headers.get("Content-Type") == "text/event-stream", headers
    assert body.decode().endswith("data: [DONE]\n\n")
    assert upstream.bodies[-1].get("stream") is True, upstream.bodies[-1]


def test_the_upstream_is_asked_to_stream_with_the_targets_extra_body(
        gateway_server, upstream):
    """The body the upstream sees says `stream`, carries the model's
    own id, and has the target's extra body merged in."""
    _post(gateway_server, {"model": "mock-box/mock-model",
                           "messages": [], "stream": True})
    assert upstream.bodies, "the upstream was never called"
    body = upstream.bodies[-1]
    assert body.get("stream") is True, body
    assert body.get("model") == "mock-model", body
    assert body.get("chat_template_kwargs") == {"enable_thinking": False}, body


# --- 2. the buffered path is unchanged -------------------------------------

def test_a_non_streaming_request_still_gets_a_whole_json_message(
        gateway_server):
    """The ordinary client is untouched: JSON, and a whole message at
    `choices[0].message.content`."""
    status, headers, body = _post(gateway_server, {
        "model": "mock-box/mock-model",
        "messages": [{"role": "user", "content": "hi"}],
    })
    assert status == 200, body
    assert headers.get("Content-Type") == "application/json", headers
    doc = json.loads(body)
    assert doc["choices"][0]["message"]["content"] == "Hello"
    assert "delta" not in doc["choices"][0]


# --- 3. the content type follows the mode ----------------------------------

def test_the_content_type_follows_the_mode(gateway_server):
    """One assertion for both sides of the contract: a stream is
    `text/event-stream`, a whole body is `application/json`."""
    _s_status, s_headers, _s_body = _post(gateway_server, {
        "model": "mock-box/mock-model", "messages": [], "stream": True})
    _j_status, j_headers, _j_body = _post(gateway_server, {
        "model": "mock-box/mock-model", "messages": []})
    assert s_headers.get("Content-Type") == "text/event-stream"
    assert j_headers.get("Content-Type") == "application/json"


# --- 4. usage accounting works in both modes -------------------------------

def test_the_usage_in_the_final_chunk_reaches_the_ledger(
        gateway_server, monkeypatch):
    """The final chunk's usage block is the same fact the buffered path
    reads out of the body - and the ledger must see it.

    **Asserted on the row, not on a call count.** A ledger that was
    written with no token counts would still be a row, and a row with
    no counts is a request whose cost is unknown - which is not the
    same as a request that was counted.
    """
    rows = []
    monkeypatch.setattr(gateway.ledger, "record",
                        lambda row: rows.append(row) or True)
    status, _headers, _body = _post(gateway_server, {
        "model": "mock-box/mock-model", "messages": [], "stream": True})
    assert status == 200
    assert rows, "the streaming request wrote no ledger row"
    row = rows[-1]
    assert row["counted"] is True, row
    assert row["prompt"] == 7, row
    assert row["completion"] == 3, row
    assert row["total"] == 10, row
    assert row["target"] == "mock-box", row
    assert row["model"] == "mock-model", row
    assert row["requested_model"] == "mock-box/mock-model", row


def test_the_buffered_path_still_records_its_usage(
        gateway_server, monkeypatch):
    """The other half: the ordinary path is unchanged."""
    rows = []
    monkeypatch.setattr(gateway.ledger, "record",
                        lambda row: rows.append(row) or True)
    status, _headers, _body = _post(gateway_server, {
        "model": "mock-box/mock-model", "messages": []})
    assert status == 200
    assert rows, "the buffered request wrote no ledger row"
    assert rows[-1]["total"] == 10, rows[-1]


# --- 5. the admission limit still holds for a stream -----------------------

def test_a_second_request_for_a_busy_box_gets_a_retryable_409(
        gateway_server, upstream):
    """One request per (box, model), for a streaming client too.

    The refusal must be QUICK: the box is busy serving a stream, and
    an agent that is told "no, ask again" comes back in a minute. A
    request that hangs, or that is dropped, is not a refusal - it is a
    lost job.
    """
    upstream.release.clear()
    first = {}

    def _first():
        first["result"] = _stream_request(gateway_server)

    thread = threading.Thread(target=_first)
    thread.start()
    try:
        assert upstream.first_frame.wait(10), "the upstream never started"
        started = time.time()
        status, _headers, body = _post(gateway_server, {
            "model": "mock-box/mock-model", "messages": [], "stream": True},
            timeout=30)
        elapsed = time.time() - started
        assert status == 409, body
        doc = json.loads(body)
        assert doc.get("retryable") is True, doc
        assert doc["error"].get("retryable") is True, doc
        assert doc["error"]["type"] == "capacity_refusal", doc
        assert elapsed < 15, "the refusal took %.1fs - it must be quick" % elapsed
    finally:
        upstream.release.set()
        thread.join(60)
    assert first["result"][0] == 200, first["result"]


def test_the_stream_is_copied_as_it_arrives(gateway_server, upstream):
    """The client has the response headers while the upstream is still
    streaming.

    **This is the difference between a stream and a slow JSON body.**
    A gateway that reads the whole upstream answer before it answers
    the client would hold the headers back until the last token - and
    the whole point of asking for a stream is the first token.
    """
    upstream.release.clear()
    got = {}

    def _client():
        got["result"] = _stream_request(gateway_server, sink=got)

    thread = threading.Thread(target=_client)
    thread.start()
    try:
        assert upstream.first_frame.wait(10), "the upstream never started"
        deadline = time.time() + 10
        while time.time() < deadline and "status" not in got:
            time.sleep(0.02)
        assert "status" in got, \
            "the client waited for the whole stream before it got an answer"
        assert got["status"] == 200
        assert got["headers"].get("Content-Type") == "text/event-stream", \
            got["headers"]
    finally:
        upstream.release.set()
        thread.join(60)
    status, headers, body = got["result"]
    assert status == 200
    assert headers.get("Content-Type") == "text/event-stream", headers
    assert body.decode().endswith("data: [DONE]\n\n")
