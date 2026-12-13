#!/usr/bin/env python3
"""One capacity planner, and every path that loads a model reads it.

**From the author, 2026-12-13, after he picked Qwen3.6 and watched it load
beside Qwen4:**

> *"TiinyAnt has Qwen4 loaded. I choose Qwen3.6 and UA loaded it, but
> did not unload Qwen4 - leading to a situation where NPU RAM is at 95%
> before KVcache. I think that's a bug."*

He is right, and the bug is not in the arithmetic — it is that **the
load paths do not use the arithmetic at all**. `mesh.py` has carried a
declared headroom floor and a comment naming two 35B models as the case
that must be refused, and `borrow()` loaded anyway.

**What the floor is for.** The NPU pool holds the **weights** AND the
**prompt cache** AND the **KV session cache** for every resident model.
A pool whose weights nearly fill it has nowhere to put its caches, and
the result is **slowness with no error message** — the appliance keeps
reporting `status: ready` and serving requests while it latches
`pcie_hdma_timeout`. So the question is not "does the model fit" but
"does it fit AND leave room for the caches".

**Measured pairings on this fleet** (two 35B models is the bad one):

| pairing | verdict |
|---|---|
| two small models, 40% free | good — room for both caches |
| one 35B + a 4B embedding model | good — the small model leaves headroom |
| one 35B + a 20-30B model | bad — the larger context evicts the co-resident's KV cache |
| two 35B models | bad — weights alone reach ~95%, and 95% is not *greater than* 95% |

**Why this is a module and not a helper.** Four paths load a model:
`borrow()` (a request needs it), `lifecycle("start")` (an operator asked
for it), `restore()` (a reboot left the box cold), and the doctor (which
reports the verdict). Four paths with four copies of the arithmetic is
four paths that disagree — and the disagreement is invisible until a box
quietly times out. So the arithmetic lives here, takes every fact as an
argument, and **performs no I/O at all**: that is what makes it testable
without an appliance, and it is what lets the planner be called from a
test with facts invented on the spot.

**The rule this module states, in one sentence:** never create a
resident set whose declared weights leave less than the headroom free,
and never evict a model that has work in flight or belongs to another
agent.
"""

from __future__ import annotations

from dataclasses import dataclass, field


#: The floor, when the target does not declare its own. Percent of the
#: NPU pool that must stay free for the caches.
DEFAULT_HEADROOM_PCT = 20.0


@dataclass
class CapacityPlan:
    """What a load would do to a target's resident set."""

    target: str
    wanted: list[str] = field(default_factory=list)
    resident: list[str] = field(default_factory=list)

    #: The declared weights of the set AFTER the operation.
    weights_pct: float = 0.0
    #: The declared weights as they are NOW, before any eviction. This is
    #: the arithmetic that refuses: "48 + 47 + 20 = 115" is the sentence
    #: an operator needs, and after the planned evictions it reads 67 and
    #: says nothing about why anything had to stop.
    weights_before_pct: float = 0.0
    needed_before_pct: float = 0.0
    headroom_pct: float = DEFAULT_HEADROOM_PCT
    needed_pct: float = 0.0
    #: Percent of the pool left free for the caches once the weights are
    #: in place. Negative means the caches have nowhere to go.
    free_pct: float = 100.0

    #: Whether the operation can go ahead **after the planned evictions**.
    #: A plan that needs one model to stop is a plan that can go ahead -
    #: ``evict`` says what has to give way first. ``can_proceed`` is False
    #: only when nothing left can be released, which is a REFUSAL.
    #:
    #: The name is not ``fits``, because ``fits`` reads as "it fits as it
    #: stands" in exactly the case where something has to stop. Pax
    #: reviewed this field and asked for the operational answer and the
    #: arithmetic fact to be two names.
    can_proceed: bool = True
    #: Whether it fits with **no eviction at all** - the arithmetic as it
    #: stands NOW. This is the "fits as-is" fact, and it is the one that
    #: says "something has to stop".
    fits_without_eviction: bool = True
    #: The models that must stop, in the order they should stop.
    evict: list[str] = field(default_factory=list)
    #: The models that CANNOT stop, and why. A non-empty list with
    #: ``fits`` false is a refusal, not a plan.
    blocked: list[dict] = field(default_factory=list)
    reason: str = ""

    def as_dict(self) -> dict:
        return {
            "target": self.target,
            "wanted": list(self.wanted),
            "resident": list(self.resident),
            "weights_pct": round(self.weights_pct, 1),
            "weights_before_pct": round(self.weights_before_pct, 1),
            "needed_before_pct": round(self.needed_before_pct, 1),
            "headroom_pct": round(self.headroom_pct, 1),
            "needed_pct": round(self.needed_pct, 1),
            "free_pct": round(self.free_pct, 1),
            "can_proceed": self.can_proceed,
            "fits_without_eviction": self.fits_without_eviction,
            "evict": list(self.evict),
            "blocked": list(self.blocked),
            "reason": self.reason,
        }


