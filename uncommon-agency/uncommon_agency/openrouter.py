#!/usr/bin/env python3
"""OpenRouter target support and account credits client for Uncommon Agency.

Standard library only.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from . import config_paths  # noqa: E402

DEFAULT_CACHE = config_paths.path(".openrouter_credits.json")
CACHE_TTL = 300  # seconds - the dashboard polls this, so a day-old balance is a broken balance

CREDITS_URL = "https://openrouter.ai/api/v1/credits"
KEY_URL = "https://openrouter.ai/api/v1/key"

def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()

def _read_env_keys() -> tuple[str, list[str]]:
    """Return (management_key, list_of_api_keys) from env, ~/.hermes/.env, or ~/.hermes/auth.json."""
    mgmt = os.environ.get("OPENROUTER_MANAGEMENT_KEY", "").strip()
    api_candidates: list[str] = []

    env_api = os.environ.get("OPENROUTER_API_KEY", "").strip() or os.environ.get("OPENROUTER_KEY", "").strip()
    if env_api:
        api_candidates.append(env_api)

    env_file = Path.home() / ".hermes" / ".env"
    if env_file.exists():
        try:
            for line in env_file.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if k == "OPENROUTER_MANAGEMENT_KEY" and not mgmt:
                    mgmt = v
                elif k in ("OPENROUTER_API_KEY", "OPENROUTER_KEY"):
                    if v and v not in api_candidates:
                        api_candidates.append(v)
        except OSError:
            pass

    auth_file = Path.home() / ".hermes" / "auth.json"
    if auth_file.exists():
        try:
            auth_data = json.loads(auth_file.read_text(encoding="utf-8"))
            for item in auth_data.get("credential_pool", {}).get("openrouter", []):
                tok = (item.get("access_token") or item.get("api_key") or "").strip()
                if tok and tok not in api_candidates:
                    api_candidates.append(tok)
        except Exception:
            pass

    return mgmt, api_candidates

def _ssl_context():
    try:
        from . import mesh as M
        return M._ssl_context()
    except Exception:
        import ssl
        return ssl.create_default_context()

def _http_get(url: str, bearer: str, timeout: int = 15) -> tuple[int, dict | None, str | None]:
    """Internal HTTP GET helper. Returns (status_code, json_dict, error_msg)."""
    headers = {
        "Authorization": f"Bearer {bearer}",
        "User-Agent": "AgencyCommons/1.0",
    }
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        ctx = _ssl_context()
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            status = resp.status
            raw = resp.read()
            data = json.loads(raw.decode("utf-8", "replace"))
            return status, data, None
    except urllib.error.HTTPError as e:
        status = e.code
        raw = e.read()
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            data = None
        return status, data, f"HTTP {status}"
    except Exception as e:
        return 0, None, f"{type(e).__name__}: {e}"

def _read_cache(cache_file: Path, max_age: float | None = CACHE_TTL) -> dict | None:
    """The cached reading, if there is one.

    max_age=None means "any age" - the safety net for when the background
    refresh has not run yet and the caller must not wait on the network.
    """
    if not cache_file.exists():
        return None
    try:
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        cached_at = data.get("_cached_at", 0)
        if max_age is None or time.time() - cached_at < max_age:
            out = dict(data)
            out.pop("_cached_at", None)
            out["cached"] = True
            return out
    except Exception:
        pass
    return None

def _write_cache(cache_file: Path, payload: dict) -> None:
    try:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        to_store = dict(payload)
        to_store["_cached_at"] = time.time()
        to_store["cached"] = False

        # Atomic replace via temp file
        with tempfile.NamedTemporaryFile("w", dir=str(cache_file.parent), delete=False, encoding="utf-8") as tf:
            json.dump(to_store, tf, indent=2)
            tmp_path = tf.name
        os.replace(tmp_path, str(cache_file))
    except Exception:
        pass

def _num(value):
    """A float, or None. OpenRouter sends null for "not set"."""
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None

def _account_credits(fetch, bearers) -> tuple[dict | None, bool]:
    """The account-wide credit balance.

    /api/v1/credits answers for a management key and, on the current
    OpenRouter API, for an ordinary API key on the same account. What it
    reports is the money left in the account - credits bought minus
    credits used - which is the number the dashboard leads with. It is a
    different number from a key's daily budget, and mixing the two is
    what makes a balance card lie.

    Returns (balance_or_None, reached_openrouter).
    """
    reached = False
    for bearer in bearers:
        if not bearer:
            continue
        try:
            status, data, err = fetch(CREDITS_URL, bearer)
        except Exception:
            continue
        if status:
            reached = True
        if status != 200 or not isinstance(data, dict):
            continue
        d = data.get("data")
        if not isinstance(d, dict):
            continue
        total_credits = _num(d.get("total_credits"))
        if total_credits is None:
            continue
        total_usage = _num(d.get("total_usage"))
        if total_usage is None:
            total_usage = 0.0
        return {
            "total_credits": total_credits,
            "total_usage": total_usage,
            "balance": round(total_credits - total_usage, 4),
        }, True
    return None, reached

def _key_budget(fetch, api_keys) -> tuple[dict, bool]:
    """What one key is allowed to spend, and what it has spent.

    A key carries a daily budget (limit / limit_remaining) that resets on
    its own schedule. That is a rate limit, not a credit balance: it
    blocks requests even when the account still has money in it, so it
    is worth showing - as its own number.

    Returns (budget_or_empty, reached_openrouter).
    """
    out: dict = {
        "key_usage": None,
        "key_usage_daily": None,
        "key_limit": None,
        "key_limit_remaining": None,
        "key_resets_at": None,
    }
    reached = False
    for api_key in api_keys:
        if not api_key:
            continue
        try:
            status, data, err = fetch(KEY_URL, api_key)
        except Exception:
            continue
        if status:
            reached = True
        if status != 200 or not isinstance(data, dict):
            continue
        kd = data.get("data")
        if not isinstance(kd, dict):
            continue
        budget = kd.get("effective_budget")
        if not isinstance(budget, dict):
            budget = {}
        out["key_usage"] = _num(kd.get("usage"))
        out["key_usage_daily"] = _num(kd.get("usage_daily"))
        out["key_limit"] = _num(budget.get("limit_usd"))
        out["key_limit_remaining"] = _num(budget.get("remaining_usd"))
        out["key_resets_at"] = budget.get("resets_at")
        if out["key_usage_daily"] is None:
            out["key_usage_daily"] = _num(budget.get("spend_usd"))
        if out["key_limit"] is None:
            out["key_limit"] = _num(kd.get("limit"))
        if out["key_limit_remaining"] is None:
            out["key_limit_remaining"] = _num(kd.get("limit_remaining"))
        if out["key_resets_at"] is None:
            for b in kd.get("budgets") or []:
                if isinstance(b, dict) and b.get("resets_at"):
                    out["key_resets_at"] = b.get("resets_at")
                    break
        break
    return out, reached

def credits(cache_path: str | Path | None = None, force: bool = False,
            _fetcher=None) -> dict:
    """The OpenRouter credit balance and the per-key daily budget.

    Two different numbers, deliberately kept apart:

      balance        - money left in the account (credits bought minus
                      credits used). The headline.
      key_limit_*   - the daily budget on one API key, which resets on a
                      schedule and blocks requests on its own.

    A poll that finds a cached answer uses it; force=True always asks
    OpenRouter again.
    """
    cache_file = Path(cache_path) if cache_path else Path(os.environ.get("OPENROUTER_CREDITS_CACHE", str(DEFAULT_CACHE)))

    if not force:
        cached = _read_cache(cache_file)
        if cached is not None:
            return cached
        # A reading exists but is past its TTL. The background refresh is
        # what brings it up to date; this path must not block on the
        # network, because it runs inside the dashboard snapshot.
        stale = _read_cache(cache_file, max_age=None)
        if stale is not None:
            stale["stale"] = True
            return stale

    fetch = _fetcher or _http_get
    mgmt_key, api_keys = _read_env_keys()
    bearers = ([mgmt_key] if mgmt_key else []) + list(api_keys)

    account, reached_a = _account_credits(fetch, bearers)
    budget, reached_k = _key_budget(fetch, api_keys)

    if account is None and budget.get("key_usage") is None and budget.get("key_limit") is None:
        # Nothing readable came back.
        if not bearers:
            error_msg = "No OpenRouter keys configured"
        elif reached_a or reached_k:
            error_msg = "OpenRouter authentication failed or API unreachable"
        else:
            error_msg = "Could not reach OpenRouter"
        return {
            "ok": False,
            "scope": None,
            "balance": None,
            "total_credits": None,
            "total_usage": None,
            "limit_remaining": None,
            "key_usage": None,
            "key_usage_daily": None,
            "key_limit": None,
            "key_limit_remaining": None,
            "key_resets_at": None,
            "fetched_at": _iso_now(),
            "cached": False,
            "error": error_msg,
            "needs": "management_key",
        }

    result = {
        "ok": True,
        "scope": "account" if account else "key",
        "balance": account["balance"] if account else budget.get("key_limit_remaining"),
        "total_credits": account["total_credits"] if account else None,
        "total_usage": account["total_usage"] if account else None,
        "limit_remaining": budget.get("key_limit_remaining"),
        "fetched_at": _iso_now(),
        "cached": False,
        "error": None,
        "needs": None if account else "management_key",
    }
    result.update(budget)
    _write_cache(cache_file, result)
    return result
