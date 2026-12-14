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

**What the floor is for.** The NPU pool holds the **weights** plus the
**prompt cache** plus the **KV/session cache** for every resident model.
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

---

## The contract, and the seven fixes

Pax reviewed this module on 2026-12-13 and listed seven defects in the
arithmetic's **contract** — not in the arithmetic itself, but in what
the planner says when it does not know something. All seven are fixed
here, and the first two are the ones that change behaviour:

1. **An unknown weight is not zero.** A model whose weight the appliance
   does not report has an unknown footprint, and an unknown footprint is
   not a free one. The planner refuses to size a plan that contains one,
   and names it. It used to weigh 0.0, so an unsized model was free and
   nothing was ever refused on its account.
2. **A failed fact read fails the plan CLOSED.** If the catalogue, the
   occupant list or the reservation store cannot be read, the plan is a
   refusal. It used to return empty facts, which read as "nothing is
   resident, nothing is active" — the most permissive reading there is.
3. **The physical free percentage is carried alongside the arithmetic
   one.** `free_pct` is arithmetic: `100 - (weights + headroom)`. The
   appliance's own NPU status has the measured number, and they are
   different facts. Both are in the plan.
4. **A blocker appears once.** The same model could be listed twice.
5. **"Too big" is not "in the way".** A model heavier than the whole
   pool produces a refusal with nobody to blame, which is a different
   answer from "something is in the way" and has a different remedy.
6. **The reason is an enum, not a sentence.** `blocked[].reason` is one
   of `in_flight`, `held_by_another_agent`, `oversized`, `unsized`. The
   UI and the doctor switch on it; the human text sits beside it.
7. **Our own reservation does not block us.** A reservation names a box,
   so a box held by somebody else covers every model on it — but a box
   held by *us* is ours to use.
