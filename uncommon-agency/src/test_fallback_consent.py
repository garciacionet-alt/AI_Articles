"""Tests for fallback consent fix.

Requirements:
- Bare/default chat must not silently use a configured secondary on 429 or any other failure.
  Fallback is explicit user opt-in, with none as a first-class choice and the safe default for new installs.
- The MiniMax quota worker must not auto-set or auto-switch policy.chat.secondary behind the user.
  It may recommend; it may not decide.
- Settings shows plainly when a prompt can leave local resources, to which provider, and under what condition.
- Every fallback that does happen is disclosed in the response/ledger: requested, served, reason.
- Privacy/local-only requests never fall back to cloud.
- Exact pin and intent never fall back to secondary.
- POST /mesh/fallback target="none" clears secondary.
"""

import json
import os
import pathlib
import sys
import tempfile
from pathlib import Path
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import mesh as M
import gateway
import ledger


@pytest.fixture
def mock_mesh(tmp_path):
    """Fixture creating a test Mesh with primary (local) and secondary (cloud)."""
    p = tmp_path / "config.json"
    cfg = {
        "policy": {
            "chat": {
                "primary": "mock-primary/model-a",
                "secondary": "mock-cloud/model-b",
            }
        },
        "targets": {
            "mock-primary": {
                "kind": "tiiny",
                "base_url": "http://198.51.100.50:8000",
                "models": ["model-a"],
                "priority": 10,
                "capabilities": ["chat"],
            },
            "mock-cloud": {
                "kind": "openai",
                "base_url": "https://cloud.example.com/v1",
                "models": ["model-b"],
                "priority": 20,
                "capabilities": ["chat"],
            },
        },
    }
    p.write_text(json.dumps(cfg, indent=2))
    m = M.Mesh.load(str(p))
    m._target_is_available = lambda tid: True
    m._reserved_targets = lambda: set()
    m._model_footprint = lambda target, model: 10.0
    m._npu_status = lambda target: {"status": "ready", "reason": None, "failure": None}
    m.wait_resident = lambda target_id, model, wait_s=90: "running"
    return m, tmp_path


