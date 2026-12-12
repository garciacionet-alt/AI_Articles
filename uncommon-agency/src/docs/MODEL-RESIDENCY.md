# Model residency on a Tiiny, and why Uncommon Agency automates it

**From the author, 2026-12-12 — the finding this documents:**

> "We discovered that the NPU memory is used to hold 100% of the model
> weights, Prompt cache and KV session cache for each model that holds
> residency. Tiiny first evicts session cache and then prompt cache when
> memory runs short. So it's best to make sure that you have memory free
> sufficient to hold Prompt cache plus KV cache. Anything else will make
> the machine slow.
>
> Two small models with 40% of the NPU memory free will trade turns on the
> NPU nicely. Larger models with larger context windows and long prompts
> will evict their co-resident's KV cache quickly. So one of the 35B models
> might live comfortably with a 4B embedding model, but it won't play
> nicely with another 20B or 30B model."

---

## The rule

**The free NPU memory has to hold the prompt cache and the KV session
cache of everything resident.** The weights are not the cost — they are
only part of it.

A Tiiny's NPU memory holds, for every model that holds residency:

- the model **weights**,
- the **prompt cache** for that model, and
- the **KV session cache** for that model's conversations.

When memory runs short the appliance evicts the **session cache first**, then
the **prompt cache**. It does not evict weights, and it does not refuse the
work. So a box whose *weights* nearly fill the pool has nowhere to put its
caches, and the consequence is not an error — it is **slowness**, with no
error message explaining it. That is the failure mode worth designing
against, because it is invisible.

## What fits, and what does not

| residency | weights | free | verdict |
|---|---|---|---|
| two small models | 60% | **40%** | **good** — they trade turns on the NPU nicely |
| one 35B + a 4B embedding model | 54% | **46%** | **good** — they live together comfortably |
| one 35B + a 20–30B model | 78–88% | 12–22% | **bad** — the larger model's context and long prompts evict the other's KV cache quickly |
| two 35B models | 95% | **5%** | **bad** — and this is the case that latched a PCIe transfer timeout |

The last row is not hypothetical. On 2026-12-12 the gateway restarted while
`keep_resident` still named a model that was already resident; the restore
loaded a second 35B onto a 48 GB pool; and the appliance began reporting a
latched fault:

```
{"npu": {"status": "ready",
          "reason": {"code": "pcie_hdma_timeout",
                     "message": "The NPU PCIe HDMA transfer timed out."}}}
```

`status` stayed `"ready"` and `failure` stayed `null` throughout. The box
looked healthy to everything that reads `status`.

## The one number the product enforces

`CACHE_HEADROOM_PCT = 20` — the share of an appliance's NPU pool that must
stay free for the caches of whatever is resident. A load that would leave
less than that free is **refused**, with a reason that says so.

The appliance does not report its cache sizes, so this is a **declared
number, not a measurement** — and a target may override it with
`cache_headroom_pct`. Twenty percent reproduces every pairing the operator
described, and it replaces a rule that was quietly wrong: a check on the
weights alone allowed 95%, and 95% is not *greater than* 95%, so the two-35B
case got through.

**How far the guard reaches, stated honestly (Pax, 13:45).** This is a
**declared guard on the paths that check it — not a proven pool invariant.**
The check runs where a load is decided; it is not a background auditor of
the pool. Two things follow, and both are open work rather than settled:

- **A model that is already resident is not double-counted** against the
  floor. The restore path has to subtract what is already loaded, or a box
  already at 48% would refuse its own resident model.
- **The restore path must honour the same floor**, or the guard means one
  thing on the load path and another on the restore path. That belongs to
  the restore work.

Until both are proven, the honest claim is: *the mesh refuses a load that
would leave less than the floor free.* Not: *the mesh guarantees the pool
always has room for its caches.*

## What Uncommon Agency does about it

**This is the product's answer, and it is the reason the estate can hold
models that do not fit together.**

- **Load on demand.** A model that is downloaded but not resident is loaded
  for the request that needs it, and released afterwards. Nothing sits
  resident "just in case".
- **Lease, do not borrow.** A borrowed model used to be loaded and unloaded
  on *every turn*, which meant a multi-turn job paid the load time
  repeatedly. A **lease** keeps it resident for the caller for a while, so a
  job pays one load.
- **Take turns instead of evicting.** Because a model is loaded when it is
  needed and released when it is not, **a 35B and a 4B embedding model can
  share the same box over time** instead of fighting over the pool at the
  same time. The contention the operator described is handled by scheduling,
  not by hoping the operator leaves room.
- **The restore is capacity-aware.** The keep-resident restore checks the
  pool before it loads, and refuses — with a reason — rather than filling the
  weights and starving the caches.
- **The doctor reports it.** `uncommon-agency doctor` prints, per appliance,
  the share in weights, the free memory, the floor, and the verdict:
  `good`, `tight`, or `bad`.

So the operator does not have to hand-manage residency. The estate loads what
the job needs, holds it for the job, and gives the NPU back — which is the
only way two models that do not fit together can still be useful on the same
appliance.
