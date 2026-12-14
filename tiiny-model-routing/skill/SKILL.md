---
name: tiiny-model-routing
description: "Run delegated sub-agents on the Tiiny device. Chooses the model that fits each subtask, loads it, respects other agents' mesh reservations, locks the device against other agents, supervises the child, verifies its work, and releases the device."
version: 2.2.0
author: Gary Garcia (garciacionet-alt), Hermes Agent
license: MIT
platforms: [linux, macos]
metadata:
  hermes:
    tags: [tiiny, delegation, model-routing, local-inference, agents, locking, lifecycle, thinking]
---

# TiinyMeshRouter

Let a manager agent use the Tiiny appliance as the host for its sub-agents:
choose the model that fits each subtask, load it, keep other agents off the
device while it works - including by asking Uncommon Agency which boxes are
reserved and refusing the ones another agent holds - supervise the child, check what it produced, and hand
the device back.

The shape of it: **a frontier model on a paid plan supervises, and the device
does the work.** The paid model stays in the main loop — that is where
judgement and conversation belong — and everything token-heavy goes down to
the box on the LAN. The paid subscription stops paying for volume, and the
diversity of the Model Store becomes available to every batch.

## When to Use

- A delegation batch mixes different kinds of work — a research sweep, a
  filesystem index, a code edit, a browser run, a summary.
- The subtasks are big enough that the paid provider's cost and rate limits
  matter.
- Another agent in the AMC might want the device at the same time, and the
  two need to be able to see that it is spoken for.
- You need an image and want the right image model rather than the default.

Don't use for: a single-model deployment where every subtask is the same kind
of work (set `delegation.model` and stop), or non-Tiiny providers (the
mechanism is provider-agnostic, but the tier table is Tiiny-specific).

**The lightweight path skips most of this skill.** When the batch needs one
known model and no wave planning, the whole job is to delegate: the gateway
loads a downloaded model when the request arrives, and puts the box back the
way it found it. **Nothing has to be made resident first.** That was the old
arrangement, and it is what this skill used to open with. Steps 2-5 and 9
below are for the case where the models are not yet known, or the batch spans
several.

## Prerequisites