"""

from __future__ import annotations

from dataclasses import dataclass, field


#: The floor, when the target does not declare its own. Percent of the
#: NPU pool that must stay free for the caches.
DEFAULT_HEADROOM_PCT = 20.0

#: The reasons a model cannot be evicted. An enum, so the UI and the
#: doctor can switch on it and a sentence cannot drift.
BLOCK_IN_FLIGHT = "in_flight"
BLOCK_HELD = "held_by_another_agent"
BLOCK_OVERSIZED = "oversized"
BLOCK_UNSIZED = "unsized"
BLOCK_STRICT_KEEP = "strict_keep_resident"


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
    #: in place. ARITHMETIC, not measurement.
    free_pct: float = 100.0
    #: The MEASURED free percent, from the appliance's own NPU status.
    #: It is a different fact from `free_pct` and it is often the more
    #: surprising one, because the caches live outside the weights.
    physical_free_pct: float | None = None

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
    #: Whether the plan could be SIZED at all. False when a weight was
    #: unknown or a fact could not be read.
    sizing_complete: bool = True

    #: The models that must stop, in the order they should stop.
    evict: list[str] = field(default_factory=list)
    #: The models that CANNOT stop, and why. A non-empty list with
    #: ``can_proceed`` false is a refusal, not a plan.
    blocked: list[dict] = field(default_factory=list)
    #: The models whose weight the appliance does not report.
    unsized: list[str] = field(default_factory=list)
    #: The models that are heavier than the pool can hold, with the
    #: headroom in it. A different refusal from "something is in the way".
    oversized: list[str] = field(default_factory=list)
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
            "physical_free_pct": (None if self.physical_free_pct is None
                                  else round(self.physical_free_pct, 1)),
            "can_proceed": self.can_proceed,
            "fits_without_eviction": self.fits_without_eviction,
            "sizing_complete": self.sizing_complete,
            "evict": list(self.evict),
            "blocked": list(self.blocked),
            "unsized": list(self.unsized),
            "oversized": list(self.oversized),
            "reason": self.reason,
        }


def _weight(rows: dict, model_id: str) -> float | None:
    """The declared weight of one model, as a percent of the pool.

    **None means UNKNOWN, and unknown is not zero.** A model whose weight
    the appliance does not report has a footprint we cannot reason about,
    and treating it as free is how the pool ends up at 95% with nowhere
    to put the caches. So the planner refuses to size a plan that
    contains one, and names it.

    The appliance does report weights for models that are merely
    downloaded, so this is rare — but "rare" is not "never", and a rare
    failure that silently frees space is exactly the kind that gets
    discovered at 95%.
    """
    row = (rows.get(model_id) or {})
    value = row.get("npu_usage")
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def plan(target: str,
         wanted,
         rows: dict,
         keep=(),
         strict_keep=(),
         active=(),
         reserved=(),
         headroom_pct: float = DEFAULT_HEADROOM_PCT,
         facts_error: str = "",
         physical_free_pct: float | None = None) -> CapacityPlan:
    """Plan the resident set for a load. **Pure** — every fact is an argument.

    :param target: the appliance's id, for the report.
    :param wanted: the model ids the operation wants resident.
    :param rows: the appliance's catalogue rows, keyed by model id.
        Each row may carry ``npu_usage`` (percent of the pool) and
        ``status`` (``running`` for a resident model).
    :param keep: the target's ``keep_resident`` list. A keep-resident
        model is the **baseline to restore when idle**, not an absolute
        pin — so it is evicted only when nothing else can make room.
    :param strict_keep: models configured as Strict Keep Resident.
        These are NEVER evicted without explicit user consent.
    :param active: model ids with work in flight on the appliance. These
        are NEVER evicted: an appliance-internal task (a vault summary)
        is nobody's child and does not belong to us at all.
    :param reserved: model ids another agent holds. Never evicted, and
        never overridden.
    :param headroom_pct: the floor to leave for the caches.
    :param facts_error: non-empty when a fact could NOT be read. The
        plan then REFUSES. A fact that could not be read is not the same
        as a fact that says "nothing is there", and reading it as
        "nothing is there" is the most permissive reading there is.
    :param physical_free_pct: the MEASURED free percent from the
        appliance, carried alongside the arithmetic one.
    """
    keep = set(keep or ())
    strict_keep = set(strict_keep or ())
    active = set(active or ())
    reserved = set(reserved or ())
    rows = rows or {}
    wanted = [str(m) for m in (wanted or [])]

    resident = sorted(mid for mid, row in rows.items()
                      if str(row.get("status") or "").lower() == "running")

    def total(models):
        """The weights of a set, or None if any of them is unknown."""
        running_total = 0.0
        for m in models:
            w = _weight(rows, m)
            if w is None:
                return None
            running_total += w
        return running_total

    result = CapacityPlan(target=target, wanted=wanted, resident=resident,
                          headroom_pct=float(headroom_pct or 0.0),
                          physical_free_pct=physical_free_pct)

    # --- a fact we could not read is a refusal, not an empty room -------
    if facts_error:
        result.can_proceed = False
        result.sizing_complete = False
        result.reason = ("the appliance state could not be read (%s), so the "
                         "plan is refused rather than guessed" % facts_error)
        return result

    # The set we are aiming for: what is resident now, plus what we want.
    desired = list(dict.fromkeys(list(resident) + wanted))

    # --- unsized models: the plan cannot be sized ------------------------
    unsized = [m for m in desired if _weight(rows, m) is None]
    if unsized:
        result.unsized = unsized
        result.can_proceed = False
        result.sizing_complete = False
        result.blocked.append({
            "model": unsized[0],
            "reason": BLOCK_UNSIZED,
            "detail": "the appliance does not report its weight, so it "
                      "cannot be sized",
        })
        result.reason = ("the weight of %s is not known, so the pool cannot "
                         "be sized" % (", ".join(unsized[:3])))
        return result

    # --- oversized: too big for the pool, with the headroom in it --------
    for m in wanted:
        w = _weight(rows, m)
        if w is not None and w + float(headroom_pct or 0.0) > 100.0:
            result.oversized.append(m)
    if result.oversized:
        result.can_proceed = False
        for m in result.oversized:
            result.blocked.append({
                "model": m,
                "reason": BLOCK_OVERSIZED,
                "detail": "it is heavier than the pool can hold with the "
                          "cache headroom in it",
            })
        result.reason = ("%s does not fit on its own: it needs more than the "
                         "whole NPU once the caches are accounted for"
                         % ", ".join(result.oversized))
        return result

    weights = total(desired)
    needed = weights + float(headroom_pct or 0.0)

    result.weights_pct = weights
    result.weights_before_pct = weights
    result.needed_pct = needed
    result.needed_before_pct = needed
    result.free_pct = 100.0 - needed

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
        return (1 if mid in keep else 0, -(_weight(rows, mid) or 0))

    candidates = [m for m in resident if m not in wanted]
    evictable = []
    for mid in sorted(candidates, key=order):
        if mid in active:
            result.blocked.append({
                "model": mid,
                "reason": BLOCK_IN_FLIGHT,
                "detail": "it has work in flight on the appliance",
            })
            continue
        if mid in reserved:
            result.blocked.append({
                "model": mid,
                "reason": BLOCK_HELD,
                "detail": "another agent holds it",
            })
            continue
        if mid in strict_keep:
            result.blocked.append({
                "model": mid,
                "reason": BLOCK_STRICT_KEEP,
                "detail": "it is configured as Strict Keep Resident and cannot be evicted without user consent",
            })
            continue
        evictable.append(mid)

    remaining = list(desired)
    for mid in evictable:
        if sum(_weight(rows, m) or 0 for m in remaining) + float(headroom_pct or 0.0) <= 100.0:
            break
        remaining = [m for m in remaining if m != mid]
        result.evict.append(mid)

    weights = total(remaining)
    needed = weights + float(headroom_pct or 0.0)
    result.weights_pct = weights
    result.needed_pct = needed
    result.free_pct = 100.0 - needed
    result.can_proceed = needed <= 100.0

    # One blocker per model. The eviction loop and the final sweep could
    # both name the same one, and a list that says the same thing twice
    # reads as two problems.
    def dedupe(entries):
        seen = set()
        unique = []
        for entry in entries:
            if entry.get("model") in seen:
                continue
            seen.add(entry.get("model"))
            unique.append(entry)
        return unique

    result.blocked = dedupe(result.blocked)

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
            result.blocked.append({"model": mid, "reason": BLOCK_IN_FLIGHT,
                                    "detail": "it has work in flight"})
        elif mid in reserved:
            result.blocked.append({"model": mid, "reason": BLOCK_HELD,
                                    "detail": "another agent holds it"})
        else:
            result.blocked.append({"model": mid, "reason": BLOCK_UNSIZED,
                                    "detail": "it could not be released"})
    result.blocked = dedupe(result.blocked)
    result.reason = (
        "the weights are %.0f%% of the NPU and the caches need %.0f%% more, "
        "so it does not fit" % (result.weights_before_pct, headroom_pct))
    return result
