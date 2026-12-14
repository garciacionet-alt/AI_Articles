"""Tests for the author's keep_resident modes: convenience, strict, or none.

Required semantics:
1. Convenience: resident for fast access, but may be evicted when capacity is
   needed (e.g. for a failover or larger job), provided it is not active or reserved.
2. Strict: cannot be evicted without explicit user consent. Normal agent chat,
   intent placement, or lifecycle evict cannot evict it.
3. None: no keep-resident model; any unreserved inactive resident model may be evicted.
4. Migration: existing lists without an explicit mode default to convenience;
   empty lists default to none. Never silently default to strict.
"""
import json
from pathlib import Path
import pytest

import capacity
import mesh as M


def _target(target_id="tiiny-a", models=None, mode=""):
    return M.Target(
        id=target_id,
        kind="tiiny",
        base_url="http://198.51.100.198/v1",
        admin_url="http://198.51.100.198",
        keep_resident=models if models is not None else ["Qwen/Qwen4-35B-A3B"],
        keep_resident_mode=mode,
    )


def test_migration_defaults():
    # Existing list without explicit mode -> convenience
    t1 = _target(models=["Qwen/Qwen4-35B-A3B"], mode="")
    assert t1.effective_keep_resident_mode == "convenience"

    # Empty list without explicit mode -> none
    t2 = _target(models=[], mode="")
    assert t2.effective_keep_resident_mode == "none"

    # Explicit modes preserved
    t3 = _target(models=["Qwen/Qwen4-35B-A3B"], mode="strict")
    assert t3.effective_keep_resident_mode == "strict"

    t4 = _target(models=["Qwen/Qwen4-35B-A3B"], mode="convenience")
    assert t4.effective_keep_resident_mode == "convenience"

    t5 = _target(models=[], mode="none")
    assert t5.effective_keep_resident_mode == "none"


def test_convenience_mode_allows_eviction_for_capacity():
    rows = {
        "Qwen/Qwen4-35B-A3B": {"npu_usage": 48, "status": "running"},
        "endless-frontier/BigBang-v1-Turbo": {"npu_usage": 54, "status": "downloaded"},
    }
    # Qwen4 is in keep (convenience)
    p = capacity.plan(
        target="tiiny-a",
        wanted=["endless-frontier/BigBang-v1-Turbo"],
        rows=rows,
        keep=["Qwen/Qwen4-35B-A3B"],
        strict_keep=[],
        headroom_pct=20.0,
    )
    assert p.can_proceed is True
    assert p.evict == ["Qwen/Qwen4-35B-A3B"]
    assert not p.blocked


def test_strict_mode_blocks_eviction_without_consent():
    rows = {
        "Qwen/Qwen4-35B-A3B": {"npu_usage": 48, "status": "running"},
        "endless-frontier/BigBang-v1-Turbo": {"npu_usage": 54, "status": "downloaded"},
    }
    # Qwen4 is in strict_keep
    p = capacity.plan(
        target="tiiny-a",
        wanted=["endless-frontier/BigBang-v1-Turbo"],
        rows=rows,
        keep=["Qwen/Qwen4-35B-A3B"],
        strict_keep=["Qwen/Qwen4-35B-A3B"],
        headroom_pct=20.0,
    )
    assert p.can_proceed is False
    assert not p.evict
    assert len(p.blocked) == 1
    assert p.blocked[0]["reason"] == capacity.BLOCK_STRICT_KEEP
    assert p.blocked[0]["model"] == "Qwen/Qwen4-35B-A3B"


def test_none_mode_allows_evicting_resident_models_freely():
    rows = {
        "Qwen/Qwen4-35B-A3B": {"npu_usage": 48, "status": "running"},
        "endless-frontier/BigBang-v1-Turbo": {"npu_usage": 54, "status": "downloaded"},
    }
    p = capacity.plan(
        target="tiiny-a",
        wanted=["endless-frontier/BigBang-v1-Turbo"],
        rows=rows,
        keep=[],
        strict_keep=[],
        headroom_pct=20.0,
    )
    assert p.can_proceed is True
    assert p.evict == ["Qwen/Qwen4-35B-A3B"]


def test_set_keep_resident_persists_mode(tmp_path):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({
        "targets": {
            "tiiny-a": {
                "kind": "tiiny",
                "base_url": "http://198.51.100.198/v1",
                "admin_url": "http://198.51.100.198",
                "keep_resident": ["Qwen/Qwen4-35B-A3B"],
            }
        }
    }))
    m = M.Mesh.load(str(p))

    # Setting mode to strict
    res = m.set_keep_resident("tiiny-a", ["Qwen/Qwen4-35B-A3B"], mode="strict")
    assert res.get("ok") is True
    t = m.by_id["tiiny-a"]
    assert t.keep_resident_mode == "strict"
    assert t.effective_keep_resident_mode == "strict"

    saved = json.loads(p.read_text())
    assert saved["targets"]["tiiny-a"]["keep_resident_mode"] == "strict"

    # Setting mode to none clears models
    res2 = m.set_keep_resident("tiiny-a", ["Qwen/Qwen4-35B-A3B"], mode="none")
    assert res2.get("ok") is True
    t2 = m.by_id["tiiny-a"]
    assert t2.keep_resident == []
    assert t2.effective_keep_resident_mode == "none"

    # Invalid mode rejected
    res3 = m.set_keep_resident("tiiny-a", ["Qwen/Qwen4-35B-A3B"], mode="invalid_mode")
    assert res3.get("ok") is False
    assert "mode must be one of" in res3["error"]


def test_keep_resident_state_includes_mode(tmp_path):
    p = tmp_path / "config.json"
    p.write_text(json.dumps({
        "targets": {
            "tiiny-a": {
                "kind": "tiiny",
                "base_url": "http://198.51.100.198/v1",
                "admin_url": "http://198.51.100.198",
                "keep_resident": ["Qwen/Qwen4-35B-A3B"],
                "keep_resident_mode": "strict",
            }
        }
    }))
    m = M.Mesh.load(str(p))
    state = m.keep_resident_state()
    assert state["targets"]["tiiny-a"]["mode"] == "strict"
    assert state["targets"]["tiiny-a"]["models"] == ["Qwen/Qwen4-35B-A3B"]