def _weight(rows: dict, model_id: str) -> float:
    """The declared weight of one model, as a percent of the pool.

    The appliance reports `npu_usage` as a percent of the total. A row
    with no figure contributes nothing, which is the safe direction: the
    planner under-counts rather than refusing a load it cannot size.
    """
    row = (rows.get(model_id) or {})
    try:
        return float(row.get("npu_usage") or 0)
    except (TypeError, ValueError):
        return 0.0


def plan(target: str,
         wanted,
         rows: dict,
         keep=(),
         active=(),
         reserved=(),
         headroom_pct: float = DEFAULT_HEADROOM_PCT) -> CapacityPlan:
    """Plan the resident set for a load. **Pure** — every fact is an argument.

    :param target: the appliance's id, for the report.
    :param wanted: the model ids the operation wants resident.
    :param rows: the appliance's catalogue rows, keyed by model id.
        Each row may carry ``npu_usage`` (percent of the pool) and
        ``status`` (``running`` for a resident model).
    :param keep: the target's ``keep_resident`` list. A keep-resident
        model is the **baseline to restore when idle**, not an absolute
        pin — so it is evicted only when nothing else can make room.
    :param active: model ids with work in flight on the appliance. These
        are NEVER evicted: an appliance-internal task (a vault summary)
        is nobody's child and does not belong to us at all.
    :param reserved: model ids another agent holds. Never evicted, and
        never overridden.
    :param headroom_pct: the floor to leave for the caches.
    """
    keep = set(keep or ())
    active = set(active or ())
    reserved = set(reserved or ())
    rows = rows or {}
    wanted = [str(m) for m in (wanted or [])]

    resident = sorted(mid for mid, row in rows.items()
                      if str(row.get("status") or "").lower() == "running")

    def total(models) -> float:
        return sum(_weight(rows, m) for m in models)

    # The set we are aiming for: what is resident now, plus what we want.
    desired = list(dict.fromkeys(list(resident) + wanted))
    weights = total(desired)
    needed = weights + float(headroom_pct or 0.0)

    result = CapacityPlan(target=target, wanted=wanted, resident=resident,
                          weights_pct=weights, headroom_pct=float(headroom_pct or 0.0),
                          needed_pct=needed, free_pct=100.0 - needed,
                          can_proceed=True, fits_without_eviction=True,
                          weights_before_pct=weights, needed_before_pct=needed)

    # The arithmetic as it stands NOW: does it fit with nothing stopping?
    # This is the fact that says "something has to stop", and it is kept
    # apart from `can_proceed`, which is the operational answer.
    result.fits_without_eviction = needed <= 100.0

    if result.fits_without_eviction:
        result.reason = ("the weights are %.0f%% of the NPU and the caches need "
                         "%.0f%% more, so it fits" % (weights, headroom_pct))
        return result

    # It does not fit. Find what must stop.
    #
    # Order: NOT keep-resident first, then keep-resident. And within each
    # group, the heaviest first - one big model stopping disturbs one
    # model, three small ones disturb three, and "only enough models to
    # meet the headroom" means as few as possible.
    def order(mid):
        return (1 if mid in keep else 0, -_weight(rows, mid))

    candidates = [m for m in resident if m not in wanted]
    evictable = []
    for mid in sorted(candidates, key=order):
        if mid in active:
            result.blocked.append({
                "model": mid,
                "why": "it has work in flight on the appliance",
            })
            continue
        if mid in reserved:
            result.blocked.append({
                "model": mid,
                "why": "another agent holds it",
            })
            continue
        evictable.append(mid)

    remaining = list(desired)
    for mid in evictable:
        if sum(_weight(rows, m) for m in remaining) + float(headroom_pct or 0.0) <= 100.0:
            break
        remaining = [m for m in remaining if m != mid]
        result.evict.append(mid)

    weights = total(remaining)
    needed = weights + float(headroom_pct or 0.0)
    result.weights_pct = weights
    result.needed_pct = needed
    result.free_pct = 100.0 - needed
    result.can_proceed = needed <= 100.0

    if result.can_proceed:
        result.reason = (
            "the weights are %.0f%% of the NPU and the caches need %.0f%% "
            "more, so it fits once %s stops"
            % (weights, headroom_pct, ", ".join(result.evict) or "nothing"))
        return result

    # Still does not fit, and nothing more can stop.
    for mid in resident:
        if mid in wanted or mid in result.evict:
            continue
        if mid in active:
            result.blocked.append({"model": mid, "why": "it has work in flight"})
        elif mid in reserved:
            result.blocked.append({"model": mid, "why": "another agent holds it"})
        else:
            result.blocked.append({"model": mid, "why": "it could not be released"})
    result.reason = (
        "the weights are %.0f%% of the NPU and the caches need %.0f%% more, "
        "so it does not fit" % (result.weights_before_pct, headroom_pct))
    return result
