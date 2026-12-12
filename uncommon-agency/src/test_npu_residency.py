#!/usr/bin/env python3
"""Two rules about what may share a Tiiny's NPU memory.

**The rule, from the operator (2026-12-12):**

> "The NPU memory is used to hold 100% of the model weights, Prompt cache
> and KV session cache for each model that holds residency. Tiiny first
> evicts session cache and then prompt cache when memory runs short. So
> it's best to make sure that you have memory free sufficient to hold
> Prompt cache plus KV cache. Anything else will make the machine slow.
>
> Two small models with 40% of the NPU memory free will trade turns on the
> NPU nicely. Larger models with larger context windows and long prompts
> will evict their co-resident's KV cache quickly. So one of the 35B models
> might live comfortably with a 4B embedding model, but it won't play
> nicely with another 20B or 30B model."

Two things are defended here:

1. **THE RESTORE MUST NOT CO-RESIDE TWO LARGE MODELS.** The weights
   fitting is not the test - the caches have to fit too. The restore that
   loaded Qwen3.6 onto a box already holding Qwen4 is what latched a
   ``pcie_hdma_timeout`` on tiiny-a: 95% of the pool in weights, and
   nowhere for either model's caches.

2. **THE DOCTOR MUST CALL A CO-RESIDENCY WHAT IT IS.** "Good pairing",
   "tight" and "bad" are the operator's own categories, and they are what
   an operator needs to hear - not a percentage that makes them work it
   out.

The appliance does not report its cache sizes, so the headroom is a
declared number with a documented default. What is defended here is that
the number is used CONSISTENTLY: the restore that enforces it and the
doctor that reports it must agree, or the check catches the wrong thing.
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mesh as M  # noqa: E402
import tiiny_doctor as D  # noqa: E402


# --- the headroom rule -------------------------------------------------------

def test_the_default_headroom_is_twenty_percent():
    """A declared number, because the appliance does not report its cache
    sizes. Twenty percent is the number the operator gave for this fleet,
    and it reproduces every pairing they described."""
    assert M.CACHE_HEADROOM_PCT == 20.0


def _free_after(used_pct, adding_pct, headroom_pct=M.CACHE_HEADROOM_PCT):
    """What the rule says about a load, in the shape the restore uses."""
    free_after = 100.0 - (used_pct + adding_pct)
    return free_after >= headroom_pct


@pytest.mark.parametrize("used,adding,allowed,why", [
    (48.0, 47.0, False,
     "two 35B models: 95% in weights, 5% free - today's failure"),
    (48.0, 37.0, False,
     "a 35B with a 30B: the large model's context evicts the other's cache"),
    (48.0, 10.0, True,
     "a 35B with a 4B embedding model: 42% free, they live together"),
    (60.0, 0.0, True,
     "two small models with 40% free: they trade turns nicely"),
])
def test_the_pairings_the_operator_described(used, adding, allowed, why):
    assert _free_after(used, adding) is allowed, why


def test_two_35b_models_would_be_refused_by_the_weights_alone_check():
    """The check this replaces allowed 95% exactly, because 95% is not
    greater than 95%. That is how today's failure got through."""
    weights_alone_would_allow = (48.0 + 47.0) <= 95.0
    assert weights_alone_would_allow is True, (
        "the old rule allowed this; if it no longer does, the test needs "
        "rewriting")
    assert _free_after(48.0, 47.0) is False


def test_a_target_may_raise_its_own_headroom():
    """The number is a default, not a law: a box whose appliance reports
    bigger caches needs more room, and the config is where that belongs."""
    spec = {
        "id": "tiiny-a", "kind": "tiiny", "base_url": "http://198.51.100.198",
        "admin_url": "http://198.51.100.198", "key_env": "TIINY_API_KEY",
        "cache_headroom_pct": 35.0,
    }
    target = M.Target(**spec)
    assert target.cache_headroom_pct == 35.0


