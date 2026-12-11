#!/usr/bin/env python3
"""MiniMax quota client tests — offline, fixture-driven."""

import json
import os
import sys
import tempfile
import pathlib
from pathlib import Path

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import minimax_quota


def t(name, fn):
    try:
        fn()
        print("  ok   ", name)
        return 0
    except AssertionError as e:
        print("  FAIL ", name, "-", e)
        return 1


fails = 0


def test_normal_active_response():
    """Normal active response -> ok=True, is_exhausted=False."""
    def mock_fetch(url, bearer, timeout=15):
        assert url == "https://api.minimax.io/v1/token_plan/remains"
        return 200, {
            "model_remains": [
                {
                    "model_name": "general",
                    "current_interval_remaining_percent": 72.5,
                    "current_interval_status": 1,
                    "current_weekly_remaining_percent": 80.0,
                    "current_weekly_status": 1,
                    "weekly_remains_time": 14400000,
                }
            ]
        }, None

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
        cache_path = tf.name
    try:
        res = minimax_quota.quota(cache_path=cache_path, force=True,
                                  _fetcher=mock_fetch)
        assert res["ok"] is True, res
        assert res["is_exhausted"] is False, res
        assert res["interval_remaining_percent"] == 72.5, res
        assert res["interval_status"] == 1, res
        assert res["weekly_remaining_percent"] == 80.0, res
        assert res["weekly_status"] == 1, res
        assert res["weekly_remains_time_s"] == 14400, res
        assert res["cached"] is False
        assert res["error"] is None, res
        assert res["fetched_at"] is not None
    finally:
        if os.path.exists(cache_path):
            os.unlink(cache_path)


def test_weekly_exhausted():
    """Weekly quota exhausted (status 2, 0%) -> ok=True, is_exhausted=True."""
    def mock_fetch(url, bearer, timeout=15):
        assert url == "https://api.minimax.io/v1/token_plan/remains"
        return 200, {
            "model_remains": [
                {
                    "model_name": "general",
                    "current_interval_remaining_percent": 10.0,
                    "current_interval_status": 1,
                    "current_weekly_remaining_percent": 0.0,
                    "current_weekly_status": 2,
                    "weekly_remains_time": 0,
                }
            ]
        }, None

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
        cache_path = tf.name
    try:
        res = minimax_quota.quota(cache_path=cache_path, force=True,
                                  _fetcher=mock_fetch)
        assert res["ok"] is True, res
        assert res["is_exhausted"] is True, res
        assert res["weekly_status"] == 2, res
        assert res["weekly_remaining_percent"] == 0.0, res
    finally:
        if os.path.exists(cache_path):
            os.unlink(cache_path)


def test_interval_exhausted():
    """Interval exhausted (interval_status=2, even with weekly remaining) ->
    is_exhausted=True."""
    def mock_fetch(url, bearer, timeout=15):
        assert url == "https://api.minimax.io/v1/token_plan/remains"
        return 200, {
            "model_remains": [
                {
                    "model_name": "general",
                    "current_interval_remaining_percent": 0.0,
                    "current_interval_status": 2,
                    "current_weekly_remaining_percent": 50.0,
                    "current_weekly_status": 1,
                    "weekly_remains_time": 7200000,
                }
            ]
        }, None

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
        cache_path = tf.name
    try:
        res = minimax_quota.quota(cache_path=cache_path, force=True,
                                  _fetcher=mock_fetch)
        assert res["ok"] is True, res
        assert res["is_exhausted"] is True, res
        assert res["interval_status"] == 2, res
    finally:
        if os.path.exists(cache_path):
            os.unlink(cache_path)


def test_auth_failure():
    """Auth/fetch failure -> ok=False, error is clean string."""
    def mock_fetch(url, bearer, timeout=15):
        return 401, {"error": {"message": "Invalid API key"}}, "HTTP 401"

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
        cache_path = tf.name
    try:
        # Provide a key so the path actually reaches the fetch
        res = minimax_quota.quota(cache_path=cache_path, force=True,
                                  _fetcher=mock_fetch)
        assert res["ok"] is False, res
        assert res["is_exhausted"] is False, res
        assert res["error"] is not None
        assert isinstance(res["error"], str)
        assert len(res["error"]) > 0
        assert "traceback" not in res["error"].lower()
        assert "error" not in res["error"].lower() or "HTTP 401" in res["error"]
    finally:
        if os.path.exists(cache_path):
            os.unlink(cache_path)


def test_missing_key():
    """No API key in env or ~/.hermes/.env -> ok=False, clean error."""
    # Use a temp cache so no stale cache can sneak through
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
        cache_path = tf.name
    # Temporarily move ~/.hermes/.env aside if it exists
    old_key = os.environ.pop("MINIMAX_API_KEY", None)
    env_file = Path.home() / ".hermes" / ".env"
    env_backup = None
    env_moved = False
    try:
        if env_file.exists():
            env_backup = env_file.with_suffix(".env.bak")
            env_file.rename(env_backup)
            env_moved = True
        # force=True to skip cache; no key available; no _fetcher so it tries real fetch
        res = minimax_quota.quota(cache_path=cache_path, force=True)
        assert res["ok"] is False, res
        assert res["is_exhausted"] is False
        assert res["error"] is not None
        assert isinstance(res["error"], str)
        assert "MINIMAX_API_KEY" in res["error"], res["error"]
    finally:
        if old_key is not None:
            os.environ["MINIMAX_API_KEY"] = old_key
        if env_backup is not None and env_backup.exists():
            env_backup.rename(env_file)
        if os.path.exists(cache_path):
            os.unlink(cache_path)


