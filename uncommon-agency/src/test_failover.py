#!/usr/bin/env python3
"""Test transparent 429 failover in mesh.py."""

import json
import os
import pathlib
import sys
import tempfile


def test_429_failover():
    # Setup a mesh with primary target that returns 429 and secondary that returns 200
    doc = {
        "policy": {
            "chat": {
                "primary": "mock-primary/model-a",
                "secondary": "mock-secondary/model-b"
            }
        },
        "targets": {
            "mock-primary": {
                "kind": "openai",
                "base_url": "http://192.0.2.1/v1",
                "models": ["model-a"],
                "priority": 10,
                "capabilities": ["chat"]
            },
            "mock-secondary": {
                "kind": "openai",
                "base_url": "http://192.0.2.2/v1",
                "models": ["model-b"],
                "priority": 20,
                "capabilities": ["chat"]
            }
        }
    }

    # The mesh reads the credential file when it loads a config, so this
    # test points it at an empty one. Otherwise reading a config drops the
    # operator's real keys into the environment of the whole test session,
    # where a later test - one that resolves a device key from the
    # environment before it reads its own file - silently answers with
    # them. The import happens here too, rather than at the top of the
    # file, so that collecting this file changes nothing at all.
    with tempfile.TemporaryDirectory() as tmp:
        env_file = pathlib.Path(tmp) / ".env"
        env_file.write_text("")
        old_env = os.environ.get("TIINY_MESH_ENV")
        os.environ["TIINY_MESH_ENV"] = str(env_file)
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
        try:
            import mesh as M

            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
                json.dump(doc, tf)
                path = tf.name

            m = M.Mesh.load(path)
            os.unlink(path)

            # Monkeypatch _request
            def mock_request(url, bearer="", method="GET", body=None, timeout=30):
                # **The catalogue answers normally.** An unqualified
                # model has to be resolvable before anything can be
                # tried, so a mock that 429s the catalogue would make
                # the unqualified path unresolvable - and the test
                # would be about the mock rather than the failover.
                if "192.0.2.1" in url and "/models" in url:
                    return 200, {"data": [{"id": "model-a"}]}, {}
                if "192.0.2.2" in url and "/models" in url:
                    return 200, {"data": [{"id": "model-b"}]}, {}
                if "192.0.2.1" in url:
                    return 429, {"error": {"message": "Rate limit exceeded"}}, {}
                if "192.0.2.2" in url:
                    return 200, {"choices": [{"message": {"role": "assistant", "content": "Success from secondary"}}]}, {}
                return 404, None, {}

            old_req = M._request
            M._request = mock_request
            try:
                # **An UNQUALIFIED request may still fail over to the
                # configured secondary.** That is policy the operator
                # chose: a different model, doing different work, and
                # the route says so.
                res = m.chat("model-a", {"messages": [{"role": "user", "content": "hi"}]})
                assert res.get("ok") is True, f"Expected ok=True, got {res}"
                assert res["payload"]["choices"][0]["message"]["content"] == "Success from secondary"
                route = res["payload"]["mesh_route"]
                assert route["failover_from"] == "mock-primary", route
                assert route["failover_reason"] == "429 rate limit", route
                print("  ok    429 failover to secondary")

                # **And a TARGET-QUALIFIED request may not.** A pin is
                # the caller naming a box AND a model; failing that over
                # to the cloud would answer a pinned request with a
                # different model on a different machine, and the caller
                # would never know. A pin that cannot be served is
                # refused with the upstream's own 429.
                res = m.chat("mock-primary/model-a", {"messages": [{"role": "user", "content": "hi"}]})
                assert res.get("ok") is not True, f"a pinned request must not fail over: {res}"
                assert res.get("status") == 429, res
                print("  ok    429 on a pinned request is NOT failed over")
            finally:
                M._request = old_req
        finally:
            if old_env is None:
                os.environ.pop("TIINY_MESH_ENV", None)
            else:
                os.environ["TIINY_MESH_ENV"] = old_env


if __name__ == "__main__":
    test_429_failover()
    print("FAILURES: 0")


def test_an_intent_request_never_fails_over():
    """**The set is the whole permission - an intent does not fail over.**

    A bare model id is the one case where the operator's cloud
    secondary may answer: that is policy they chose, for a request that
    named nothing.

    An intent request is the opposite case. The caller named the
    places the work may run, and the mesh never substitutes outside
    that set - not even to the provider the operator configured as a
    fallback for a DIFFERENT kind of request. The secondary is often
    cloud, and a prompt that was going to a Tiiny must not leave the
    building.

    So an intent whose only candidate is rate-limited is REFUSED, with
    the upstream's own 429, rather than quietly answered by a provider
    the caller did not ask for.
    """
    import json as _json
    import os as _os
    import pathlib as _pathlib
    import sys as _sys
    import tempfile as _tempfile

    doc = {
        "policy": {"chat": {"primary": "mock-primary/model-a",
                            "secondary": "mock-secondary/model-b"}},
        "targets": {
            "mock-primary": {"kind": "openai", "base_url": "http://192.0.2.1/v1",
                             "models": ["model-a"], "priority": 10,
                             "capabilities": ["chat"]},
            "mock-secondary": {"kind": "openai", "base_url": "http://192.0.2.2/v1",
                                "models": ["model-b"], "priority": 20,
                                "capabilities": ["chat"]},
        },
    }

    with _tempfile.TemporaryDirectory() as tmp:
        env_file = _pathlib.Path(tmp) / ".env"
        env_file.write_text("")
        old_env = _os.environ.get("TIINY_MESH_ENV")
        _os.environ["TIINY_MESH_ENV"] = str(env_file)
        _sys.path.insert(0, str(_pathlib.Path(__file__).resolve().parent))
        try:
            import mesh as M

            with _tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
                _json.dump(doc, tf)
                path = tf.name
            m = M.Mesh.load(path)
            _os.unlink(path)

            called = []

            def mock_request(url, bearer="", method="GET", body=None, timeout=30):
                if "192.0.2.1" in url and "/models" in url:
                    return 200, {"data": [{"id": "model-a"}]}, {}
                if "192.0.2.2" in url and "/models" in url:
                    return 200, {"data": [{"id": "model-b"}]}, {}
                if "192.0.2.1" in url:
                    called.append("primary")
                    return 429, {"error": {"message": "Rate limit exceeded"}}, {}
                if "192.0.2.2" in url:
                    called.append("secondary")
                    return 200, {"choices": [{"message": {"role": "assistant",
                                                         "content": "Success from secondary"}}]}, {}
                return 404, None, {}

            old_req = M._request
            M._request = mock_request
            try:
                intent = {"v": 1, "class": "code",
                          "candidates": [{"target": "mock-primary",
                                          "model": "model-a"}]}

                res = m.chat("model-a", {"messages": [{"role": "user", "content": "hi"}]},
                             intent=intent)

                # **The upstream's own 429 came back.**
                assert res.get("ok") is not True, \
                    "an intent request must not be answered by the secondary: %s" % res
                assert res.get("status") == 429, res

                # **And the secondary was never called.**
                assert "secondary" not in called, \
                    "the cloud secondary was asked to answer an intent request: %s" % called
                print("  ok    an intent request does NOT fail over to the secondary")
            finally:
                M._request = old_req
        finally:
            if old_env is None:
                _os.environ.pop("TIINY_MESH_ENV", None)
            else:
                _os.environ["TIINY_MESH_ENV"] = old_env