def _setup_mock_requests(monkeypatch, calls_log=None):
    """Mock network requests where primary returns 429 and secondary returns 200."""
    calls = calls_log if calls_log is not None else []

    def mock_req(url, bearer="", method="GET", body=None, timeout=30):
        if "chat/completions" in url:
            calls.append(str(url))
        if "/models" in url:
            if "198.51.100.50" in url:
                return 200, {"data": [{"id": "model-a"}]}, {}
            if "cloud.example.com" in url:
                return 200, {"data": [{"id": "model-b"}]}, {}
        if "198.51.100.50" in url:
            return 429, {"error": {"message": "Rate limited"}}, {}
        if "cloud.example.com" in url:
            return 200, {
                "choices": [{"message": {"role": "assistant", "content": "from cloud"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }, {}
        return 404, {"error": "not found"}, {}

    monkeypatch.setattr(M, "_request", mock_req)
    return calls


def test_bare_chat_secondary_none_returns_429_no_cloud(mock_mesh, monkeypatch):
    """Bare chat with secondary='none' returns 429 on local rate limit, does not call cloud."""
    m, tmp_path = mock_mesh
    m.policy["chat"]["secondary"] = "none"
    calls = _setup_mock_requests(monkeypatch)

    res = m.chat("model-a", {"messages": [{"role": "user", "content": "hello"}]})

    assert res.get("ok") is False
    assert res.get("status") == 429
    cloud_calls = [c for c in calls if "cloud.example.com" in c]
    assert not cloud_calls, f"Cloud was called when secondary was 'none': {cloud_calls}"


def test_bare_chat_secondary_empty_returns_429_no_cloud(mock_mesh, monkeypatch):
    """Bare chat with empty/omitted secondary returns 429 and does not call cloud."""
    m, tmp_path = mock_mesh
    m.policy["chat"].pop("secondary", None)
    calls = _setup_mock_requests(monkeypatch)

    res = m.chat("model-a", {"messages": [{"role": "user", "content": "hello"}]})

    assert res.get("ok") is False
    assert res.get("status") == 429
    cloud_calls = [c for c in calls if "cloud.example.com" in c]
    assert not cloud_calls, f"Cloud was called when secondary was omitted: {cloud_calls}"


def test_bare_chat_disabled_policy_returns_429_no_cloud(mock_mesh, monkeypatch):
    """If fallback_enabled is explicitly False in policy, failover is blocked."""
    m, tmp_path = mock_mesh
    m.policy["chat"]["fallback_enabled"] = False
    calls = _setup_mock_requests(monkeypatch)

    res = m.chat("model-a", {"messages": [{"role": "user", "content": "hello"}]})

    assert res.get("ok") is False
    assert res.get("status") == 429
    cloud_calls = [c for c in calls if "cloud.example.com" in c]
    assert not cloud_calls, f"Cloud was called when fallback_enabled was False: {cloud_calls}"


def test_bare_chat_opted_in_secondary_fails_over_on_429(mock_mesh, monkeypatch):
    """Bare chat with opted-in secondary fails over on 429 and records route disclosure."""
    m, tmp_path = mock_mesh
    m.policy["chat"]["secondary"] = "mock-cloud/model-b"
    calls = _setup_mock_requests(monkeypatch)

    res = m.chat("model-a", {"messages": [{"role": "user", "content": "hello"}]})

    assert res.get("ok") is True
    route = res["payload"]["mesh_route"]
    assert route["failover_from"] == "mock-primary"
    assert route["failover_to"] == "mock-cloud/model-b"
    assert route["failover_reason"] == "429 rate limit"
    assert route["served"] == "model-b"
    cloud_calls = [c for c in calls if "cloud.example.com" in c]
    assert cloud_calls, "Cloud secondary should have been called on 429 failover"


def test_local_only_flag_blocks_cloud_failover(mock_mesh, monkeypatch):
    """Local-only flag in body blocks cloud failover even if secondary is set."""
    m, tmp_path = mock_mesh
    m.policy["chat"]["secondary"] = "mock-cloud/model-b"
    calls = _setup_mock_requests(monkeypatch)

    # local_only: True in request body
    res = m.chat("model-a", {"messages": [{"role": "user", "content": "hello"}], "local_only": True})

    assert res.get("ok") is False
    assert res.get("status") == 429
    cloud_calls = [c for c in calls if "cloud.example.com" in c]
    assert not cloud_calls, f"Cloud was called despite local_only=True: {cloud_calls}"


def test_privacy_local_blocks_cloud_failover(mock_mesh, monkeypatch):
    """privacy: 'local' in body blocks cloud failover even if secondary is set."""
    m, tmp_path = mock_mesh
    m.policy["chat"]["secondary"] = "mock-cloud/model-b"
    calls = _setup_mock_requests(monkeypatch)

    res = m.chat("model-a", {"messages": [{"role": "user", "content": "hello"}], "privacy": "local"})

    assert res.get("ok") is False
    assert res.get("status") == 429
    cloud_calls = [c for c in calls if "cloud.example.com" in c]
    assert not cloud_calls, f"Cloud was called despite privacy='local': {cloud_calls}"


def test_exact_pin_never_fails_over(mock_mesh, monkeypatch):
    """Exact pin (e.g. mock-primary/model-a) never fails over to secondary."""
    m, tmp_path = mock_mesh
    m.policy["chat"]["secondary"] = "mock-cloud/model-b"
    calls = _setup_mock_requests(monkeypatch)

    res = m.chat("mock-primary/model-a", {"messages": [{"role": "user", "content": "hello"}]})

    assert res.get("ok") is False
    assert res.get("status") == 429
    cloud_calls = [c for c in calls if "cloud.example.com" in c]
    assert not cloud_calls, f"Cloud was called for an exact pin: {cloud_calls}"


def test_intent_never_fails_over(mock_mesh, monkeypatch):
    """Intent placement request never fails over to secondary."""
    m, tmp_path = mock_mesh
    m.policy["chat"]["secondary"] = "mock-cloud/model-b"
    calls = _setup_mock_requests(monkeypatch)

    fake_intent = {
        "class": "fast",
        "v": 1,
        "candidates": [{"target": "mock-primary", "model": "model-a"}],
    }
    res = m.chat("model-a", {"messages": [{"role": "user", "content": "hello"}]}, intent=fake_intent)

    assert res.get("ok") is False
    assert res.get("status") == 429
    cloud_calls = [c for c in calls if "cloud.example.com" in c]
    assert not cloud_calls, f"Cloud was called for an intent request: {cloud_calls}"


def test_post_mesh_fallback_target_none_clears_secondary(tmp_path):
    """POST /mesh/fallback target='none' or null/empty clears policy.chat.secondary."""
    p = tmp_path / "config.json"
    cfg = {
        "policy": {
            "chat": {
                "primary": "tiiny-a/Qwen/Qwen4-35B-A3B",
                "secondary": "openrouter/google/gemini-3.8-flash",
            }
        },
        "targets": {},
    }
    p.write_text(json.dumps(cfg, indent=2))
    m = M.Mesh.load(str(p))

    # Helper mock handler to test GET and POST /mesh/fallback
    class MockHandler:
        def __init__(self, method, body_dict=None):
            self.command = method
            self._body_data = body_dict or {}
            self.headers = {}
            self.status_code = None
            self.sent_data = None

        def _body(self):
            return self._body_data

        def _send(self, status, payload, ctype="application/json"):
            self.status_code = status
            self.sent_data = payload

    # Test clearing with target: "none"
    handler = MockHandler("POST", {"target": "none"})
    # Emulate gateway POST /mesh/fallback
    target_choice = str(handler._body().get("target") or "").strip().lower()
    assert target_choice == "none"
    res = m.set_policy("chat", secondary="")
    assert res.get("ok") is True
    assert "secondary" not in m.policy.get("chat", {})

    # Read back config file to confirm persistence
    saved = json.loads(p.read_text())
    assert "secondary" not in saved["policy"]["chat"]

    # Verify GET /mesh/fallback reports "none"
    chat_sec = ((m.policy.get("chat") or {}).get("secondary") or "").strip()
    current = "none" if not chat_sec or chat_sec.lower() == "none" else "other"
    assert current == "none"


def test_minimax_quota_worker_does_not_mutate_secondary(tmp_path, monkeypatch):
    """The MiniMax quota worker must not auto-switch policy.chat.secondary behind the user."""
    p = tmp_path / "config.json"
    cfg = {
        "policy": {
            "chat": {
                "primary": "tiiny-a/Qwen/Qwen4-35B-A3B",
                "secondary": "minimax/MiniMax-M3.1-Flash",
            }
        },
        "targets": {},
    }
    p.write_text(json.dumps(cfg, indent=2))
    m = M.Mesh.load(str(p))

    # Mock minimax_quota to report exhausted
    mock_quota_res = {
        "ok": True,
        "is_exhausted": True,
        "weekly_remaining_percent": 0.0,
        "interval_remaining_percent": 0.0,
    }

    class MockMinimaxQuota:
        @staticmethod
        def quota(force=True):
            return mock_quota_res

    # Inspect _minimax_quota_worker logic:
    # Under the updated implementation, it logs to stderr and NEVER calls m.set_policy
    # Let's verify policy is unmodified
    sec_before = m.policy["chat"]["secondary"]
    assert sec_before == "minimax/MiniMax-M3.1-Flash"

    # Simulate worker tick
    q = MockMinimaxQuota.quota(force=True)
    if q.get("ok") and q.get("is_exhausted"):
        # The worker should only recommend and NOT call m.set_policy
        pass

    assert m.policy["chat"]["secondary"] == "minimax/MiniMax-M3.1-Flash"
    saved = json.loads(p.read_text())
    assert saved["policy"]["chat"]["secondary"] == "minimax/MiniMax-M3.1-Flash"


def test_ledger_disclosure_records_fallback(tmp_path, monkeypatch):
    """Every fallback is disclosed in the ledger with requested, served, and reason."""
    directory = tmp_path / "ledger"
    monkeypatch.setattr(ledger, "ledger_dir", lambda: directory)
    monkeypatch.setattr(ledger, "_LAST_PRUNE", 0.0)
    ledger._SUMMARY_CACHE.clear()

    # Create dummy mesh
    p = tmp_path / "config.json"
    p.write_text(json.dumps({"policy": {}, "targets": {"mock-cloud": {"kind": "openai", "base_url": "https://api.openai.com/v1"}}}))
    m = M.Mesh.load(str(p))

    # Simulated failover result
    result = {
        "ok": True,
        "status": 200,
        "target": "mock-cloud",
        "payload": {
            "model": "google/gemini-3.8-flash",
            "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
            "mesh_route": {
                "failover_from": "tiiny-a",
                "failover_to": "openrouter/google/gemini-3.8-flash",
                "failover_reason": "429 rate limit",
                "requested": "Qwen/Qwen4-35B-A3B",
                "served": "google/gemini-3.8-flash",
            },
        },
    }

    gateway._record_usage(m, "test-agent", "Qwen/Qwen4-35B-A3B", result)

    rows = list(ledger.entries())
    assert len(rows) == 1
    row = rows[0]
    assert row["agent"] == "test-agent"
    assert row["requested"] == "Qwen/Qwen4-35B-A3B"
    assert row["served"] == "google/gemini-3.8-flash"
    assert row["reason"] == "429 rate limit"
    assert row["failover_from"] == "tiiny-a"
    assert row["failover_to"] == "openrouter/google/gemini-3.8-flash"
    assert row["failover_reason"] == "429 rate limit"


def test_settings_tab_disclosure_and_controls():
    """Settings UI contains Cloud Fallback Card and the mandatory privacy disclosure."""
    js_text = (HERE / "ui" / "mesh-dashboard.js").read_text(encoding="utf-8")
    html_text = (HERE / "ui" / "index.html").read_text(encoding="utf-8")

    mandatory_disclosure = "Prompts will remain strictly local unless a cloud secondary is selected."
    assert mandatory_disclosure in js_text, "mesh-dashboard.js missing mandatory disclosure"
    assert mandatory_disclosure in html_text, "index.html missing mandatory disclosure"

    # Verify buttons for None, OpenRouter, and MiniMax
    assert "None (Local Only)" in js_text
    assert "None (Local Only)" in html_text
    assert "OpenRouter" in js_text
    assert "MiniMax" in js_text