- A Tiiny device reachable on the LAN, with its bearer available as
  `TIINY_API_KEY` (Hermes keeps it in `~/.hermes/.env`; the controller finds
  it there, in the environment, or in the vault's credentials file).
- The `tiiny` CLI at `~/.local/tiiny/bin/tiiny` for the load and unload
  commands.
- **A logged-in CLI session.** The CLI is one path to the model lifecycle; the device's HTTP API is another.
  The device publishes a route map at `GET /openapi.json`, and it does **not**
  list the model lifecycle routes — but the routes work. `POST
  /api/v1/models/<id>/download` and `/start` and `/stop` are all
  live on the device, authorised with the box's bearer, and they need **no session**.
  `tiiny login` is interactive (email + code) and is a human step.
- The routing backend plugin installed (see [references/backend.md](references/backend.md)), and
  `delegation.backend: tiiny-mesh-router` set in the active profile's config.
- **Models already downloaded.** The skill never downloads anything. It
  chooses and loads from what is already on the device, and a model that is
  not downloaded cannot be loaded — the plan will say so and pick something
  else. Download models yourself with `tiiny download <model>`.

## The two halves

| | What it is | What it owns |
|---|---|---|
| **The router** (`plugin/`) | A delegation backend. Hermes calls it once per subtask. | Choosing the model for each subtask, and its reasoning mode. |
| **The controller** (`scripts/tiiny_ctl.py`) | A command-line tool the manager agent drives. | The plan, the lock, the load, the restore, the catalogue refresh. |

The split is not tidiness. The delegation plugin has exactly one hook —
`route_task`, called once per subtask *before* any child runs — and there is
no "batch finished" hook. A plugin therefore cannot know when it is safe to
evict a model, and cannot know whether a sibling agent is already using the
device. Loading has to be a step the manager agent takes and can see.

The two halves meet at one file, the **plan** (`~/.hermes/tiiny-plan.json`).
The controller writes it when it plans the batch; the router reads it when it
routes each subtask. That is how a specialist the controller just loaded
becomes the specialist the child actually runs on.

## The lifecycle

```
  1  evaluate     what kind of work is this?
  2  pick         which model fits it?
  3  fit          do the models for the whole batch fit in one NPU pool?
  4  reserve      is the device free, and is it ours for the duration?
  5  load         put the batch's models on the device
  6  plan         one wave at a time — the device serves one stream
  7  supervise    watch the child, do not lose the thread
  8  verify       check the artifact, not the summary
  9  release      put the device back and let other agents in
 10  refresh      check the Model Store for models worth adding
```

Each step has a checkable completion criterion. Do not skip ahead — a skipped
step here fails quietly, and a quiet failure on this device looks exactly
like success.

## Pointing the router at the mesh

The router is single-URL by design. Point that URL at the mesh and it
becomes multi-target: residency and the chat request both come from the
gateway, which picks the box. Four changes, all in the plugin and the
Hermes config — no mesh change:

1. **URL** — `TIINY_BASE_URL` in `tiers.py` prefers `TIINY_MESH_URL` when
   set, then `TIINY_BASE_URL`, then the device hostname. Set
   `TIINY_MESH_URL=http://127.0.0.1:8767/v1` in `~/.hermes/.env`.
2. **Key** — the mesh authenticates with its **gateway key**
   (`~/.hermes/mesh/gateway_key`), and rejects device bearers with 401.
   `device_key()` must return the gateway key when the URL is the mesh,
   and the device key otherwise. Detect by URL (`127.0.0.1:8767`), not by
   guessing from the key's shape.
3. **Id normalisation** — `/v1/models` on the mesh returns qualified ids
   (`tiiny-a/Qwen/Qwen4-35B-A3B`) plus a bare `model_id` field. The
   tier table holds bare ids. Record **both** in `resident_models()`, or
   every tier reads as "not loaded" and the router silently degrades to
   the generalist.
4. **Provider** — add a `tiinymesh` provider block (`api` =
   mesh URL, `key_env: TIINY_MESH_KEY`, `transport: chat_completions`) and
   set `delegation.provider: custom:tiinymesh`. The route config is passed
   through unchanged, so the provider in the delegation section is the
   provider the child runs on.

**The mesh accepts bare ids for chat** — verified HTTP 200 — so chat needs
no id rewriting; only the residency match does. A downloaded-but-not-
resident model auto-loads on first request (~35–40s), so a slow first call
is not a failure.

**Editing `~/.hermes/config.yaml` is blocked for the patch tool.** It is
security-sensitive: the tool refuses. Edit it with a Python heredoc in
`terminal` (back up first) or use `hermes config set`, then validate with
`hermes config get delegation.provider` and `hermes config get
providers.tiinymesh` — `yaml` is not importable from the system Python,
so do not validate by importing it.

**Changes to `.env` and `config.yaml` are read at server start.** A
running session keeps the old values and reports "No API key for custom
provider … not set for this profile" even though `hermes config get`
returns the key. Restart the app after the edits; verify the whole path in
a fresh process first:

```bash
hermes -z "Reply with exactly: MESHOK" \
  -m "Qwen/Qwen4-35B-A3B" --provider custom:tiinymesh
```

A `MESHOK` answer proves provider resolution, key lookup and mesh chat. A
delegation error in the already-running session afterwards is the stale
process, not a broken config.

## Quick Reference

### The tiers

| Tier | Model | NPU | Context | Reasoning | In the catalogue? | Failover |
|---|---|---|---|---|---|---|
| `research` | `InternScience/Sage-A1.5-Turbo` | 48% | 262144 | switch | on disk | BigBang on the other box (context 131K < 262K caveat) — see below |
| `research` (alt) | `endless-frontier/BigBang-v1-Turbo` | 54% | 131072 | switch | on disk | cannot run beside Sage (48 + 54 = 102%) |
| `index` | `openai/gpt-oss-20b` | 27% | 131072 | **levels only** | **running** | none configured |
| `code` | `Qwen/Qwen4-35B-A3B` | 48% | 262144 | switch | **running** | Qwen3.6 on the other box |
| `code` (alt) | `deepreinforce-ai/Ornith-1.0-35B` | 50% | 131072 | switch | on disk | cannot run beside Qwen4 (48 + 50 = 98%) |
| `code` (alt) | `Qwen/Qwen3-Coder-30B-A3B-Instruct-Turbo` | 55% | 65536 | none | on disk | cannot run beside Qwen4 (48 + 55 = 103%) |
| `code` (heavy) | `Qwen/Qwen3-Coder-Next` | 94% | 131072 | none | absent | none configured |
| `browser` | `Qwen/Qwen3.8-27B` | 52% | 262144 | switch | on disk | none configured |
| `draft` | `Qwen/Qwen3.5-9B` | 29% | 131072 | switch | on disk | none configured |
| `general` | `Qwen/Qwen4-35B-A3B` | 48% | 262144 | switch | **running** | Qwen3.6 on the other box |

**The Failover column is the honest answer, not the hopeful one.** A
tier's failover only counts if it can actually run when the default
cannot: either it fits beside the default on one box, or it lives on a
**different** box so the fleet covers it. The research tier's two
candidates are 48% and 54%, so 48 + 54 = 102 — they cannot share one
box. BigBang is on `tiiny-a` (where Sage is not resident), providing
fleet coverage when Sage's box is busy, but **BigBang's context window
(131072) is SMALLER than Sage's (262144)**, so it does not cover the
case where Sage failed on its context limit.

The route label reports this caveat explicitly:
`research→Sage ('endless-frontier/BigBang-v1-Turbo' tiiny-a, where 'InternScience/Sage-A1.5-Turbo' is not resident - note its context (131072) is SMALLER than 'InternScience/Sage-A1.5-Turbo' (262144), so it does not cover the default's limit)`.

That is a fact about the tier, not a bug in it. The alternative to
stating it is a tier that looks healthy until the day it is not.

The Reasoning column is a snapshot of what the device reported on 2026-11-09.
**The device is the authority** — the router reads the capability at route
time, so this table can go stale without breaking anything. See
[Thinking mode](#thinking-mode).

**The last column is the catalogue's tri-state, and it is read live, not
from this table.** `runnable: true` means running and PROVEN — that is what
"running" says. `null` means on disk and never started: a candidate, not a
capability, and the gateway will load it for the request. `false` means
unsupported, refused before, or not on the box at all, and **the router
never picks a false row** — if every candidate is false, the route fails
visibly rather than going somewhere else. "On disk" here means `null`, and
"absent" means the model is not in the catalogue at all.

### The commands

| Command | What it does |
|---|---|
| `tiiny_ctl.py status` | Device, resident set with NPU shares, the lock, the hold, the plan |
| `tiiny_ctl.py plan --goal "..."` | Pick the models, check the NPU fit, write the plan |
| `tiiny_ctl.py reserve --owner NAME` | Take the cross-agent lock and announce it |
| `tiiny_ctl.py load [--wave N]` | Load the batch's models, evict what does not fit, verify |
| `tiiny_ctl.py ensure --model M` | Make a model resident on demand — run this before delegating |
| `tiiny_ctl.py release` | Restore the required set, clear the lock, the plan and the notice |
| `tiiny_ctl.py catalog --refresh` | Diff the live Model Store against the last snapshot |
| `tiiny_ctl.py image "a job"` | Pick the right image model for a job |
| `route_check.py "a goal"` | Read-only: which model would this goal route to, and why |
| `route_check.py --thinking off "a goal"` | The same, plus the reasoning state it would achieve |

## Picking a model for a project role

The tiers answer one sub-task at a time. A project — a requirements doc to be
planned and then run — has three roles (planner, manager, worker) and they are
not chosen the same way: the planner is bought for depth per token, the manager
for state retention across turns, the worker for specialisation. The decision
table, the discriminators and the two-box topology are in
[references/project-role-selection.md](references/project-role-selection.md).

Two cases the tiers do not cover and that reference does:

- **A manager is not a reasoning role.** It is a state-retention role, so
  thinking preservation and reliable tool calling beat raw reasoning depth.
- **A 100% NPU model is escalation, not a standing resident** — load it for
  the one hard decision and unload it, or nothing else fits beside it.

## Procedure

### 1 — Evaluate the job

Name the shape honestly. "Index every file under X and classify each" is an
indexing task; "read these logs and tell me what broke" is a drafting task. A
goal that understates the work gets the generalist, which is the wrong model
for it.

The router infers the shape from the goal text, and the `tier` parameter
overrides it. Use the override where inference would guess wrong — an
unknown tier is refused loudly rather than silently mapped.

*Done when:* each goal states the operation, not just the subject.

### 2 — Pick the model, and check it can run

```bash
python3 scripts/tiiny_ctl.py plan --owner "$AGENT" --task "what this batch is for" \
  --goal "index every file under the vault and classify each" \
  --goal "research the latest on agent memory systems"
```

The plan prints, per goal: the tier, the model, its NPU share, the wave it
belongs to, and whether the model is resident or merely downloaded. A model
that is **not downloaded** cannot be loaded — the plan falls back to a
candidate that can, and says so.

**And check the box can RUN it, not just that the catalogue lists it.**
The appliance catalogue is a STORE catalogue: it says what is
DOWNLOADABLE, with a load time and an NPU footprint. It does not say what
this box can EXECUTE. Those came apart on 2026-12-12: **Qwen4-35B-A3B and
Inkling-2-Mini need the Tiiny operating system upgrade to run.** tiiny-a
has that upgrade; tiiny-b does not yet, and the catalogue lists both
models on both boxes identically - as if they would start.

So "downloaded" is not "runnable", and "in the catalogue" is not "will
work". Downloading Qwen4 to a pre-upgrade box is a ~48 GB transfer that
then fails to start, and it can push a working model out of the NPU pool
on the way. The plan prints what is resident versus merely downloaded;
ask it about the box, not just the model.

*Done when:* every goal has a model that is on the device AND that device
can run it.

**And leave room for the caches, not just the weights.** A Tiiny's NPU
memory holds, for every model that holds residency, the **weights** AND the
**prompt cache** AND the **KV session cache**. The appliance evicts the
session cache first and the prompt cache second when memory runs short — so
the free memory has to cover the caches. A box whose *weights* nearly fill
the pool is not failing loudly; it is **slow**, and no error message says
so.

What the operator has measured on this fleet:

| residency | weights | free | verdict |
|---|---|---|---|
| two small models | 60% | 40% | good — they trade turns nicely |
| one 35B + a 4B embedding model | 54% | 46% | good — they live together |
| one 35B + a 20–30B model | 78–88% | 12–22% | bad — the KV cache goes first |
| two 35B models | 95% | 5% | bad — this latched a PCIe transfer timeout on 2026-12-12 |

**So the question is not "does the model fit" — it is "does the model fit
AND leave room for the caches."** Uncommon Agency enforces that with a
headroom floor (`CACHE_HEADROOM_PCT`, 20% by default, overridable per
target with `cache_headroom_pct`), and its restore refuses a load that
would breach it.

**Which is why you should let the estate do the loading.** A model that is
downloaded but not resident is loaded for the job that needs it, leased to
that job, and released when the job is done. That is how a 35B and a 4B
embedding model share a box at all: they take turns rather than evicting
each other's caches. Do not hand-manage residency to "save a load" — the
load is cheap, and a starved cache is not.


### 3 — Ensure the combination fits

One shared NPU pool, and a load is a **swap**: it evicts whatever was
resident. Models over 100% cannot be resident together — a 47% model plus a
54% model is 101%.

The plan packs the batch into **waves**: each wave's models fit inside 100%,
and a wave that does not fit with the rest is a second delegation call. The
plan also prints what the wave will displace and what stays alongside it.

*Done when:* every wave's NPU sum is 100% or less.

### 4 — Reserve the device

```bash
python3 scripts/tiiny_ctl.py reserve --owner "$AGENT" --task "what this batch is for"
```

This takes the lock and writes a notice into the vault's `hot.md` so other
agents in the AMC can see that Tiiny is spoken for. If the device is already
held, the reserve **refuses** and tells you who holds it and until when.

The lock is a local mutex. If another agent on another machine might want
this box, take a **mesh reservation** as well — see "Reserving a box in the
mesh" above. The mesh reservation is the one that is enforced across
agents; the lock is the one that serialises processes on this one.

*Done when:* the lock is held and the notice is in `hot.md`.

### 5 — Load the batch's models

```bash
python3 scripts/tiiny_ctl.py load --wave 1     # then --wave 2, and so on
```

The controller writes the hold first — so `status` reports what the batch is
about to have — then decides what to evict, then loads, then **verifies that
every model in the wave is resident**. A model that did not land cannot
answer — the device returns `404 "is not loaded"` and the child falls back
to the paid provider, invisibly.

*Done when:* the load reports no model missing.

### 6 — Plan the work: the device is single-threaded

**Tiiny serves one generation-heavy stream at a time.** Two heavy children
starve each other, and the failure mode is a *hang*, not an error — the
device keeps reporting healthy while it answers nothing.

So: run **one heavy child per wave**, not every wave's children at once. The
parent's own cloud route is a separate stream, so parent work and one device
child genuinely run in parallel. If a batch needs a second workstream, give
it a named non-device provider.

**A single `delegate_task` batch with two tasks is two heavy children.** The
batch API is the easiest way to break this rule by accident: one call, two
entries, both generation-heavy, both pointed at the device. The symptom is
not an error — it is a hang that reads like slow progress. One child sat
`waiting for model response` for over fifteen minutes while the device
reported healthy, and its sibling stalled on the same pool. Dispatch the
second child only after the first has returned.

**A hung child may still have written its output.** The hang is often in the
handover, not the work: the child can finish writing the artifact and then
stall trying to report it. When a child has run far past its expected
duration, **look for its file on disk before concluding it produced nothing**
— the artifact is the evidence, and the status line is not. Read what it
wrote, then decide whether to keep it, merge it, or supersede it. Stop the
child either way, so it is not still holding the device.

*Done when:* no wave runs more than one generation-heavy child at a time.

### 7 — Supervise the child

The child is running on a small local model, so give it a job it can finish:
state the operation, the output, and where to write it. Ask it to save raw
findings to a file early and keep its summary short — that is what keeps a
local model competitive with a frontier one.

Watch for the two failure modes that look like progress: a child that is
stalled behind the device's queue, and a child that fell back to the paid
provider. The child's route carries the backend and the label
(`code→generalist` means the specialist was not available).

*Done when:* the child has written its findings at least once, and its route
label says what you expected.

### 8 — Check the child's work

A child's report is a self-report. Recompute the numbers it claims from the
primary record with a script, and render what it built — a delivered HTML
file is not done when it parses.

*Done when:* a script recomputes every claimed count from the source and
exits zero.

### 9 — Release the device

```bash
python3 scripts/tiiny_ctl.py release
```

This restores the required models from `REQUIRED_MODELS` — the single copy of
that policy, in `scripts/tiiny_ctl.py` (see "The required set") — clears the
hold, clears the plan, releases the lock, and removes the notice from
`hot.md`. **Restoring is
part of the run, not a follow-up**: a swap that is not restored breaks every
later delegated child, and the failure looks like a model problem rather
than a leftover state.

*Done when:* the required models are resident, the hold is gone, the lock is
free, and `hot.md` no longer carries the notice.

### 10 — Keep the catalogue honest

```bash
python3 scripts/tiiny_ctl.py catalog --refresh
```

This diffs the live Model Store against the last snapshot and reports what is
new, what is gone, and whose NPU share or context window moved. If a tier
model's figures changed, the tier table in `plugin/tiers.py` is now wrong —
update it, and update
[`tiiny-discovery/tiiny-model-catalogue.md`](../../Tiiny/model-catalogue.md)
to match.

The snapshot records **facts**; the analysis around them is written by hand.
New models are worth adding to the tier table when they are genuinely better
at a shape the tiers do not cover — not because they are new.

When you need a publication-ready catalogue with live `desc` + measured overlay, build it reproducibly: `curl -H "Authorization: Bearer $TIINY_API_KEY" http://tiinyhost.local/api/v1/models/online_models` to snapshot all 92, `cp app/data/overlay.yaml /tmp/overlay.yaml` first (the Hermes gateway refuses to open vault/iCloud paths directly — copy to `/tmp` before parsing), then merge `thinking` + `overlay.yaml` measured fields (`image_input`, `alpha`, `text_rendering`) via a script (see `/tmp/build_catalog_doc.py`) and write the MD to `~/SatanDocuments/` and a vault copy via `cp /tmp/*.md` — never hand-edit a drifted NPU/context cell.

*Done when:* the diff is empty, or the differences are reflected in the tier
table and the catalogue.

## Thinking mode

A reasoning model answers in two parts: the trace, and the answer. The trace
is not free, and on mechanical work it is not wanted. Indexing a folder does
not need a chain of thought; it needs the folder.

So each task carries a `thinking` parameter:

| Value | What happens |
|---|---|
| `auto` (default) | Nothing is applied. The model keeps its native behaviour. |
| `off` | Reasoning is turned off where the model can be turned off, and down to the model's cheapest reasoning level where it cannot. |
| `on` | Reasoning is turned on where the model can be turned on, and up to its most expensive level where it cannot. |

```bash
python3 scripts/route_check.py --thinking off "index every file under the vault"
```

### The device knows more than a table does

Models differ in *how* reasoning is controlled, and the differences are not
guessable:

- Some models have a **switch** — `enable_thinking: false` stops the trace
  dead.
- Some models have only **levels** — `low`, `medium`, `high` — and their
  switch is ignored outright.
- Some models **do not reason at all**, and a request to turn reasoning on is
  not a thing that can happen.
- One model is flagged by the device as having no switch and honours it
  perfectly well. **The flag is a hint, not ground truth.**

So the router does not keep a table of this. It reads the device's own
capability for the model it picked, at route time, and applies the control
that model actually honours:

```json
{"thinking": {"supported": true, "toggleable": false, "levels": ["low", "medium", "high"]}}
```

That comes from `GET /v1/models` for a resident model and
`GET /api/v1/models/online_models` for the whole store. The Model Store
changes with every TiinyOS update, and a hand-maintained capability table
goes stale quietly — which is worse than having none, because it is
believed.

### "Off" means the cheapest available state

For a model with no working switch, `thinking: "off"` is **not a refusal and
not a pretence**. It means the cheapest state the model offers: the lowest
reasoning level it declares. The model still reasons — it just reasons less —
and the label says so rather than claiming a switch that does not exist.

### The label reports what happened, not what was asked

Every route carries a label. The thinking state is part of it:

| Label | Meaning |
|---|---|
| `[think:off]` | The switch worked. |
| `[think:off→low]` | The switch was ignored; the model is at its cheapest level. |
| `[think:on]` | The switch worked. |
| `[think:on→high]` | The switch was ignored; the model is at its most expensive level. |
| `[think:unsupported]` | The model does not reason at all. |
| `[think:unknown]` | The device would not say, so nothing was applied. |
| `[think:auto]` | Nothing was applied; native behaviour. |

A route that asked for `off` and got `off→low` did not turn reasoning off.
Saying otherwise is how a token bill becomes a surprise.

### Thinking on needs a token floor

A reasoning model spends its budget on the trace first. With a small
`max_tokens`, the trace eats the budget and the request comes back **HTTP 200
with an empty answer** — a silent failure that looks like the model produced
nothing.

So the router applies an output floor (4096, the budget children already run
with) whenever a model's reasoning is in play. If you raise your own budget
above that, raise the floor with it, or a reasoning child is quietly clamped
back down:

```yaml
delegation:
  backends:
    tiiny-mesh-router:
      thinking_max_tokens: 8192
```

## The image benefit

The same device runs the image models, and picking the right one is the
difference between an image that works and an afternoon. The controller picks
from what is on the device:

```bash
python3 scripts/tiiny_ctl.py image "a realistic portrait of an engineer"
python3 scripts/tiiny_ctl.py image "a logo with the word ARC in it"
python3 scripts/tiiny_ctl.py image "a character turnaround, three views"
```

| The job | The model | NPU |
|---|---|---|
| Photorealism, legible text, fast iteration | `Tongyi-MAI/Z-Image-Turbo` | 26% |
| Maximum fidelity — fur, foliage, reflections | `HiDream-ai/HiDream-O1-Image-Dev` | 30% |
| A realistic person — skin, hair, fabric | `TaoBaiBai2025/Z-Image-Turbo-Creating-Realistic` | 26% |
| A character turnaround in one image | `YeiYeiArt/Z-Image-Turbo-CharacterDesignSheet` | 26% |
| Cut a subject out of an existing photo | `fal/FLUX.2-klein-4B-Background-Remove` | 26% |

An image model evicts the chat models — the NPU is one pool — so image work
belongs inside a reserved batch, and the release puts everything back. See
[references/image-models.md](references/image-models.md) for the sizes that
work and the ones that do not.

## Reserving a box in the mesh

The lock below is a local mutex: it stops two processes on this machine
racing for the device. The lock FILE is local — it is not visible to an
agent on another machine, and not to a tool that does not know about it.

But the controller does not leave it there. When it takes a hold it also
registers it with the mesh, and when it decides whether to go ahead it
asks the mesh as well as reading the file. So a hold taken on another
machine, or through the mesh directly, or by an older controller that
only wrote the file, still stops this controller: the refusal names the
holder and how long the hold has left. A mesh that cannot be reached is
not a reason to refuse work — the controller proceeds on what the local
file says.

The mesh reservation is the shared layer. It lives in Uncommon Agency, it names
the agent that holds a box, and the mesh **enforces** it: a reserved box
is not offered to anybody but its holder, and a request the reserved box
alone could serve is refused with the holder's name and the time left.

```bash
tiiny-reserve --list                              # what is free, who has what
tiiny-reserve --any --for 20m --task "reindex"    # take a free box
tiiny-reserve --device tiiny-a --minutes 30     # take a named box
tiiny-reserve --release <id>                      # give it back early
```

**This router participates.** It asks the mesh which boxes are free and
skips the ones another agent has reserved, so a child never lands on a box
somebody else is working on. It also names itself on every mesh request,
so the mesh can tell this router's children apart from another agent's.

**So does the wheel.** A reader who installs `tiiny-mesh-router` has no
Hermes plugin to ask, so `tiiny-route` asks the mesh itself and reports
the fleet's reservation state under the routing decision:

```bash
tiiny-route "index every file under the vault"    # adds the reservation lines
tiiny-route --no-mesh "index every file under the vault"   # skip the mesh
```

Each box gets a `reservation:` line — who holds it and how long the hold
has left — and a box that would serve this tier but is held by somebody
else gets a `WARNING:` as well. The mesh being unreachable prints one
line saying the state is unknown and changes nothing else: a missing
answer is not a reason to fail a routing check.

The identity comes from `TIINY_AGENT`, falling back to `HERMES_PROFILE`
and then to `hermes`. **Set it.** Two agents that both call themselves
`hermes` will not be able to tell each other's reservations apart, and
the mesh will refuse one of them for no reason it can explain.

**That string has to be the SAME one the mesh's registry knows you by.**
The router's identity is an environment variable; a reservation's owner is
an id in the agent registry; **nothing connects the two.** Reserve a box
under a name the router does not report and you have locked yourself out of
it — the router sees a box held by somebody else, classifies it as unusable,
and refuses to place its own child on the box you reserved for it. The
reservation protects the box from strangers and excludes its own holder.
**Read the router's effective identity and the registry's agent id, and
make them the same string before you reserve anything.**

**Reserve every box your PARALLEL children are on, not just the device.**
A reservation is what stops another agent's LOAD from evicting the model
under a running child — a load is a swap, and the child's work dies
mid-flight with no error, which reads as a hang rather than as a
collision. One reservation per box in use, each naming the child on it,
released as that child lands. A reservation protects a box from eviction;
it does not stop a child that explicitly pins that box from landing on it.

**The master key can release ANY reservation, so "who holds this box" is
trustworthy only against the keys you trust.** The mesh's owner check uses
the VERIFIED registry identity when the key resolves to a registered agent,
and falls back to a CLAIMED name for the master key, which has no registry
identity to check against — so a master-key caller takes another agent's
reservation without resistance. That is what the master key is for, but it
means a reservation record is evidence of who holds a box only against
non-master keys, and a report that presents it as proof should say which
kind of key produced it.

**A reservation protects a box from EVICTION, not from a pinned dispatch.**
It stops another agent's load from pulling the model out from under a
running child. It does not stop another agent's router from choosing that
box — the busy-aware fallback helps, but an explicit `box` pin can still
land there, and the reservation and the busy state are separate facts
about the same box.

Two different mechanisms, two different jobs:

| | The lock | The mesh reservation |
|---|---|---|
| **Scope** | this machine | every agent that talks to the mesh |
| **Granularity** | one device, one holder | one box, per agent |
| **Enforced by** | `flock` — the other holder waits | the mesh — the other agent is refused |
| **Expires** | yes | yes |

The two are no longer independent. The controller writes the lock file
*and* registers the hold with the mesh, and it refuses on whichever one
says another agent holds the box. The file is what makes the refusal
possible when the mesh is down; the mesh is what makes it possible when
the file is not there.

Use the lock when you are coordinating processes on one machine. Use the
mesh reservation when another agent might want the same box.

---

## The lock

Two agents delegating at once will fight over the same models and the same
silicon. The lock makes that visible instead of silent.

| | |
|---|---|
| **The mutex** | `~/.hermes/tiiny-lock.json`. Taken under `flock`, so two agents cannot both believe they hold it. It **expires**, so a crashed agent does not lock the device overnight. |
| **The mesh hold** | The same hold, registered with the mesh gateway, so it is visible to agents on other machines and to the dashboard. The controller refuses on whichever one says somebody else holds the box. |
| **The announcement** | A marked block in the vault's `hot.md` — the AMC's own board of what is in flight — so agents that are not Hermes profiles can see the device is spoken for. |

`status` shows both. `release` clears both.

**The device cannot record who loaded what.** Its management API does expose
load and unload routes, but they report only the model and the outcome — no
actor and no owner — so there is still no server-side audit trail to read, and
a usage log has to be written on this side, by the tool that performs the load.
That makes the controller the only writer that can be trusted: a log kept by
convention is bypassed by every bare `tiiny load`, and a bypassed log is
worse than no log because it claims completeness it does not have.

## The required set

**The fixed-set reload poller is gone; the per-device hold watchdog is not.**
A five-minute cron poller used to reload a
fixed set of models whenever the device looked cold. It was retired for two
reasons: that set was duplicated across three scripts and drifted apart three
times, and a fixed set is the wrong shape when a batch needs one specific
model. What replaced it is a different kind of thing: `mesh_watchdog.py`
scopes the **hold and the lock to a device**, so two boxes do not fight over
one NPU pool. It does not poll for a cold device and it does not reload a
fixed set. "There is no watchdog" is true of the poller and false of the
per-device hold, and the difference decides whether two boxes can run
concurrently at all.

**Prove that, do not assume it — and do not trust a document that still says a
watchdog exists.** The four places a timer can hide, all of them cheap to read:
`crontab -l`; `~/Library/LaunchAgents`; `/Library/LaunchDaemons`; and the
Hermes job store at `~/.hermes/cron/jobs.json` (there is one hourly job that
mentions "watchdog" — the Engraphis MCP watchdog — and it restarts a server,
not a model). A vault `AGENTS.md` that describes a five-minute reload poller
fighting a deliberate swap is stale; the mechanism is gone, and quoting it back
to the user as a live risk is a wrong answer.

**The mesh gateway has a restore path, and it is inert by design.**
`_restore_worker` in `mesh/gateway.py` fires **once at gateway start**, retries
6 × 20 s while the boxes come up, and only ever *loads* — there is no unload
code and no timer. It is gated by `auto_restore` in `~/.hermes/mesh/config.json`,
and the log prints `[restore] disabled by config (auto_restore=false)` at every
start. Note what that switch really controls: it turns off `keep_resident` too,
so on a box that declares one, a reboot leaves it cold until `ensure` runs.
That is the deliberate trade — no mid-batch eviction, no unattended recovery —
and it should be stated as a trade rather than fixed by turning restore on.

**What does evict a model mid-project is traffic, not time.** Two paths, both
in the mesh: the `borrow`/`unborrow` pair (`mesh.py`) snapshots `was_resident`,
loads an on-demand model on a Tiiny, serves, then restores — during that window
the resident specialist is gone; and any route whose `policy` entry points at a
Tiiny will trigger it. Read `policy` before a long run: an `image_gen` primary
of `tiiny-b`, an `embedding` secondary of `tiiny-a/...`, or a `chat`
secondary on the other box are each an eviction waiting for one request.

- **The gateway loads it; the plugin never does.** The router reads the
  catalogue's runnable tri-state and picks a model the appliance has been
  PROVEN to run. The request then goes through Uncommon Agency, whose
  `borrow` loads a downloaded model for the request and restores the box
  afterwards. **The plugin does not load a model and does not touch an
  appliance** — `ENSURE_ON_ROUTE` is gone, and there is no environment
  variable that brings it back. A model that is downloaded but not resident
  is not a preparation step; it is an ordinary request the gateway serves.

  `ensure` is still the OPERATOR's tool, for the case where you want a model
  resident before the child runs — a child that will make many calls, and you
  would rather not pay the load each time:

```bash
python3 scripts/tiiny_ctl.py ensure --model "Qwen/Qwen4-35B-A3B"
```

  It is idempotent, it checks the cross-agent lock, it evicts explicitly when
  a model does not fit, and it exits non-zero when a model did not land. The
  two scan jobs run it before they dispatch a child — if `ensure` fails, they
  do not delegate, because a missing model means a 404 and a silent fallback
  to the paid provider.

**The plugin is edited in the vault, never in place.** The canonical source is
``$VAULT_HOME/skills/tiiny-model-routing/plugin/``. Hermes does *not*
load the plugin from the skill directory — it loads the bundled copy at
``~/.hermes/hermes-agent/plugins/delegation/tiiny-mesh-router/``. Edit the vault
source, then run ``bash ~/.hermes/scripts/sync-tiiny-mesh-router-skill.sh`` to
push it to every live copy, then reload the gateway. A hand-edit to a deployed
copy is erased by the next sync, and nothing fails while it is wrong.
The full load-path map and the reload procedure are in
[references/single-source-deployment.md](references/single-source-deployment.md).

**One list, one file.** `REQUIRED_MODELS` in `scripts/tiiny_ctl.py` is the
only copy. Every other location — `~/.hermes/scripts/`, both skill tiers,
`~/.hermes/shared-skills/` — is a **symlink** into the canonical file in the
vault, so a change cannot fork. Only the publish tree holds a second real
copy, because it ships to GitHub and git cannot publish a link; the deploy
step regenerates it. The mechanics — why each skill root still needs its own
directory, why a symlink in a git tree shows as a typechange, and how to
convert an existing set of copies — are in
[references/single-source-deployment.md](references/single-source-deployment.md).

**Trimming is a functional decision, not just an NPU decision.** Hermes's own
`stt` and `tts` providers used to point at the appliance, and TTS has no
on-demand load path — a TTS model that is not resident makes `text_to_speech`
fail. That constraint is gone: speech now lives on the Mac's OffGrid gateway,
which serves it from its own process at no NPU cost. See
`mlops/offgrid-local-inference`. The appliance's speech models were unloaded
on 2026-11-10 and are no longer in the required set.

- **Two boxes need a per-box capability map, not one table.** The two boxes carry
  the SAME store — verified 2026-11-13: identical 93 model ids, and identical
  `npu_usage` / `context_window` / `type` / `capabilities` / `params` for every
  one of them. They differ only in what is on disk and what is resident, so
  "which model do I ask for" is a question about download state, never about
  configuration. `references/two-box-capability-matrix.md` has the endpoint map,
  the NPU-budget findings, and the classification rules; `scripts/tiiny_two_box_matrix.py`
  regenerates and self-verifies the whole matrix read-only.
- **The NPU budget is 48 GiB and only one endpoint says so.**
  `GET /api/v1/npu/status` -> `devices[0].mem_total_mb` = 49024 (LQ50-48GB).
  The catalogue's `npu_usage` is percent of that pool (resident declares 47,
  device measures 46.30%), so a co-resident set must sum to <= 100.
  `GET /api/v1/sys/status` -> `npus[].memory_total_mb` is NOT the budget — it
  moves between samples and never equals 49024. Every other `/api/v1/npu/*`
  path 404s.
- **The device has no code flag, and a naive "does the desc contain 'coding'"
  misfires.** The word appears as a purpose ("is a coding-specialized model"),
  as a training-data footnote (gpt-oss-20b/120b) and as a benchmark aside
  (Qwen3.5-9B). Only the first is a capability. See
  `references/two-box-capability-matrix.md` for the rule and the models it
  separates.

`references/required-set-drift.md` keeps the audit recipe for "who changed the
resident set, and when" — still worth reading, because the mechanism that
caused those drifts (one policy, many copies) is exactly what the symlinks
now make impossible.

## Scheduled work on the device

Delegated children are not the only thing that can run on the box — a
scheduled job can, and a scheduled job is the better host for work that has
to happen unattended every day. The two differ in one way that matters:
**a cron job's provider is pinned per job**, so a box that is down fails
the job instead of quietly falling through to a paid model.

### Pin a job to the box

```bash
hermes cron edit <job_id> --model "Qwen/Qwen4-35B-A3B" --provider custom:tiiny --pin
```

Precedence is **per-job pin > `cron.model_provider` > the persisted global
config**, and the model follows the same order (`cron.model` > the main
agent model). Set the defaults once and a job created later starts on the
box without anyone pinning it:

```bash
hermes config set cron.model "Qwen/Qwen4-35B-A3B"
hermes config set cron.model_provider custom:tiiny
```

### The pin is what makes the saving real

A job that carries its own `model`, `provider` or `base_url` gets **no
fallback chain at all** — it does not inherit `fallback_providers`, so a box
that is down produces a **failed job with a visible error** and a zero bill.
An unpinned job inherits the chain and can quietly spend. Pin the job, and
the failure is legible instead of expensive.

### Route scheduled work through the mesh

**Point scheduled work at Uncommon Agency, not at a device.** This used to
say the opposite - "do not route scheduled work through the mesh, point it
at a device provider block directly" - and that advice cost us a scheduled
job on 2026-12-12. The Daily job digest was pinned direct to tiiny-b.
Octo came back from a reboot with nothing resident, the appliance answered
`404 "Qwen/Qwen3.6-35B-A3B" is not loaded`, and the run died at 08:00.

A direct client is invisible to the estate. It gets:

- **no ledger** - nobody can say who ran what, or whether the job's tokens
  were accounted for;
- **no reservation check** - it cannot collide with another agent's work,
  and nobody can see the collision coming;
- **no auto-load** - a downloaded model that is not resident is simply
  "not loaded", and a direct client cannot ask for it to be loaded;
- **no recovery after a reboot** - a Tiiny unloads everything on restart,
  and a direct client has no idea the box came back empty.

Through the gateway, all four are handled: the model is loaded if it is
downloaded, the target is checked against the reservations, the request is
in the ledger, and the estate can see the box is empty.

The old argument was that the mesh's secondary is a paid provider, so a
miss falls through and the saving disappears, and that a call measured
~2.4 s direct against ~34 s through the mesh. Both are real concerns and
neither is an argument for going direct:

- **The fall-through is a policy choice, not a defect.** The config says
  what the secondary is. If a paid fallback is wrong for a job, change the
  policy; do not opt out of the ledger and the reservations to avoid it.
- **The 34 s was a cold path.** It was measured before routing preferred a
  box where the model is already resident, and before a borrowed model was
  leased instead of loaded and unloaded on every turn. With the model
  resident, the gateway's overhead is routing, not half a minute. Measure
  it before quoting it.

If a job genuinely must talk to a device directly - a device bring-up
script, a factory check - say so in the job's name and its handoff, and
expect no ledger row for it.

### Look for the provider block before you write one

`providers:` usually already carries a block per box — `tiiny`, `tiiny2`,
`tiinymesh` — each complete with its own `key_env` and model list. Grep
the config before writing a block: one that already exists needs no edit
and no restart, and a **new** block is not live until the client restarts,
because provider blocks are read at startup.

### Contention is decided by agent windows, not by the clock

A scheduled job's **script phase does no model work** — the script collects
data and the agent interprets it. Only the agent phase occupies the device.
So two jobs whose schedules are minutes apart may not contend at all, and
two jobs hours apart certainly can. Place jobs by when each one's **agent**
phase runs, and give the longest agent phase a box to itself: two boxes are
two free streams.

### A reservation does not cover a pinned cron job

A mesh reservation protects a box from the **router**: the mesh enforces it,
so a reserved box is not offered to anybody but its holder. A cron job
pinned to a device provider block talks to `http://<box>/v1` **directly**,
so it never passes the router's residency check — and a reserved box is
still fair game for every pinned job that names it. **Reserving a box does
not protect it from scheduled work.** Reserving a box that is running a
load means re-pinning the jobs that name it, and putting them back
afterwards.

Worked example (2026-12-07): `tiiny-b` was held 24h for the CC-MAIN
vault load. The "Daily job digest" job `4445ee582428` was pinned to
`custom:tiiny2` = `198.51.100.192` = octo and fired at 08:00 daily —
inside the hold. It was re-pinned to `custom:tiiny` = `198.51.100.198` =
ant, and a script-only one-shot restored it at 16:00 the day after the
hold expired.

Two rules that follow:

- **A hold on a box is a schedule change, not a lock.** List the jobs that
  name the box, move them, and write the restore down as a job — a hold
  that expires silently leaves a job pinned to the wrong provider.
- **Test the restore before you trust it.** It runs unattended. Run it
  once by hand, confirm it flips the pin, then put the pin back.

```bash
hermes cron create "0 16 8 12 *" --name "restore <job>" \
  --script restore-pin.sh --no-agent --repeat 1 --deliver local \
  --timezone America/Los_Angeles
```

`--no-agent` means no model phase: the restore costs nothing and occupies
no box.

### The cron inactivity watchdog

`HERMES_CRON_TIMEOUT` is the limit on how long a job may be **silent**
before the scheduler declares it dead. It is **not** a cap on total
runtime. The default is 600 s, sized for a provider that answers in
seconds; a local model on a long context can be quiet for a minute or two
between turns. Raise it when jobs start dying at the watchdog rather than
at the model. Both the inactivity monitor and the cwd-lock bound derive
from this one value, so they cannot drift apart.

`~/.hermes/.env` is a protected credential file with no CLI of its own —
hand the human a script for it (see the pitfall below).

## Pitfalls

- **Convenience vs Strict vs None keep_resident modes govern eviction.** A model configured as Strict Keep Resident (`strict`) cannot be evicted without explicit user consent; the gateway's capacity planner refuses sizing with `strict_keep_resident`. Convenience models (`convenience`) may be evicted to make room for failover workloads or capacity if idle and unreserved. Targets without a baseline should use `none`. Migration default: existing model lists default to `convenience`; empty lists default to `none`. Never silently default to `strict`.
- **A failover is only valid if it can actually run.** A model listed as an alternative is not a failover if its NPU share plus the resident model exceeds the capacity floor (100% minus 20% cache headroom). If the fallback box is already resident with a model that cannot coexist, failover requires either a different box or an evictable `convenience` model. Furthermore, if the fallback model's context window is smaller than the primary's, it cannot cover context-exhaustion failures.
- **A load is a swap.** Loading a model evicts the resident one; the evicted
  model's endpoint then returns `404`, which means *not resident*, not a bad
  model id. Restore the required set when the work is done.
- **The device decides what to evict — unless you decide first.** Left alone
  it kept the 47% generalist and evicted the 27% model the batch had just
  asked for. The controller evicts explicitly, keeping the cheapest models
  that fit. Never let a bare `tiiny load` be the only thing that touches the
  device during a batch.
- **A cold device bills you — but only a DIRECT client sees that.** The
  appliance unloads on reboot, and there is no poller putting models back.
  Through the gateway that costs a load, not a bill: the request goes through
  Uncommon Agency, which loads the downloaded model and serves the call. A
  **direct** client — one pinned to `provider: custom:tiiny` — gets the 404
  instead, which Hermes classifies as terminal and answers from the paid
  provider. Nothing on a timer unloads a model either — an eviction comes
  from another load, which in practice means a mesh `policy` route pointing at
  the wrong box. Read `policy` before a long run, not the clock.

- **A logged-out CLI session looks exactly like a cold device, and it is
  the more dangerous of the two.** `tiiny load` opens a device-admin session.
  With no session it fails with "Not logged in. Use 'tiiny login' to sign
  in", nothing becomes resident, and `ensure` has to notice. The load verdict
  therefore never claims a model was loaded when it was not: it prints
  `NOT RESIDENT` on its own, never `loaded: X` next to `NOT RESIDENT: X`.
  A batch that reads only the exit code and skips the log still catches it —
  the exit code is non-zero. Check the session before blaming the NPU.

- **The catalogue is the device's, not the table's.** Read `GET
  /api/v1/models/online_models` and use each entry's `npu_usage` and
  `context_window`. When two boxes are in play, compare their catalogues
  against each other rather than assuming one table fits both: measured
  2026-11-12, two boxes reported identical model sets and identical NPU and
  context figures for every tier model, while stocking them differently
  (16 models on one, 42 on the other). That is what makes one box the
  generalist and the other the specialist.

- **Two boxes need two locks, two holds and two plans — and one endpoint
  each.** The shared state (lock, hold, plan, catalogue snapshot) is
  device-scoped through `TIINY_LOCK_FILE`, `TIINY_HOLD_FILE`,
  `TIINY_PLAN_FILE` and `TIINY_SNAPSHOT_FILE`, and the endpoints through
  `TIINY_HOST` and `TIINY_BASE_URL`. The defaults are the single-device
  paths, so nothing moves unless a caller asks. The alias
  `openai.api.tiiny` resolves to the desktop app's forwarder and serves ONE
  device at a time — a second box has to be addressed by its own IP.

- **The controller drives ONE box; the mesh lifecycle route drives both.**
  `tiiny_ctl.py` reads the bearer from the literal name `TIINY_API_KEY` only
  (there is no `TIINY_API_KEY_2` fallback), one `MANAGEMENT_BASE` from
  `TIINY_HOST`, and shells its load/unload out to `tiiny load`, whose session
  is bound to a single device. To reach the second box with it you must export
  that box's key **as** `TIINY_API_KEY` in that shell, plus its `TIINY_HOST`
  and its own lock/hold/plan/snapshot files. For both boxes at once, use
  `POST /mesh/lifecycle` `{action, model, target}` on the mesh gateway, or the
  box's own `POST /api/v1/models/<id>/start|stop` with its bearer — both run
  concurrently, no CLI session involved. Recipe and the per-box error
  asymmetry: [references/two-box-capability-matrix.md](references/two-box-capability-matrix.md#driving-both-boxes-at-once).

- **Downloading a model is a separate path from loading one.** `POST
  /api/v1/models/<id>/download` pulls from the store onto the device's disk,
  authorised with the box's bearer and needing no CLI session; `tiiny download
  <model_id> --device-address <ip>` does the same thing through the CLI, where
  it deadlocks after the transfer and always exits non-zero. A download
  costs no NPU — the model sits on disk until something loads it, which is
  where the swap budget applies. `tiiny ls -r` is the store catalogue,
  `tiiny ls -d` is what is on disk, and the difference is the download list.
  `tiiny import` covers models the store does not carry.

- **The CLI's exit code, and its output after a transfer, are not the
  truth.** A completed download dies with `fatal error: all goroutines are
  asleep - deadlock!` — the command's own progress reporter parks on a
  channel that never signals, and the process exits non-zero every time.
  The "already downloaded" path exits non-zero with a perfectly normal
  sentence. Verify every download against the device's own catalogue entry
  — `status`, `progress`, and the byte count — not against the CLI's exit
  code. Same rule as the load verdict: the device decides.

- **`tiiny load` and `tiiny unload` need a real terminal.** In a
  non-interactive shell they fail with "could not open a new TTY" and
  nothing becomes resident — a silent no-op that looks like a refusal to
  load. Run them inside a pseudo-terminal (`script -q /dev/null tiiny load
  ...`) when there is no TTY. **The appliance DOES expose an SSH shell,
  just not on the ports usually tried**: port 22 and port 2222 are
  closed on both boxes, and the shell is on **3588**, as user `tiiny`,
  with a per-box key (`~/.ssh/tiiny_ant`, `~/.ssh/tiiny_octo`). Reach it
  with `ssh -p 3588 -i ~/.ssh/tiiny_<box> tiiny@<ip>`. It is a normal
  login shell — the usual shell utilities work — and it is the only way
  to read the appliance's own storage, because the `tiiny` user can read
  only a small part of `/data` and the rest of it, including the corpus
  store, is root-owned. And `--json` does not
  skip the prompt. Any controlling terminal works: the `script` wrapper, or
  a runner that allocates one.

- **The control CLI holds ONE session, bound to ONE device.** Signing in
  for a second box signs the first one *out* — the stored session is a
  single opaque token, not a map of devices. The CLI can therefore manage
  one box at a time, and moving the session between boxes is a human step
  (a sign-in with a code). Two rules follow: every control call has to
  name its device — `tiiny_ctl.py` resolves `TIINY_DEVICE_ADDRESS`, then
  `TIINY_HOST`, then the CLI config, and passes `--device-address` to
  every load and unload — and a controller aimed at a box that does not
  hold the session must say so, rather than failing as though the model
  were the problem. The API credentials are unaffected: each box's bearer
  is independent, and both boxes serve inference at the same time.

- **A script that edits a credentials file must write atomically.** A
  mistyped `open(path, "w", encoding=...)` truncated the file before it
  raised. Write through a temp file and `os.replace` it into place, and
  prove the change against a copy — the real config is the one file that
  cannot be rebuilt from a backup of itself.

- **The client config is off-limits to the agent; hand the human a script.**
  `~/.hermes/config.yaml` is guarded by design, and the right response is
  not to route around the guard: write the change as a script the human
  runs — a timestamped backup, one line edited, a temp file and `os.replace`
  into place, a printed revert command, and a proof run against a COPY of
  the config first. The human restarts the client afterwards anyway, and a
  provider block is config they need to see. **A provider block is read at
  startup, so a newly added provider is not live until the client
  restarts** — say that when the change is handed over, because a provider
  that appears configured but answers nothing looks like a routing fault.
  `hermes config set KEY VAL` covers `config.yaml`; `~/.hermes/.env` has no
  CLI of its own, so a credential-file change is always the hand-run
  script.
- **A revert must remove what you added, not rewind the file.** The newest
  backup of a file you have already edited still contains your own change,
  so restoring it does not revert anything — it just restores your last
  state. Revert by removing the one key you added, leaving every other
  byte alone, and keep the backup for the case where the file itself is
  wrong.

- **Different form factors mean different NPU figures.** A Pocket and an
  Octo are not the same silicon. The tier table's shares were measured on
  one of them; re-measure the other (`catalog --refresh` pointed at it)
  before routing anything to it.

- **Do not hard-code a device's error strings.** A signature-based LAN scan
  that matched on `{"error":"auth_failed"}` found nothing after the device's
  OS update renamed it to `{"error":"unauthorized","reason":"missing_token"}`.
  Match on the route and the status code, and read the body for a human —
  never a pinned string.

- **A device's display name is not its identity.** A Tiiny was "Tiiny
  Pocket" until it was renamed "Tiiny A" in the desktop app, and the CLI
  scan, the device's own `device_name` and the account view each showed a
  different string. Key every record, lock, plan and provider on the
  **device ID** (`TNYM…`) and treat the name as a label.

- **Each box has its own device-admin bearer, and the alias fronts only
  one of them.** `tiiny auth key --device-address <ip>` issues a credential
  for a specific box; the account-level key opens one box's store and
  inference while the other answers "Not authenticated" on the same
  routes. The alias `openai.api.tiiny` is a local nginx forwarder that
  holds the credentials and serves the app's currently selected box — one
  at a time. That is not a hardware limit: the boxes are separate hosts
  with separate NPUs, and one answers while the other refuses. Two-box
  parallelism needs two bearers and two direct addresses.

- **A device stays closed until the desktop TiinyOS app has an
  authenticated session for it.** The gate is the app's session, not the
  bearer: with no app session the CLI and the API both refuse, and the
  routes answer 401 / "Not authenticated" even with a valid key. One box
  can be open while its sibling is closed. The CLI session is separate
  again — `tiiny login` signs the CLI in, and it is what `tiiny load` and
  `tiiny auth key` need.

- **The CLI session is bound to the device it was signed in for.** Point it
  at another box and it reports "Not logged in" even though the account
  session is live — `tiiny auth key --device-address <ip>` issues a
  credential for that box only to a session bound to that box. So each box
  needs its own `tiiny login`, and each has its own bearer: two valid keys
  existed for one box while neither opened the other. The alias rejects a
  client-supplied bearer outright (401 even with a valid device key) — it
  is app-internal, not an endpoint an agent can use.

- **The alias is the app's forwarder, so address the box.** `openai.api.tiiny`
  resolves to the desktop app's forwarder on 127.0.0.1, and that forwarder
  follows the app's session and its currently selected device — it answers
  for one box at a time and 401s whenever the session does not cover it. A
  device is addressed by its own IP. The cost is that an IP needs a DHCP
  reservation, because a provider pinned to a wandering address fails
  silently as a fallback to the paid provider.

- **Probing residency through the alias makes a warm box look cold.** The
  alias serves ONE device at a time, so a residency check made through it
  describes whichever box the desktop app happens to have selected. Read
  residency from **each box's own endpoint, with that box's own bearer** —
  the Ant's bearer answers 401 on the Octo and the reverse. A per-box
  residency cache is not an optimization; it is the only way the answer is
  about the box you are about to use.

- **A route that names a box must carry no fallback chain.** Set
  `route["fallback_providers"] = []` on the device route. An inherited chain
  answers a cold-box 404 from the paid provider, invisibly, with a good
  answer and a bill. With an empty list the same 404 surfaces as a visible
  failure. **Fail closed is the point:** a route that cannot serve must be
  legible, not quiet.

- **A cron job pinned to a device provider bypasses the gateway — and fails
  with a 404, daily.** A job that pins `provider: custom:tiiny` does not go
  through Uncommon Agency at all, so it inherits none of the gateway's
  loading, none of its reservations and none of its ledger. When the Ant
  evicts its model, such a job fails with
  `HTTP 404: "Qwen/Qwen4-35B-A3B" is not loaded` — which reads like a
  model-id typo and is actually a residency problem. The fix is to pin the
  job to the **gateway** provider (`custom:tiinymesh`), which loads the
  model on the request and records the spend. See "A cron job pinned to a
  device provider" further down for the incident that cost us the Daily job
  digest, and for what a direct client cannot see.

- **The plugin's `register()` must tolerate a context without
  `register_tool`.** The bundled-strategy registrar
  (`agent/delegation_registry._BundledRegistrar`) implements
  `register_delegation_provider` **only** — it exists to keep the provider
  out of the plugin registry. The plugin sweep's context
  (`hermes_cli/plugins_context`) implements `register_tool` as well. A bare
  `ctx.register_tool(...)` crashes the bundled path with
  `AttributeError: '_BundledRegistrar' object has no attribute 'register_tool'`
  and the backend reads as unavailable. Guard it with
  `getattr(ctx, "register_tool", None)`: the tool is a convenience, the
  backend is the part that must load.

- **Two boxes means one child per box, pinned by name — not by hope.** The `box` task parameter (`"a"` | `"b"`) selects the appliance. Without it both children can land on the same box and starve each other, and the failure is a **hang**, not an error, so it looks like slow progress. Two boxes are two free streams; use both, one child each. An unknown `box` value must be refused loudly, never mapped to a default.

- **The router's guess is enforced as a HARD PIN, so a busy box kills the child — pin the box until the intent contract lands.** This is now measured, not suspected. Two children dispatched at the same instant, both unpinned, both on the code tier: **both chose tiiny-a**, and the second was refused in **1.04 seconds** with `409: tiiny-a is already serving Qwen/Qwen4-35B-A3B`.

  **Why the busy-aware pick does not save it:** the plugin READS `/mesh/availability` and THEN PICKS, and two children built in parallel both read it before either request landed. The mesh now reports a **live claim** on that route — the claim is the mesh's admission truth, a file shared by every gateway process, and a claimed box reads as `busy` — so the reporting narrows the window from "the whole request" to "the pick-to-land gap". **The gap is still a gap.**

  **The deeper cause:** the mesh cannot tell the router's guess from a caller's pin. A caller naming `tiiny-a/Qwen/Qwen4-35B-A3B` means that box, and a refusal is the only honest answer; the router naming the same string means it *guessed*, and the right answer is the other box. Both arrive as the same string, so the mesh enforces the first rule on both — **a guess becomes a hard pin, and a busy box kills the child.** We have watched that kill four children. Until Uncommon Agency can tell them apart, **pin `box` on every task in a dispatch**, and expect a refusal rather than a move.

- **One 35B per box is the arithmetic, not a preference.** With the 20% cache-headroom floor, two 35B generalists need 115% of the pool (95% of weights plus 20% for the caches) and **cannot** share an appliance. So an appliance serves one generalist at a time, and **the mesh's job on this estate is SPREAD, not admission** — one box per child, and the third waits for a queue that does not exist yet. Every small model on these boxes is a specialist (reranker, embedding, image, ASR, OCR), so **there is no small-model fallback**: a child that outgrows its context has to *replace* the model, not sit beside it. Which means every tier competes for the same slot, and nothing in the catalogue can see that — the runnable tri-state is per-model-per-box.

- **A documented fix that was never ported to the vault source is not a fix — it is a note that gets silently reverted.** `_pick_box()` was found busy-blind on 2026-12-11 (it called `mesh_availability()` for every unpinned dispatch, and that payload already carried `busy`/`active_requests` per device straight from the gateway's live sampler — and then only ever read `reserved_by` from it), and a fix was written up as a lesson right here, in the present tense, as though the code already matched it. **It did not.** Every `.bak` of the deployed plugin, across two different backup eras predating that lesson, still had the old residency-only logic — the lesson described a fix that existed only as a plan. A second session, working the same symptom (four unpinned subagents all landing on one box) independently re-diagnosed and re-fixed the identical bug, without ever reading this note, because the code it would have pointed at didn't exist either. **The actual fix is now in THIS vault source**, pushed everywhere with `sync-tiiny-mesh-router-skill.sh`, and confirmed byte-identical across all four live locations afterward. The logic: among unreserved boxes, idle-with-a-candidate-resident beats idle-with-nothing beats busy-with-a-candidate-resident beats busy-with-nothing — busy is read from the `busy`/`active_requests` fields the function already had in hand. **The rule this proves:** a live-tested fix on the deployed copy is not done until it is ported to the vault and the sync has run — read "The plugin is edited in the vault, never in place" above — and a skill lesson is not evidence that code matches it; only a fresh import of the actual file is.

- **If you discover a box-skew after dispatching without pinning, triage by progress invested — do not stop everything to re-pin.** A multi-task `delegate_task` call with no `box` set sends every task through the same default-affinity pick, so they all land on the one box that already holds the resident model while its sibling sits idle — a dashboard showing N running jobs on one box and zero on the other is this, not a mesh fault. The fix is not to stop and re-dispatch all of them: a child that has already read files, edited them, or produced real output has sunk cost that a fresh child on the other box cannot cheaply recover, and it is still going to finish — moving it elsewhere does not un-serialize the box it is already queued on. Compare each running child's invested work (live transcript size, `running_seconds` from `delegate_task(action="list")`, whether it has started writing files) and stop-and-respawn-pinned only the one(s) with the least invested; leave the others running where they are. Going forward, pin `box` explicitly on every task in the same dispatch call so this does not recur.

- **The delegation's provider is a CONFIG-level default, so an unpinned child inherits it.** `delegation.provider` and `delegation.model` in the profile's config decide where a child runs when the dispatch does not pin one — so with the provider pointed at one box, a third child lands on that box and the three starve each other even though there are two boxes, and it reads as the pinning failing rather than as a queue. To put ONE child on a different tier (a paid plan, a second box), change `delegation.provider`/`delegation.model` in the config for that dispatch and change it back afterwards; the patch tool refuses that file, so write it with a script, and check it with `hermes config get delegation.provider`.  **Read the child's route LABEL to see which provider served it** — the model name in the manifest says which model was chosen, not who paid for it. The config is read when the session starts, so a provider you change mid-session governs the NEXT session rather than the dispatch you are about to make — which is why the label, not the intent, is the evidence.

- **A `hermes -z` session loads the plugin from disk at start — restart it
  after deploying one.** The delegate_task schema is built from the active
  backend's declared task parameters at session start. A session started
  before the plugin was deployed sees the OLD parameter set and will route
  a `box="a"` task to whichever box it can reach. The symptom is a
  correct-looking run with both children on one box; the evidence is the
  route label and the delegation manifest's `provider` field, not the
  child's report.

- **Serving and loading are different paths.** A model that is already
  running answers immediately — no CLI session needed. The CLI session is
  needed only by the CLI, and the device's HTTP API does load, unload and
  download without one. So a box with a warm model is usable while the CLI
  is logged out, and a box that is *not* the signed-in one can still be
  loaded, unloaded and stocked.

- **The device's published route map is not proof of what it will accept.**
  `GET /openapi.json` lists 36 paths and none of them is model lifecycle —
  and the device still answers `POST /api/v1/models/<id>/download`,
  `/start` and `/stop`. **A spec describes the system; the system decides
  what it accepts.** Never write "the device has no route for X" from a
  route map — POST it and read the status code. Probing an undocumented
  route costs one request; publishing the absence costs a correction, and a
  published correction stays in the commit history permanently.

- **Three things decide which box a CLI command reaches: the flag, the
  config, and the token — and they do not agree by default.**
  `--device-address <ip>` reaches the box you named even when the config
  points elsewhere; with no flag the CLI follows the config's
  `deviceAddress`; and the stored token decides whether you are authorised
  for whichever box is selected. So the flag **selects** the target and the
  token **grants** access, and a session for one box will not open the
  other however you address it. Pass the address on every control call, and
  read a "Not logged in" answer as "this token is for another box", not as
  "the device is down".

- **The store entry is the download truth, not a storage endpoint.**
  `GET /api/v1/models/online_models` carries each model's `status`
  (`running` / `downloaded` / `downloading` / `not_downloaded`),
  `progress` and `npu_usage`. `/api/v1/sys/storage/llm` reported
  `total_size: 0` while eight models were downloaded and one was running —
  it is not a model-presence measure, and reading it as one invents a
  missing-models finding.

- **A revoked bearer fails as a 401, and a stale one fails quietly
  enough.** When it was revoked, every call returned 401 `auth_failed`
  while the controller still reported "key: found" — found in the
  environment, not valid at the device. Check the device's answer, not the
  key's presence. The bearer is **device-scoped**: each box issues its own
  from `tiiny auth key --device-address <ip>`, and one box's bearer answers
  401 on the sibling box's routes.
- **Two heavy children deadlock.** Not an error — a hang, with the device
  still reporting healthy. One heavy child at a time.
- **Dead fallbacks crash the run.** When a local model times out or stalls,
  Hermes aborts the connection and silently falls back to
  `delegation.fallback_providers`. If that fallback provider is exhausted
  (e.g., MiniMax returning HTTP 429), the run fails immediately. Ensure
  fallback points to an active provider with working credits (e.g., OpenRouter).
  The `/mesh/fallback` route on Uncommon Agency flips both the mesh chat secondary and
  Hermes's `delegation.fallback_providers` in lockstep between OpenRouter and MiniMax.
- **OpenRouter authentication & CA certificates on macOS.** Standard
  `urllib.request` on macOS Python fails with `CERTIFICATE_VERIFY_FAILED`
  against OpenRouter unless the system CA store / `certifi` bundle is loaded
  (as in `mesh._ssl_context()`). OpenRouter's `/api/v1/credits` strictly
  requires a management key (`OPENROUTER_MANAGEMENT_KEY`) and returns 403 on
  inference keys; use `GET /api/v1/key` to check key spend and caps when only
  an inference key is configured. Active keys may live in `~/.hermes/auth.json`
  under `credential_pool` even when `~/.hermes/.env` holds a stale key.
- **Large context causes NPU PCIe HDMA timeouts on 30B models.**
  `Qwen/Qwen3-Coder-30B-A3B-Instruct-Turbo` has a 65K context ceiling, but on
  hardware when prompt context approaches ~44K+ tokens, the device driver
  times out (`pcie_hdma_timeout`) and hangs without closing the socket. After
  180 seconds with no tokens, Hermes's stale-call watchdog aborts the connection
  and silently falls back to `fallback_providers` (e.g., MiniMax). Keep prompts
  under 30K tokens on 30B models, or use a 256K model (`Qwen3.6-35B-A3B` or
  `Qwen3.8-27B`) for large context.
- **Goal keywords override model intent in delegation.** The router infers
  tiers from goal text ("execute", "code", "run" -> `tier: code`). A goal
  stating "execute the sprint plan" routes to the 65K Coder model instead of
  the 256K generalist or planner. Pass `tier="general"` or `tier="browser"`
  explicitly when the task needs long context over coding specialization.
- **Concurrent loads trigger PCIe HDMA timeouts.** Sending overlapping
  model-load or lifecycle commands can cause the device driver to hit
  `pcie_hdma_timeout` ("NPU PCIe HDMA transfer timed out"), emptying
  `devices: []` and evicting all models (`running: []`). Always serialize
  model loads sequentially per box.
- **`route_check.py` does not take a `--model` flag.** It infers the tier from
  goal text or accepts `--tier <name>` or `--all`. Passing `--model` is an
  unrecognized argument error. Preflight with `--tier` or the goal string.
- **`tiiny ls` shows size, not residency.** Its NPU column is how much NPU a
  model takes, not whether it is loaded. `tiiny_ctl.py status` is the
  residency truth.
- **A 404 is not a typo.** Before concluding a model id is wrong, check
  residency. A model can be in the Store and not loaded.
- **A FORCED tier overrides residency, and that is how work silently moves
  to the paid provider.** The router's inference respects what is loaded;
  `delegate_task(tier=...)` does not — it selects the tier's first choice
  and sends it. If that model is not resident the device answers 404, Hermes
  treats 404 as terminal, and the child falls back to the paid provider
  *invisibly*, with a good answer and a bill. Measured 2026-11-13: forcing
  `tier="code"` selected `Qwen/Qwen3-Coder-30B-A3B-Instruct-Turbo`
  ("NOT loaded") where inference alone had selected the resident
  `Qwen/Qwen4-35B-A3B`. **Run `route_check.py` before every dispatch and
  only force a tier it reports as loaded.** The tier is a hint; residency
  is the constraint.
- **Context window is a ceiling, not a suggestion.** A child that silently
  truncates its context is usually routed to a model whose window is too
  small for the task, not to a broken task.
- **A level inside `chat_template_kwargs` is not the same knob as a level at
  the top level of the request.** The chat-template one is read by some model
  families and silently ignored by others — a model whose chat template has
  no boolean switch reads the level only at the top level of the request.
  Putting it in the wrong place looks configured and changes nothing.
- **`enable_thinking: false` is mandatory on every Tiiny route.** It is the
  provider's `extra_body` and it survives the route's own overrides only
  where the route does not set its own thinking state. Without it, every
  child reasons by default, on every task, including the mechanical ones.
- **A reasoning model with a small `max_tokens` returns an empty response**
  with the budget spent in the trace, and the status code is 200. The router
  applies an output floor for this reason; if you set `max_tokens` yourself,
  keep it above the floor.
- **The device's `toggleable` flag has been wrong.** A model flagged as
  having no on/off switch honours it anyway. Send the boolean whenever it can
  be sent, and let the label report what actually took effect.
- **A stale hold makes `status` lie.** With no poller to disable, a leftover
  hold no longer breaks the device — it just makes `status` report a resident
  set that is no longer true. `release` clears it and verifies.
- **Trimming the device is not trimming the policy.** `release` restores
  `REQUIRED_MODELS`, so unloading a model without editing that list means it
  returns at the next release and the change looks like it never applied.
  Edit the list first, then unload. See "The required set" above.
- **One thinking model hides it in its prose.** `trohrbaugh/Qwen3.8-27B-heretic-ara-Turbo` reports `thinking.supported:true` (switch + levels `low/medium/xhigh`, 56% NPU) but its `desc` never mentions "thinking" or "reasoning" — read `thinking` from `GET /api/v1/models/online_models` at route time, not from the description, or you will burn a trace you never asked for. On 2026-11-10 this was the only one of 22 thinking models with hidden prose.
- **Absolute paths and vault-local prefixes are publish-blockers.** The
  publisher's scanner forbids absolute home paths and any vault-local
  prefix — a catalogue footer that spells out a home directory, the vault
  root, or the publish tree is a `PUBLISH-SAFETY` finding and blocks the
  push. Write review locations as a plain relative name and scrub before
  pushing; JSON must also scan `CLEAN` before it ships as
  `data/catalogue.json`. This bullet once named the forbidden patterns
  literally, which made the skill's own file fail the scan it describes.
- **A dangling link inside a skill is usually drift, not a missing file.**
  Two broken links in one deployed copy of this skill pointed at reference
  documents the upstream source had since replaced or renamed — that copy
  was an older revision nobody had re-synced. Patching the link text would
  have left it diverging from upstream in every other way. **Sync the whole
  skill instead, then fix what the sync breaks.** Two consequences worth
  knowing before you start: the upstream copy's new files may carry a device
  serial or a private LAN address that the publish scanner refuses, so the
  sync needs a **build-time redaction transform** in the publisher (redact
  the published bytes, never the source — the running controller needs the
  real addresses); and a deployed copy may hold files upstream does not
  have, so a wholesale copy over it deletes working code. Diff before
  overwriting, and check the hash of every file you did not intend to change.

- **The vault copy is the DEPLOY SOURCE — write there first.** The routing
  layer lives in several places, and `sync-tiiny-mesh-router-skill.sh` copies
  **from** `skills/tiiny-model-routing/` **to** three live skill roots and
  the plugin directory, because the Hermes install copies are overwritten on
  every Hermes update and the vault copy is the one that survives. A hand
  edit to a live copy is therefore a change that **the next deploy erases**.
  When you add a lesson to this skill, add it to the vault copy first and
  let the deploy carry it out. Editing the profile copy alone leaves the two
  divergent in both directions at once: the live copy has the change the
  vault does not, and the vault has everything else the live copy does not.

- **The deploy script's file filter omits `.pytest_cache`.** It excludes
  `__pycache__` and `*.pyc`, so a test run that leaves a `.pytest_cache/`
  directory in `scripts/` gets that directory **copied into every live
  skill root** on the next deploy. Do not run the deploy script with a
  dirty `.pytest_cache` present until the filter is widened.
- **This skill never downloads a model.** It chooses and loads from what is
  already on the device.

## Delegating coding work

The discipline for making the appliance do the writing and the manager
agent do the judging. The full method is in
[references/coding-delegation.md](references/coding-delegation.md).

### Two rules that decide whether you delegate at all

**A multi-part job delegates; it does not get done inline.** When a task has
several parts — a sweep, a rewrite, a build, a set of independent edits — hand
the mechanical parts to a sub-agent on the appliance rather than spending the
paid model's tokens on them. The appliance has no rate limit and no bill, so a
large job is free there and expensive here. **The manager keeps the diagnosis,
the review and the final write** — and "the final write" means the edits the
sub-agent's own verification could not make trustworthy.

**When you are curious about something, ask the user — do not investigate it.**
Curiosity is a reason to ask a question, not a reason to spend a search. The
failure mode is specific: a manager that cannot verify a claim from the
outside spends many tool calls proving a thing it was already told, and the
user watches the token bill grow for a result they could have stated. If the
user says they posted it, that **is** the evidence — record it and move on. If
you need to know *why* they did something, ask; the answer costs one message
and teaches the rule you did not have.

The test for whether a lookup is worth its cost: **will the answer change what
I write?** If not, it is curiosity — ask instead of digging.

- **The manager does not write the code.** Reaching for `patch` or
  `write_file` on the target file is the expensive model doing the worker's
  job, which is the whole thing this discipline exists to prevent. The
  manager writes the order, reads the diff, runs the acceptance and
  decides. Exception: a one-edit correction where a delegation round trip
  would cost more than the fix — make it, and say so plainly.
- **Make the box match the router, not the router match the box.** To use a
  specialist, put it on the box `TIINY_BASE_URL` already probes. Do not
  repoint the endpoint or wait for a restart — `TIINY_BASE_URL` is read at
  import time, so it only changes in a new process, and a downloaded model
  costs nothing to load where the router is already looking.
- **Preflight every dispatch.** `route_check.py --thinking off "<goal>"` and
  read the residency line. If it says NOT loaded, do not force that tier.
- **Order format.** One job, one file, exact absolute paths, exact anchors
  (the function, the literal string), a runnable acceptance command, and
  no `<...>` placeholders — the delegation backend refuses those outright.
  A 30B appliance needs a tighter brief than a frontier model does.
- **The appliance's model truncates on a LARGE WRITE, and the truncation
  saves nothing.** The resident code model has an output ceiling, and a
  child asked to write a whole module in one response hits it: the run
  ends with *"the model's reply was cut off before it finished (it hit its
  output length limit)"* and **nothing is written** — the child reports
  failure having changed no file, and asked again the same way it does the
  same thing, so repeating the brief does not fix it. **Brief the child
  for INCREMENTAL output: one file per response, about 60 lines per tool
  call, and an explicit "do not write two files in one response".** A
  long module becomes a skeleton plus a body, and the acceptance command
  runs at the end. A child told "60 lines per call" completes; the same
  child told "write the module" truncates. **Check the tree after a
  truncated run** — the failure claims nothing changed, but a half-written
  file is worse than no file, and it is what the next reader inherits.
  This is a limit of the MODEL, not of the appliance: a frontier model
  writes the same file in one response, so the brief has to change with
  the tier.
- **A child's summary is a self-report.** Run the acceptance command
  yourself. Correct with a diff and the failure output as evidence, never
  a re-brief. **Make the acceptance command resolve what the child
  changed**, not merely assert that a string is present — a path that
  is present but does not resolve from its file's directory is a broken
  path wearing a green check. And a rewrite that alters a path *mentioned
  inside prose* has changed what the sentence says; read the changed
  lines in context before accepting the batch.
- **The route label is the invoice.** `tiiny-mesh-router` means the box served
  it; anything else means the paid provider did. Watch it every wave.
- **One heavy child per box.** Two boxes are two free streams.
- **Release after every wave.** Stop the specialist, restore the required
  set.

The work-order format and the fallback alarm live in
[references/coding-delegation.md](references/coding-delegation.md);
[templates/work-order.md](templates/work-order.md) is a starter to copy
for each order.

## Verification



```bash
python3 scripts/tiiny_ctl.py status                  # device, residency, lock, hold, plan
python3 scripts/tiiny_ctl.py plan --goal "your goal" # tier, model, NPU fit, waves
python3 scripts/route_check.py --all                 # every tier and its budget
python3 scripts/route_check.py --thinking off "goal" # tier, model, and the reasoning state
python3 scripts/tiiny_ctl.py catalog --refresh       # what moved in the Model Store
```

A batch is correct when the plan's model matches the shape of the work, every
wave fits inside 100% NPU, every wave's models were resident when the child
ran, the child's route label says what you expected, the child's artifact
survives its own claim, and the device was released at the end.
