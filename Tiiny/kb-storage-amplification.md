# Tiiny Knowledge Base — The ~42 MB Per-Source Storage Cost

**A data sheet for the Tiiny community.** Measured on two Tiiny appliances on
2026-12-08. Everything below is reproducible with `df`, one small upload, and
the appliance's own storage endpoint — no root, no special tooling.

---

## The finding in one line

**Every source you add to a Tiiny knowledge base costs about 42 MB of the
appliance's disk — whether the file is 120 bytes or 720 KB.**

The cost is a fixed per-source floor inside the KB service, plus a small
per-chunk increment. It is not proportional to the content. Capacity planning
that counts bytes of text will be wrong by three orders of magnitude.

**And the appliance's background consolidation stage stopped draining after
2026-12-04/05 on either box we measured** — which is why none of that space
comes back when you delete a source. That second finding is covered
[below](#why-it-does-not-shrink-the-background-stage-stopped-draining).

---

## Is it the container's block size, or the database's?

**Neither, in the ordinary sense.** It is the database's per-source structure —
but the database does not have a "block size" you can tune. The arithmetic
rules out filesystem rounding entirely:

```
KB data volume:  ext4, block size 4096 B, fragment size 4096 B
same physical device mounted at:
    /data                      (host)
    /data/backend/webapp/mnt   (host, webapp data mount)
    /app/lancedb_data          (inside the KB container)

A source creates 13-14 inodes. Worst case block-tail padding:
    46 inodes x 4096 B = 188,416 B = 184 KB = 0.45% of 42 MB
```

There is no separate container filesystem with its own allocation unit, and
even the most generous padding assumption accounts for less than half a
percent of the observed growth. Ordinary filesystem rounding cannot produce a
fixed 42 MB cost. **This is ruled out by arithmetic, not by inference.**

---

## The controlled measurement

Run on an idle appliance so background compaction does not contaminate the
numbers:

```
Source      Raw bytes   Chunks   Disk added   New inodes
---------------------------------------------------------
tiny             120        1      +41.9 MB         14
mid           36,000       38      +42.4 MB         14
large        720,000      750      +51.8 MB         46
```

Fitting those three points:

```
disk added  =  41.9 MB  +  13.2 KB per chunk
```

The one-chunk and 38-chunk points land on that line exactly. The 750-chunk
point is the only one that shows the chunk component (13.2 KB x 750 = ~10 MB).

**Marginal cost — three identical sources, loaded one after another:**

```
probe-m0.txt   2,400 bytes, 3 chunks  ->  +42.0 MB
probe-m1.txt   2,400 bytes, 3 chunks  ->  +41.9 MB
probe-m2.txt   2,400 bytes, 3 chunks  ->  +42.0 MB
```

The second and third source cost the same as the first. So this is **not** a
whole-table rewrite, and it is **not** quadratic in the number of sources.
Each source pays its own fixed ~42 MB.

---

## It does not matter which upload route you use

| Route | Endpoint | Keeps the original file? | Disk added |
|---|---|---|---|
| Legacy | `/kb/upload` | yes | +41.9 MB |
| Typed | `/kb/add-batch` | **no** | +41.9 MB |

The typed route stores no original file at all and still costs the same, so
there is no way to dodge this by choosing a different API path.

---

## Where the bytes land, and when

**The appliance's own accounting agrees.** Every measured byte of growth shows
up in its `System` storage line. The `LLM`, `Agent` and `Other Dockers` lines
do not move at all.

A second, independent check — comparing the idle appliance's `System` line
against the loaded one:

```
Tiiny A   (idle)    System =  36.1 GB      32 sources
Tiiny B   (loaded)  System = 335.7 GB    7,405 sources

difference: 299.6 GB over 7,373 sources  =  40.6 MB per source
```

That is within 3.3% of the controlled 42.0 MB, from a completely different
measurement path. (The two boxes carry different base system state, so this
corroborates the controlled result rather than replacing it.)

**When it happens:** the full cost is present about 15 seconds after the source
is finalized, at which point the appliance reports `vectorize_status=success`
and `finalized=true`, with the later "dream" stage still queued. The allocation
happens at **finalization/vectorization**, not in the later background pass.
An upload that is never finalized costs nothing.

---

## Deleting a source does not give the space back

`POST /kb/delete-memory` returns HTTP 200, removes the source record and its
passages, and the source count returns to its baseline. The physical bytes
stay on the disk.

```
6 probe sources deleted, all HTTP 200
physical residual:  +136,519,680 B  (round 1)
                    +126,136,320 B  (round 2)
                    ------------------
                    +262,656,000 B  ~ 263 MB
```

Twelve candidate maintenance endpoints were probed on the public API —
`/kb/compact`, `/kb/vacuum`, `/kb/snapshot`, `/kb/optimize`, `/kb/gc`,
`/kb/cleanup`, `/kb/maintenance`, `/kb/stats`, `/kb/capacity`, `/kb/du`,
`/kb/storage` (all 404) and `/kb/sources/stats` (405). **No public endpoint
exposes a compaction or vacuum operation.** Treat deletion as a logical
delete; do not plan on the disk shrinking.

### What is left behind: the derived rows survive their source

The appliance keeps a table of derived memory rows beside the source index.
On the box where we deleted six probe sources, that table still holds rows
for files that no longer exist:

```
                       memory rows    live source files
Tiiny A                    42,988                    32
Tiiny B                    76,259                 7,592
```

Tiiny B's rows track its live sources — roughly ten per source, which is
the chunk count of a typical web page. Tiiny A's do not: **43 thousand rows
behind 32 live files.** In a 3,000-row sample, 221 of the 252 distinct
filenames referenced were files with no live source, including dated files
from November and early December.

```
most-cited files with no live source
   devdocs-bash-001.txt          229 rows
   2026-11-13.txt                 63 rows
   ... 219 more
```

So deletion removes the source record and its passages, and leaves the
derived rows behind. This is the same shape as the 263 MB residual: the
logical delete happens, the physical footprint does not go with it. It is
also the direct answer to "does the background stage reclaim space?" —
that stage *produces* these rows, so it is not the thing that removes
them.

### Why it does not shrink: the background stage stopped draining

There is a second, later stage in the appliance's ingest pipeline. Every
source carries a `dream_status`, and on both appliances we measured, the
sources still queued have been queued since 2026-12-04/05 — while the
sources themselves vectorized and finalized normally.

The stage itself is not dead. It ran, and it ran for hours:

```
              dream successes   first success              last success
Tiiny A             31           2026-12-04 00:31          2026-12-04 02:05
Tiiny B            413           2026-12-04 23:00          2026-12-05 05:01
```

Tiiny B drained 413 sources over a six-hour window — roughly 1.1 sources
per minute — and then stopped. On both appliances the work that arrived
after that window never drained:

```
                last dream=success      oldest still queued
Tiiny A         2026-12-04 02:05        2026-12-05 10:43   (78 h)
Tiiny B         2026-12-05 05:01        2026-12-04 16:13   (97 h)
```

7,159 of Tiiny B's 7,572 sources are still queued. 7,157 of them have
never been attempted at all — their attempt count is zero. The stage is
not failing on them; it is not picking them up.

The appliance's own `GET /kb/health` says why, in its own fields:

```
b_maintenance.status              "slot_missing"   (repaired: false)
non_served_slot_state.valid       false
non_served_slot_state.errors      ["slot directory is missing: B"]
local_snapshots.last_result       {"status": "skipped", "reason": "peak_cap_exceeded"}
local_snapshots.last_success_night "2026-12-03"
```

We confirmed the stall on a current appliance, not just from the history:
with 397 GB free and no load, an upload followed by `POST /kb/finalize`
returns HTTP 200, flips `vectorize_status` to `success`, sets `finalized`
true — and `dream_status` stays `queued`. We watched one probe for a full
25 minutes on that idle box; it never moved off `queued`. Every
maintenance, compaction, dream and snapshot path we probed returns 404 or
405, so there is no public way to re-arm it.

**This is the most likely explanation for the 263 MB that survived
deletion.** With no consolidation stage draining, deleted sources and their
per-source structures stay resident. The ~42 MB is still charged at
finalization — before this stage — so the stall does not create the cost;
it is what stops the cost being reclaimed.

**One correction to an earlier reading of this.** We first concluded from
a single 25-minute probe that the stage had never run at all. The full
census of both appliances shows otherwise: 413 sources on Tiiny B and 31
on Tiiny A did complete, on 2026-12-04/05. The accurate statement is
narrower and more useful — the stage ran, it stopped, and work queued
since then has not drained. That is also why a single probe is not
evidence about a stage with a multi-hour duty cycle.

**Check your own box.** `GET /kb/health` is the only public signal. Look
at three fields, and treat any of them being wrong as a maintenance
problem to raise with the vendor:

| field | healthy | what a stall looks like |
|---|---|---|
| `b_maintenance.status` | `ok` | `slot_missing` |
| `non_served_slot_state.valid` | `true` | `false` |
| `local_snapshots.last_result.status` | `success` | `skipped` |

While the stage is stalled, a per-source cost accumulates with nothing
consolidating it, and deleting sources does not give the space back.

---

## What this means for planning

**Cost per source: ~42 MB, plus ~13 KB per chunk.** Use 42 MiB (44.0 MB) per
source as a conservative planning allowance.

```
A corpus of 7,618 short web pages
    text in total            65.7 MB
    at the measured rate      ~320 GB      (42.0 MB per source)
    at the planning rate      ~335 GB      (42 MiB per source)
    amplification          ~4,900x
```

A 1,000-file corpus of small documents needs roughly 42 GB of appliance disk
even though the documents themselves are about 8 MB.

**Headroom is the whole margin.** A 994-file subset (8.6 MB of text) projects
to ~42 GB at the measured rate, or ~44 GB at the planning allowance, against
68.5 GB free — about 25 GB of headroom, on a partition that was already at
100% earlier in the same week.

**Do not plan a concurrent load at the idle rate.** While a load is actually
running, the marginal cost per source is roughly **twice to nearly three
times the idle figure**, because compaction churn overlaps with the write.
The best long-window measurement — nine samples over nine minutes on a
box under a live load — came to **74.8 MB per source cumulative**, with a
median window of 73.9 MB. Shorter samples on busier boxes read higher:
73-89 MB per source under moderate churn, and 99-111 MB per source on the
busiest. The 42 MB number is correct for an idle appliance and is the right
planning figure for a healthy one; it is the wrong number to budget
against while the box is already loaded.

That difference decides whether a load finishes. With 652 files left and
56.7 GB free on the box we were loading into, 42 MB per source needed 27.4 GB
and finished comfortably; 99 MB per source needed 64.8 GB and would have
run the partition out of space roughly 80 files from the end — failing with
the same HTTP 507 that the measurement started from. **If you are loading
into a box that is already busy, either reclaim space first or spread the
corpus across appliances.**

**Not every byte of that growth is the source cost.** In the long-window
measurement, one interval grew 74 MB while *no* new source landed, and two
others grew almost nothing while sources did land. The background work
overlapping a load is charged to the same `System` line, so the
per-source figure is an average over an uneven signal — which is why the
short samples scatter and the long one does not.

**Deleting models on the box is the fastest lever.** That moved one appliance
from 160 MB free to 77 GB free — about 76 GiB reclaimed — which is more than
the entire remaining corpus cost. Removing models from the second box later
reclaimed about 139 GB more, taking it to roughly 193 GB free — enough headroom
for the remainder of that load at every rate we measured, including the
worst.

---

## How to measure this on your own box

Four commands, no root required, about two minutes.

```
# 1. baseline, in bytes (not human units)
df -B1 /data | tail -1
df -i    /data | tail -1

# 2. upload ONE small file — a few hundred bytes is enough

# 3. wait until that source reports vectorize_status=success

# 4. measure again
df -B1 /data | tail -1
df -i    /data | tail -1

# the difference in used bytes is the per-source cost
```

If your appliance exposes the storage accounting endpoint, the `System` line
there is a cleaner signal than `df` — it isolates KB data from models and
apps:

```
GET /api/v1/sys/storage
```

And to check the block size yourself, so you can rule out filesystem rounding
on your own hardware rather than taking our word for it:

```
stat -f -c '%s %S' /data
```

**Expected result on a Tiiny: roughly 42 MB added for one small source.** If
you see something materially different, that is worth reporting — the number
may vary with firmware or with how many chunks your documents produce.

---

## What is verified, and what is not

**Verified by measurement:**

- A source costs ~42 MB regardless of content size; a 120-byte file costs the
  same as a 36 KB one.
- The cost is a fixed floor plus ~13.2 KB per chunk.
- Filesystem block padding accounts for under 0.5% of it — ruled out
  arithmetically on a 4096-byte-block ext4 volume shared with the host.
- The typed route costs the same as the legacy route, with no original file
  stored.
- Every byte of growth lands in the appliance's `System` storage line.
- The allocation occurs at finalization/vectorization, before the later
  background "dream" stage.
- The marginal source costs the same as the first.
- Logical deletion does not reclaim physical bytes, and no public compaction
  endpoint exists.
- **The appliance's background consolidation stage stopped draining on both
  appliances we measured** — 7,159 of Tiiny B's 7,572 sources are still
  `dream_status: queued`, 7,157 of them never attempted, while
  `b_maintenance.status = "slot_missing"` and
  `non_served_slot_state.valid = false`. The stage is not dead: it
  completed 413 sources on Tiiny B and 31 on Tiiny A during a six-hour
  burst on 2026-12-04/05, then stopped. Confirmed by experiment on an
  idle box with 397 GB free: finalize returns HTTP 200, vectorization
  succeeds, and `dream_status` never advances.

**Not proven — and we are not claiming it:**

- **Which internal artifact** carries the cost. The KB's own data tree is
  mode-restricted to root on the appliance, so it has not been read directly.
  The candidates are a per-source table plus its vector index, a minimum
  LanceDB fragment allocation, a snapshot set (the health endpoint reports
  local snapshots enabled), or deferred compaction retaining deleted files.
  The evidence points at the database's per-source structure; it does not
  identify the file.
- **Whether the exact internal cause can change.** If the vendor confirms a
  tunable minimum fragment size, the cost could be configuration rather than
  structure. Nothing in the public API exposes such a setting today.
- **Whether it is uniform across all firmware and hardware revisions.** Two
  appliances of the same family agreed to within 3.3%.
- **That the stopped background stage is the whole of the 263 MB residual.**
  It is the strongest available explanation — deleted sources stay
  resident when nothing consolidates them — but we could not test it
  directly, because the stage cannot be re-armed without intervention on
  the appliance. A box whose stage was healthy would settle it.
  **What we can now say is narrower and firmer:** the derived rows for
  deleted sources demonstrably survive their source (43 thousand rows
  behind 32 live files on Tiiny A), so the footprint outliving the delete
  is a measured fact, not only a hypothesis. What remains unproven is the
  *size* of that footprint — whether it accounts for all 263 MB, or only
  part of it.

**One open question we could not reach without root:** whether the 263 MB
left behind by deleted probes is deleted data awaiting compaction, or
unrelated background growth. We are not claiming to know. The stopped
background stage we describe above is the strongest candidate for that
residual, and the orphaned rows show that at least some of the residual is
deleted data that outlived its source — but a box whose stage was healthy
would settle it, and we do not have one.

---

## For Tiiny's team

The reproduction steps above are deliberately root-free, because they have to
be — the KB service is loopback-only and its data tree is not readable by a
normal user. Anyone with root on an appliance can go one step further and read
the LanceDB layout directly, which would settle the "which artifact" question
in a single look.

The operational request is narrower and does not depend on the answer: **a
public way to reclaim space after deleting sources**, and **the per-source
cost stated in the documentation**, because right now an owner planning a
corpus load has no way to estimate it.

**A second bug, found the same way, and more urgent than the cost itself.**
On both appliances we measured, the post-finalize background stage stopped
draining on 2026-12-04/05 and has not advanced since. The stage is not
dead: it completed 413 sources on one box and 31 on the other during a
six-hour burst that day, and then stopped. The appliance says so
itself: `b_maintenance.status = "slot_missing"` with `repaired: false`,
`non_served_slot_state.valid = false` with
`errors: ["slot directory is missing: B"]`, and
`local_snapshots.last_result = {"status": "skipped", "reason":
"peak_cap_exceeded"}` with the last successful snapshot night on 2026-12-03.
The `b_maintenance` and slot-guard readings in `/kb/health` are themselves
3.6-3.9 days stale, so the maintenance worker has not re-armed since it
failed.

What this means for an owner: every source adds its per-source footprint and
nothing consolidates it; deleting a source does not give the space back; and
the queue behind the stage grows without bound. On the box we loaded into,
7,159 of 7,572 sources were sitting in that queue when we looked, and
7,157 of them had never been attempted at all.

Three things would help, in order:

1. **Re-arm the stage.** A slot-B rebuild and a way to force the stage to
   run — even an admin-only command — would stop the accumulation. There is
   currently no public or admin path we could find; every candidate
   maintenance, compaction, dream and snapshot endpoint returns 404 or 405.
2. **Surface the stall.** `/kb/health` already carries the three fields that
   reveal it. An owner watching the appliance UI, or a simple warning on
   those fields, would know to raise it before the disk fills.
3. **Document the per-source cost.** ~42 MB per source, independent of file
   size, is the number a corpus plan needs, and it is not in the docs.

---

## Related

- [`api-surface.md`](./api-surface.md) — the API map: the
  `/kb/*` endpoints, the `/api/v1/sys/storage` accounting endpoint, and the
  upload routes compared here
- [`api-call-logging.md`](./api-call-logging.md) — where a KB
  write actually lands on the appliance
- [`README.md`](./README.md)
  — the documentation surfaces, for the Discord audience

*Measured 2026-12-08 on two Tiiny appliances. Figures are decimal MB/GB
(10^6, 10^9) unless MiB is stated explicitly. Every number here is
reproducible from the steps above. Corrections and additions welcome — post
them in the Discord channel and they will fold into the next revision.*