def test_cache_ttl():
    """Second call within 300s TTL is cached=True without second fetch."""
    fetch_count = [0]

    def mock_fetch(url, bearer, timeout=15):
        fetch_count[0] += 1
        return 200, {
            "model_remains": [
                {
                    "model_name": "general",
                    "current_interval_remaining_percent": 60.0,
                    "current_interval_status": 1,
                    "current_weekly_remaining_percent": 65.0,
                    "current_weekly_status": 1,
                    "weekly_remains_time": 10800000,
                }
            ]
        }, None

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
        cache_path = tf.name
    try:
        r1 = minimax_quota.quota(cache_path=cache_path, force=True,
                                 _fetcher=mock_fetch)
        assert r1["cached"] is False
        assert fetch_count[0] == 1

        r2 = minimax_quota.quota(cache_path=cache_path, force=False,
                                 _fetcher=mock_fetch)
        assert r2["cached"] is True
        assert fetch_count[0] == 1, f"Expected 1 fetch, got {fetch_count[0]}"
        assert r2["weekly_remaining_percent"] == 65.0, r2
    finally:
        if os.path.exists(cache_path):
            os.unlink(cache_path)


def test_cache_no_key_leak():
    """Cache file must not contain the API key."""
    secret_key = "mx-abc123secret456"

    def mock_fetch(url, bearer, timeout=15):
        return 200, {
            "model_remains": [
                {
                    "model_name": "general",
                    "current_interval_remaining_percent": 50.0,
                    "current_interval_status": 1,
                    "current_weekly_remaining_percent": 50.0,
                    "current_weekly_status": 1,
                    "weekly_remains_time": 3600000,
                }
            ]
        }, None

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
        cache_path = tf.name

    old_key = os.environ.pop("MINIMAX_API_KEY", None)
    try:
        os.environ["MINIMAX_API_KEY"] = secret_key

        minimax_quota.quota(cache_path=cache_path, force=True,
                            _fetcher=mock_fetch)

        content = pathlib.Path(cache_path).read_text(encoding="utf-8")
        assert secret_key not in content, "Secret key leaked into cache file!"
        assert "mx-" not in content, "mx- prefix found in cache file!"
    finally:
        if os.path.exists(cache_path):
            os.unlink(cache_path)
        if old_key is not None:
            os.environ["MINIMAX_API_KEY"] = old_key


def test_fetch_error():
    """Network error -> ok=False, clean error message."""
    def mock_fetch(url, bearer, timeout=15):
        return 0, None, "ConnectionRefusedError: [Errno 61] Connection refused"

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
        cache_path = tf.name
    try:
        res = minimax_quota.quota(cache_path=cache_path, force=True,
                                  _fetcher=mock_fetch)
        assert res["ok"] is False, res
        assert res["is_exhausted"] is False
        assert res["error"] is not None
        assert isinstance(res["error"], str)
    finally:
        if os.path.exists(cache_path):
            os.unlink(cache_path)


def test_low_remaining_exhausted():
    """weekly_remaining_percent <= 5 -> is_exhausted=True."""
    def mock_fetch(url, bearer, timeout=15):
        assert url == "https://api.minimax.io/v1/token_plan/remains"
        return 200, {
            "model_remains": [
                {
                    "model_name": "general",
                    "current_interval_remaining_percent": 10.0,
                    "current_interval_status": 1,
                    "current_weekly_remaining_percent": 3.5,
                    "current_weekly_status": 1,
                    "weekly_remains_time": 86400000,
                }
            ]
        }, None

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
        cache_path = tf.name
    try:
        res = minimax_quota.quota(cache_path=cache_path, force=True,
                                  _fetcher=mock_fetch)
        assert res["ok"] is True, res
        assert res["is_exhausted"] is True, res
        assert res["weekly_remaining_percent"] == 3.5, res
    finally:
        if os.path.exists(cache_path):
            os.unlink(cache_path)


if __name__ == "__main__":
    fails += t("normal active response -> ok, not exhausted", test_normal_active_response)
    fails += t("weekly exhausted (status 2, 0%)", test_weekly_exhausted)
    fails += t("interval exhausted (status 2)", test_interval_exhausted)
    fails += t("auth failure -> ok=False, clean error", test_auth_failure)
    fails += t("missing key -> ok=False, clean error", test_missing_key)
    fails += t("cache TTL -> second call cached, no second fetch", test_cache_ttl)
    fails += t("no API key leaked into cache file", test_cache_no_key_leak)
    fails += t("network error -> ok=False, clean error", test_fetch_error)
    fails += t("weekly <= 5% remaining -> is_exhausted=True", test_low_remaining_exhausted)

    print("FAILURES:", fails)
    sys.exit(1 if fails else 0)
