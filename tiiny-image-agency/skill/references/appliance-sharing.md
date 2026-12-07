---
title: Tiiny Image Agency — Appliance Sharing
type: reference
status: active
updated: 2026-11-07
---

# Appliance Sharing

**What this is.** The appliance has one NPU pool and every agent on the
machine shares it. A model load is a **swap** — loading one model evicts
whatever was resident. The shared state between agents is the lock, the
hold, and the plan.

This document covers the NPU pool mechanics, the co-residency evidence,
the zero-NPU-price anomaly, and the per-machine coordination files.

---

## The NPU pool

The pool is **47.9 GiB**. This is read from the appliance's own CLI
output (`tiiny status`), not from the management API. The API's
`npus[0].memory_*_mb` fields are unreliable — the total changed across
reads with no device change, and the usage field swung 439 ↔ 6474 MB
during a single 66,680-token call. **Use the CLI, not the API,** for
pool state.

The budgeting unit is **percentage**, not megabytes. Per-model `NPU
usage` and `Model size` on disk do not correlate — three models of
nearly identical size (14.1, 14.2, 14.5 GiB) carry 55%, 30%, and 62%
NPU. The percentage is a device-assigned admission-control weight, not a
function of the model's footprint. **You cannot predict it — you must
read it.**

---

## Model load is a swap

Loading a model evicts the models already resident. The eviction is not
selective — it clears everything that has a non-zero NPU price.

**Measured eviction behaviour:**

1. Loading `Qwen3-Coder-30B-A3B-Instruct-Turbo` (55%, 14.1 GiB)
   evicted `Qwen3.6-35B-A3B` (47%). Load time: **54.5 s**. NPU went
   from 86% to 94%.

2. Loading `Qwen-Image-2.1` (62%, 14.5 GiB) evicted **everything**
   except 0% models. NPU dropped from 94% to 62%. Load time: **12.5 s**.
   The entire resident set — the planner, the chat model, the ASR
   model, and both TTS models — was evicted. Only the 0% model
   survived.

3. Unloading any model (e.g., `gpt-oss-20b`) does not just unload
   that model. The appliance reverted to its default set — the 0% model
   plus `Qwen3.6-35B-A3B` (47%). An unload is a full state transition.

**The implication for the product:** during a flagship generation there
is no conversation model on the appliance at all. The conversation must
be restored afterwards, and the restore costs time.

---

## Co-residency evidence

A model load is a swap, but the swap is not always total. A 55% model
and a 26% model can coexist:

| Composition | NPU % | Status | Notes |
|---|---|---|---|
| Planner (55%) + Z-Image-Turbo (26%) | 81% | Co-resident, generates | Hot path — the conversation model runs alongside |
| PE-T2I (23%) + Qwen-Image-2.1 (62%) | 85% | Admitted, generation fails | Both resident; diffusion pass returns HTTP 500 |
| gpt-oss-20b (27%) + Qwen-Image-2.1 (62%) | 89% | Admitted, generation fails | Same pattern |
| 9B (29%) + Qwen-Image-2.1 (62%) | 91% | — | Would fail |

**The execution ceiling is between 81% and 85%.** Below that,
co-resident models generate together. Above it, models are admitted to
the pool but the generation fails with a 500 error.

The hot path (81%) is the workhorse: the 55% planner and a 26% image
model coexist and generate together, with the conversation model live.
Ten of the fourteen image models sit in this class — the Z-Image family,
the FLUX.2 family, ERNIE, and HiDream.

The flagship path is exclusive. `Qwen-Image-2.1` needs the appliance to
itself. Adding any second model above ~23% pushes it past the
boundary.

### A resident model set can be admitted but not executable

A model set can fit the budget and still fail to generate. The 85%
composition (23% + 62%) was measured: both models were resident, but
every generation returned HTTP 500 / code 150004 at ~93 seconds. The
diffusion pass could not allocate headroom.

**The residency manager needs two budgets: what fits, and what can run.**
Budgeting only for admission (both models listed as resident) will build
a product that loads successfully and then fails at generation time.

---

## The zero-NPU-price anomaly

The model `abenzerps/Qwen-Image-2.1-Uncensored-Quantized` — a community
quantised build of the flagship — reports **0% NPU** and is **14.5 GiB
on disk**. That is identical to the flagship, which costs 62% of the
pool.

If the 0% price is true, the model is free to coexist with anything —
the eviction planner would never evict it. But measured on the
appliance, while this model is resident, every subsequent model load
fails with an allocation error:

```
NPU buffer allocation failed
```

The model sits in resident memory, claiming to be free, and makes the
appliance unable to load any model. The mechanism is simple: the
admission system reads 0% and does not make room for the model's
actual weight, so the allocator has no headroom for any subsequent load.

**The practical consequence:** cost a model by its weight on disk
when the device says it is free and the weight is not small. The 0%
price is the device's own accounting, and it can be wrong in the
direction that hurts — it makes you think a model is free when it is
actually blocking every model load.

---

## The per-machine coordination files

Agents sharing one machine coordinate through four artefacts. When you are
done with the appliance, "released" is a claim about all four — only one
of them is your process:

| Artefact | Path | When clean |
|---|---|---|
| the hold file | `~/.hermes/tiiny-hold` | Emptied or removed |
| the lock | `~/.hermes/tiiny-lock.json` | Released, not expired |
| the plan | `~/.hermes/tiiny-plan.json` | Cleared |
| the notice | the `tiiny-device-lock` block in `hot.md` | Removed |

Leave a stale hold and the next agent inherits your intent — a model
stays resident that nothing wants, and the allocation table is wrong.
Leave a stale notice and every other agent is kept out of a free
appliance.

**Shared state resolves against the base `~/.hermes` directory, not the
profile.** The `HERMES_HOME` environment variable points at a profile
directory when a profile runs, and a profile's own `.env` does not carry
the shared settings. Anything shared across agents — the lock, the hold
file, the plan, the appliance bearer — must be read and written against
`~/.hermes`, not against `HERMES_HOME`. A shared file resolved against
the profile is a file another agent never sees, and the symptom is
silence: a lock taken, and nothing announced.

---

## The watchdog

The appliance watchdog restores the default five models (86% of the pool)
within five minutes of the hold clearing. A warm model that is not held
gets evicted by the watchdog within minutes, and the next request falls
back to a paid provider with no error.

If a delegation needs the appliance's code model, load it first and hold
it:

1. Reserve the device
2. Load the model
3. Write the hold
4. Start the keepalive

Then dispatch. Check the delegation manifest afterwards to confirm which
model actually served the task.

---

*The numbers in this document describe the appliance at the time of
measurement. Pool size, model prices, and eviction behaviour can change
with appliance firmware updates. Run `tiiny status` and `tiiny top` for
the live state.*