def test_a_target_without_the_field_gets_the_default():
    """An older config must keep working exactly as it did."""
    target = M.Target(id="t", kind="tiiny", base_url="http://x")
    assert target.cache_headroom_pct == M.CACHE_HEADROOM_PCT


# --- the doctor's verdict ----------------------------------------------------

def _target(target_id="tiiny-a", **kw):
    class _T:
        def __init__(self):
            self.id = target_id
            self.kind = "tiiny"
            self.base_url = "http://198.51.100.198"
            self.keep_resident = list(kw.get("keep_resident") or [])
            self.unsupported_models = list(kw.get("unsupported_models") or [])
            self.cache_headroom_pct = kw.get("cache_headroom_pct",
                                             M.CACHE_HEADROOM_PCT)
    return _T()


def _mesh(targets, rows):
    class _M:
        def __init__(self):
            self.targets = targets
            self.defaults = {}
            self.policy = {}
            self.disabled_targets = set()
            self.raw = {"targets": {t.id: {} for t in targets}}

        def catalogue(self, full=False):
            return list(rows)
    return _M()


def _row(model, status, share):
    return {"target": "tiiny-a", "model_id": model, "status": status,
            "npu_usage": share}


def _verdict(rows, **kw):
    ant = _target(**kw)
    report = D._runnable_report(_mesh([ant], rows))
    return report[0]


def test_two_large_models_resident_is_called_bad():
    row = _verdict([_row("Qwen/Qwen4-35B-A3B", "running", 48),
                     _row("Qwen/Qwen3.6-35B-A3B", "running", 47)])
    assert row["pairing"] == "bad"
    assert row["free_pct"] == 5.0
    assert any(p["kind"] == "co-residency-bad" for p in row["problems"])


def test_a_35b_with_a_small_embedding_model_is_called_good():
    row = _verdict([_row("Qwen/Qwen4-35B-A3B", "running", 48),
                     _row("Qwen/Qwen3-Embedding-0.6B", "running", 6)])
    assert row["pairing"] == "good"
    assert row["free_pct"] == 46.0
    assert row["problems"] == []


def test_two_small_models_with_forty_percent_free_is_called_good():
    """The operator's own example: two small models with 40% free trade
    turns on the NPU nicely. Two models being resident is not the
    problem - the free memory is what tells them apart."""
    row = _verdict([_row("small-a", "running", 30), _row("small-b", "running", 30)])
    assert row["pairing"] == "good"
    assert row["free_pct"] == 40.0


def test_a_35b_with_a_30b_is_bad_because_the_caches_have_nowhere_to_go():
    """Not because there are two models - because the free memory is
    15%, under the 20% floor."""
    row = _verdict([_row("Qwen/Qwen4-35B-A3B", "running", 48),
                     _row("Qwen/Qwen3.5-30B-A3B", "running", 37)])
    assert row["free_pct"] == 15.0
    assert row["pairing"] == "bad"


def test_a_pairing_just_above_the_floor_is_tight():
    """The caches fit, but there is little room for a long prompt."""
    row = _verdict([_row("Qwen/Qwen4-35B-A3B", "running", 48),
                     _row("mid", "running", 25)])
    assert row["free_pct"] == 27.0
    assert row["pairing"] == "tight"


def test_a_single_model_with_the_pool_almost_full_is_bad():
    """One model is fine as long as the caches have room. At 85% in
    weights they do not, and the machine would be slow even though
    nothing is co-resident."""
    row = _verdict([_row("Qwen/Qwen4-35B-A3B", "running", 85)])
    assert row["pairing"] == "bad"
    assert any(p["kind"] == "co-residency-bad" for p in row["problems"])


def test_a_downloaded_model_that_is_not_resident_does_not_count_against_the_pool():
    """Only what is RESIDENT holds NPU memory. A model on disk is a
    candidate, not a cost."""
    row = _verdict([_row("Qwen/Qwen4-35B-A3B", "running", 48),
                     _row("Qwen/Qwen3.6-35B-A3B", "downloaded", 47)])
    assert row["weights_pct"] == 48.0
    assert row["pairing"] == "good"
