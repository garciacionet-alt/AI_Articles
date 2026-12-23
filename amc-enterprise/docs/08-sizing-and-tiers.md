# 08 — Sizing and deployment tiers

## 1. Sizing methodology: every tier configurable

**This solution is designed to be implemented by GSIs and VARs, and its
sizing methodology reflects that: there is no single configuration to
buy, because there is no single workload to serve.** *[proposed]* The
reference architecture is flexible in each dimension independently —
persistent storage, KV-cache pool, GPU count, host servers, semantic
memory, indexed memory — and that flexibility is a strength of the
solution, not an absence of prescription. It is what lets a customer
buy only what it needs, lets an integrator differentiate at the swap
points (§03), and lets the same architecture serve a twelve-person
research group and a thousand-person engineering department without
either paying for the other's shape.

**The dimensions scale independently because the layers consume
independently.** Section 6 shows the asymmetry in capacity and
processing: shares, tree, and semantic memory are quiet layers bounded
by counts, metadata, and gigabytes, while the KV pool and the GPUs
carry the terabytes and the bandwidth. A sizing methodology that
bundled them into fixed appliance sizes would force every customer to
over-buy the quiet layers to get the loud ones, or under-buy inference
to afford retention. Instead, each dimension has its own knob, its
own demand variable, and its own section in this chapter:

| Dimension | Independent scaling knob | Demand variable that sets it | Sized in |
|---|---|---|---|
| Persistent file storage (Layer 3) | Drive population, quotas, snapshot retention, object tiering | Agent census, project artifact volume, churn | Sections 5–6 |
| KV-cache pool (Layer 4) | Pool allocation and retention window | Unique cached tokens retained; context lengths; hit-rate target | Section 6 |
| GPUs (Layer 5) | GPU count, model mix, quantization | Concurrent decoding sessions, tok/s per session at SLO, prefill volume | Section 7 |
| Model storage (Layer 5) | Library breadth, versions retained | Models in production, rollback policy | Section 7 |
| Host servers (Layers 1–2) | EPYC host size and count, project sharding | Claim/document census, query concurrency | Section 6 |
| Semantic memory (Layer 1) | Claims retained, shard count, embedding model | Corpus size, ingestion rate, retrieval scope | Sections 6, §06 |
| Indexed memory (Layer 2) | Tree volume, index hosts | Document census, authoring/search rate | Sections 6, §07 |

**Swappability is part of the methodology, not separate from it.** The
memory elements — semantic database, memory tree, embedding model,
agent harness, identity provider — are swappable by customer
preference and need, under the conformance profile (§11) and the
governance invariants (§03). A customer with an incumbent knowledge
platform keeps it and sizes around it; a customer starting fresh takes
the worked example. Either way the sizing conversation is the same:
measure the demand variables, turn each knob to the measured value,
and state headroom explicitly rather than hiding it in a bundle.

**Same headcount, different solution.** Three illustrative profiles,
each 60 employees, show why the knobs must move independently
*[illustrative; mixes, not configurations]*:

| Profile | Shape of work | Where the budget goes | What stays small |
|---|---|---|---|
| **Small team, long-running projects** — e.g. a research or legal group whose agents accumulate years of project material | Few concurrent sessions, deep corpus, long retention, modest latency needs | Persistent file storage, snapshot retention, semantic/tree volume; object tiering for cold project history | GPU count (1–2), KV pool (short retention suffices — contexts are re-read from the corpus, not held hot) |
| **Many members, demanding projects** — e.g. a product engineering department running agent fleets against live codebases | High concurrency, long contexts, latency-sensitive interactive work | KV-cache pool with long retention, GPU count, fabric bandwidth | Per-agent durable shares (work is transient; scratch and cache dominate) |
| **Ingestion-heavy, query-light** — e.g. a compliance or support organisation embedding large document estates for retrieval | Periodic bulk corpus ingestion, steady modest query load | Embedding throughput on ingestion days (borrowed GPU, section 6), semantic shards, model library breadth | Interactive GPU capacity, KV retention |

A fixed-configuration product would sell all three the same box. The
reference architecture sells each the dimensions it uses — which is
also the integrator's margin story: assessment, measurement, and
configuration are the service, and the hardware follows the findings.

**What this chapter describes is the approach; turning it into
specific recommendations is development work, and it is §11's.**
The methodology — demand variables, independent knobs, formulas with
arithmetic shown, headroom stated — is complete enough for a GSI or
VAR to run today. The constants inside it (per-GPU sustained
throughput at SLO, embedding tokens/second, metadata rates for
agent-shaped file patterns, KV hit rates under real prefix sharing)
are planning bands awaiting measurement on the worked-example stack.
The validation programme (§11) exists to replace those bands with
measured numbers and publish reference configurations — named,
tested combinations of the knobs above for named workload profiles —
so that "configurable in every dimension" matures into "recommended
in these dimensions, for these reasons, measured this way." Until
then, the honest deliverable is the methodology, and this chapter
labels every number accordingly.

---

## 2. Size by workload, not headcount

**"Departmental" invites sizing by seats, and seats are the wrong unit.**
Twenty people with a fleet of agents each, long contexts, and a shared
corpus can generate more inference and memory traffic than two hundred
people using a chatbot occasionally. The sizing variables are
(REQ-SIZ-01):

- **Concurrent agent sessions** and their duty cycle.
- **Context length and KV-cache working set** — how much computed context
  must stay resident or near-resident to avoid redundant prefill
  (REQ-INF-02).
- **Corpus size and churn** — memory tree, workspace, and semantic-memory
  volume, and the rate at which they change.
- **Human file-share load** — SMB/NFS traffic from the department's people,
  including protocol-services overhead (§05 caveat).

A sizing exercise that starts from these variables can be re-run by an
integrator under local constraints; one that starts from headcount cannot.

Vendor minimums, tabulated below, are floors below which a configuration
is not offered at all. They are not sizing guidance: a cluster at its
minimum is a cluster whose every server is a large share of its
resources, with degraded-mode performance during rebuilds and rolling
upgrades following the resources in service *[vendor-documented]*
([WEKA prerequisites and compatibility](https://docs.weka.io/planning-and-installation/prerequisites-and-compatibility),
page dated 2026-12-22, retrieved 2026-12-22). The workload variables
above decide how far above the floor a deployment sits; §11 decides what
performance it may claim there.

---

## 3. Published minimums, in their own units

**The candidates' floors are stated in incommensurable units** — servers,
storage boxes, cloud instances, compute nodes — and a table that ranks
them by count alone would mislead. What can be compared is the shape of
each floor: what must exist before the first departmental workload runs.

> **Worth knowing before comparing counts:** a minimum is a floor, not a
> recommendation — and the units differ (servers, storage boxes, cloud
> instances, compute nodes). Compare the shape of each floor, not the
> number.

| Candidate / form | Published minimum | Conditions |
|---|---|---|
| WEKA NeuralMesh, dedicated, on-premises | 8 servers | New-cluster installation minimum *[vendor-documented]* |
| WEKA NeuralMesh, dedicated, cloud | 6 servers | Plus dedicated protocol gateway instances for NFS/SMB/S3; protocol services may not run on cloud backend instances *[vendor-documented]* |
| WEKA NeuralMesh Axon, converged | 32 servers | POSIX-only; fixed 16+4 protection with 2 hot spares *[vendor-documented]* |
| VAST, DBox-HA | 8 DBoxes | Classic (non-HA) clusters are stated to run on a single DBox *[vendor-documented]* |
| VAST, EBox | 11 units | Platform-introduction minimum *[vendor-documented]* |
| VAST on Cloud (VoC) | 8 instances | *[vendor-documented]* |
| VAST compute cluster | 3 CNodes | Per compute cluster, for HA *[vendor-documented]* |
| DDN Infinia, cloud | 7 instances | Production minimum on OCI and on GCP *[vendor-documented]* |
| DDN EXAScaler, on-premises | No rigid published minimum | Multiple instances (metadata + object storage servers) required *[vendor-documented]* |

Sources, all retrieved 2026-12-22: WEKA dedicated and cloud minimums and
the small-cluster caveat, [WEKA prerequisites and compatibility](https://docs.weka.io/planning-and-installation/prerequisites-and-compatibility)
(page dated 2026-12-22); WEKA cloud protocol gateways,
[WEKA additional protocol containers](https://docs.weka.io/additional-protocols/additional-protocols-overview)
(page dated 2026-11-10); Axon,
[WEKA NeuralMesh Axon overview](https://docs.weka.io/neuralmesh-axon/neuralmesh-axon-overview)
(page dated 2026-10-05); VAST DBox-HA, classic, and VoC,
[VAST AI Operating System white paper](https://www.vastdata.com/whitepaper)
(undated on page, site-stamped modified 2026-08-24 — a weaker source
class, §00); VAST EBox,
[VAST, Introducing the EBox](https://www.vastdata.com/blog/introducing-the-ebox)
(2024-12-16); VAST CNodes,
[VAST Cluster 5.5.1-SP2 release notes](https://docs.vastdata.com/docs-5-5/docs/vast-cluster-5-5-1-sp2-release-notes)
(page dated 2026-11-26); DDN Infinia,
[DDN Infinia OCI deployment guide](https://internal-docs.ddn.io/infinia/platforms/oracle-cloud-infrastructure)
and [DDN Infinia GCP deployment guide](https://internal-docs.ddn.io/infinia/platforms/google-cloud-platform)
(both v2.5.1, current as of December 2026); DDN EXAScaler,
[EXAScaler Cloud](https://wiki.whamcloud.com/display/PUB/EXAScaler+Cloud).

Three readings of the table matter for tier design:

1. **There is no small converged WEKA tier.** Axon's 32-server minimum,
   POSIX-only posture, and fixed protection scheme are fleet-scale
   properties; WEKA describes Axon as optimized for extremely
   large-scale GPU deployments *[vendor-documented]* (Axon overview,
   above). Any sizing story in which a workgroup converges storage onto
   its few inference hosts with Axon is contradicted by the vendor's own
   minimum, and this architecture does not propose it.
2. **VAST publishes conditional minimums, not one canonical minimum.**
   DBox-HA, EBox, VoC, and per-compute-cluster CNode floors answer
   different configuration questions, and the sources do not fully agree
   with each other: the white paper equates the eight-instance VoC
   minimum with the EBox minimum, while VAST's EBox introduction states
   an 11-unit minimum. This architecture reports both, uses 11 for EBox, and
   treats the discrepancy as unresolved vendor documentation rather
   than silently picking the smaller number.
3. **DDN's seven is a cloud floor.** The Infinia 7-instance production
   minimum is documented for OCI and GCP deployments; no equivalent
   rigid on-premises EXAScaler minimum is published. Quoting "DDN
   starts at seven" without the cloud condition would overstate what
   the sources support, in DDN's favour or against it depending on the
   reader's agenda — either way, inaccurately.

---

## 4. Deployment tiers

The same commons software and data model deploy at three footprints
(REQ-SIZ-02). Deployment tiers differ in where the data plane runs and how tenancy is
carved, not in governance semantics. The tiers below are re-cut around
the published minimums: the workgroup tier absorbs the Axon floor
instead of assuming it away.

### Workgroup deployment tier — dedicated minimum, or fleet-scale converged

The smallest footprint that runs the complete solution — all four data
plane roles on one multi-protocol namespace (§05) — is a dedicated
NeuralMesh cluster at its published floor: 8 servers on-premises, or 6
in cloud plus dedicated protocol gateway instances *[vendor-documented]*
(prerequisites and additional protocol containers, above). That is a
real floor, not a laptop: a workgroup commons is a small storage
cluster with protocol overhead carried explicitly — a 100 GB
`.config_fs` configuration filesystem without tiering or thin
provisioning, 14.9 GiB of RAM per server allocated to additional
protocols, and dedicated CPU cores for the protocol containers
*[vendor-documented]*
([WEKA additional protocol containers](https://docs.weka.io/additional-protocols/additional-protocols-overview),
page dated 2026-11-10, retrieved 2026-12-22;
[WEKA plan hardware requirements](https://docs.weka.io/planning-and-installation/system-installation-on-bare-metal-servers/plan-hardware-requirements),
page dated 2026-11-10, retrieved 2026-12-22).

The converged alternative exists only at fleet scale. Where an
organisation already operates 32 or more GPU servers, Axon pools their
NVMe with no separate storage cluster *[vendor-documented]* [3] (Axon
overview, above) — but Axon is POSIX-only, so it serves the inference
role and not, by itself, the human SMB/NFS/S3 doors the complete
solution requires. A workgroup that lands on Axon alone has bought a
KV-cache and corpus tier, not a commons; pairing it with protocol
services on the same namespace is a topology for §11 to validate, not a
tier this architecture asserts. Below 32 inference hosts, "converged" is
not an available answer in the worked example, and integrators should
not offer one.

### Departmental deployment tier — dedicated, tenanted, independently scaled

A dedicated multi-protocol NeuralMesh cluster, sized above its floor by
the workload variables, serves several workgroups. Tenancy is carved
with virtual multi-tenancy over VRDF — network-space isolation with
overlapping IP ranges — per-tenant hard throughput/IOPS limits,
filesystem preferred QoS, and capacity quotas *[vendor-documented]*
([WEKA native multi-tenancy management](https://docs.weka.io/operation-guide/weka-native-multi-tenancy-management),
page dated 2026-12-10, retrieved 2026-12-22;
[WEKA manage filesystems](https://docs.weka.io/weka-filesystems-and-object-stores/managing-filesystems/managing-filesystems-1),
page dated 2026-10-05, retrieved 2026-12-22). Tenant counts are planned
against the documented maximum of 256 tenants per cluster including the
root tenant, not the press release's claim of more than 1,000 logical
tenants; the contradiction is stated in §05 and stands. Two open items
condition this tier's bill of materials: network spaces require an
NVIDIA Mellanox NIC on every backend server — the documented design
assumption, with Pensando the open exception (§05), and WEKA's documented EPYC support
runs from 2nd-generation Rome through 5th-generation Turin, with
6th-generation "Venice" — the CPU in AMD's current rack designs — not
listed *[vendor-documented]* (prerequisites, above).
*[vendor-question: WEKA support for EPYC 6th-generation "Venice"
hosts, pending GA]* The AMD inference rack and the data plane
scale independently from here, which is the point of the tier: corpus
growth, KV working set, and file-share load no longer contend for the
inference hosts' cores and NVMe.

On the inference side, the closest thing AMD publishes to a
departmental-scale GPU rack is the enterprise configuration of the
Helion agentic AI rack: an open rackscale reference design whose
enterprise configuration mixes CPU and GPU blades in one air-cooled
rack, at up to 16 Instinct MI350P GPUs *[vendor-documented]*
([AMD Helion](https://www.amd.com/en/products/rackscale-solutions/helion.html),
undated, page updated 2026-11-10, retrieved 2026-12-22). AMD announced
Helion configurations as planned to be available in November 2026, with
first systems shipping in the fourth quarter of 2026
*[vendor-documented]*
([AMD Helion announcement](https://newsroom.amd.com/news/open-rack-blueprint-scale-agentic-ai/),
2026-10-12, retrieved 2026-12-22). Helion is a blueprint, not a bill of
materials: no published power envelope, cooling specification, or
departmental BOM was found in public material, and this architecture
does not invent one. AMD's Helios rack, at 72 GPUs, is a hyperscale and
sovereign design and is not a departmental tier, whatever its merits at
its own scale. The software floor for the tier is better defined than
the rack: AMD's ROCm 10.2 compatibility matrix lists validated vLLM
0.32 and SGLang 0.5.21 *[vendor-documented]*
([ROCm compatibility matrix](https://rocm.docs.amd.com/en/latest/compatibility/compatibility-matrix.html),
page dated 2026-08-27, retrieved 2026-12-22;
[ROCm 10.2 release notes](https://rocm.docs.amd.com/en/latest/about/release-notes.html),
page dated 2026-11-18, retrieved 2026-12-22). Two qualifications apply.
AMD-validated versions are AMD's claim, distinct from what the upstream
vLLM and SGLang projects ship on their own schedules; and AMD's own
SGLang support page still lists SGLang 0.5.15 against ROCm 10.0.0 as its
newest combination, lagging the matrix — an internal inconsistency the
integrator should resolve against the matrix and release notes, which
agree with each other, rather than the support page.

### Enterprise deployment tier — federated

Multiple departments, each with its own commons or subspace federation,
replication between sites, and tiering to object storage for cold corpus.
The object-tiering mechanics are partly documented: the XCL license
includes local Snap-To-Object for one local object-store repository, and
the DPO add-on license for XPS and XOS deployments includes tiering,
local and remote Snap-To-Object, and what WEKA terms "synchronous
snapshots" *[vendor-documented]*
([WEKA licensing overview](https://docs.weka.io/licensing/overview),
page dated 2026-10-05, retrieved 2026-12-22). That phrase means
incremental point-in-time snapshots, not synchronous replication: the
operational documentation describes scheduled point-in-time snapshots
uploaded by background tasks to local or remote object stores, usable to
recreate a filesystem on the same or another cluster — snapshot-based,
scheduled/background upload, not continuous replication
([WEKA Snap-To-Object](https://docs.weka.io/weka-filesystems-and-object-stores/snap-to-obj),
[WEKA snapshot policies](https://docs.weka.io/weka-filesystems-and-object-stores/snapshot-policies),
retrieved 2026-12-23). Neither is a cross-site replication guarantee for
a living namespace, and active-active WAN coherence remains undocumented,
stated as absence.
*[vendor-question: WEKA cross-site replication semantics for a
multi-protocol namespace — licensing documentation establishes
entitlements, not replication semantics]* Federation semantics — which claims replicate,
under whose authority — are an open problem (§12), not a solved feature of
this architecture.

---

## 5. Workspace-layer sizing: agent shares

**Agent shares are the part of the corpus that grows while nobody is
watching.** Every registered agent accumulates working files, artifacts,
and logs whether or not anyone promotes them, so the workspace layer
needs its own sizing model (REQ-SIZ-03) rather than a line inside
"corpus size." The model has five terms:

```
durable workspace = Σ over agent classes (agents × home-share quota)
                  + project shares
                  + snapshot retention (daily churn × retention days)
                  + headroom
scratch pool      = concurrent sessions × scratch per session   (ephemeral)
```

- **Per-agent home share** is working set plus retained artifacts plus
  retained logs. It is a quota by agent class, not a measurement of what
  agents happen to have written: the quota is the sizing commitment, and
  soft-warning telemetry (§03) is how a deployment learns a class quota
  is wrong before agents start failing writes.
- **Project shares** scale with active projects and their artifact
  volume, and are usually the largest single term once humans join the
  shares.
- **Snapshot retention** costs roughly daily churn multiplied by
  retention days, as an upper bound when changed blocks are unique each
  day; a share churning 2% of its volume daily under 14-day retention
  carries about 28% snapshot overhead. Retention is therefore a capacity
  decision with a price tag, stated in days and percent, not "snapshots
  on."
- **Scratch** is sized by concurrency, not population: concurrent
  sessions times scratch per session, with a time-to-live doing the
  garbage collection. It is excluded from snapshots and tiering (§03),
  so it buys performance, not retention.
- **Growth and churn** enter twice: agent population growth adds home
  shares linearly, and churn sets both snapshot cost and tiering rate —
  cold artifacts moving to object storage (§05) are what keep the flash
  tier sized to the working set rather than the archive.

Quota tiers by agent class, as a starting policy *[proposed]*:

| Agent class | Home-share quota | Scratch per session | Snapshot retention |
|---|---|---|---|
| Interactive assistant | 10 GB | 5 GB | 7 days |
| Research / coding agent | 50 GB | 20 GB | 14 days |
| Batch / pipeline agent | 200 GB | 100 GB | 14 days |

**Worked example, clearly illustrative** — the arithmetic is the
deliverable, not the numbers, which a deployment replaces with its own
agent census and measured churn:

| Term | Workgroup | Departmental | Enterprise |
|---|---|---|---|
| Agents (interactive / research / batch) | 15 / 5 / 0 | 150 / 40 / 10 | 1,500 / 400 / 100 |
| Home shares at quota | 0.4 TB | 5.5 TB | 55 TB |
| Project shares | 0.5 TB | 5 TB | 50 TB |
| Durable subtotal | 0.9 TB | 10.5 TB | 105 TB |
| Snapshots (2% daily churn, 14 days ≈ +28%) | 0.3 TB | 2.9 TB | 29 TB |
| Headroom (+30%) | 0.4 TB | 4.0 TB | 40 TB |
| **Usable durable workspace** | **≈1.5 TB** | **≈17 TB** | **≈175 TB** |
| Scratch pool (concurrent sessions × per-session) | 10 × 20 GB = 0.2 TB | 60 × 20 GB = 1.2 TB | 600 × 20 GB = 12 TB |

Three readings matter. First, **the workspace layer is small next to a
KV working set or a training corpus, and that is not a reason to leave
it unsized** — it is the layer whose failure mode is a full namespace
stopping every agent at once, which quotas (§03) convert into one agent
stopping. Second, **snapshot retention is the swing term**: moving from
7 to 30 days at 2% churn moves overhead from about 14% to about 60% of
durable volume, a larger capacity decision than most quota-tier
arguments. Third, **tiering changes which tier the capacity sits on,
not whether it exists**: cold project artifacts and archived home shares
of retired agents belong on object storage under the same namespace
(§05), so flash is sized to active shares plus snapshot working set,
and the table above is total usable workspace across tiers.

> **Worth knowing:** these figures size capacity, not performance.
> Protocol-services overhead — the 100 GB `.config_fs`, 14.9 GiB of RAM
> per server, dedicated protocol cores — is carried in section 4, and
> metadata-heavy agent workloads (many small files, frequent directory
> scans) stress a data plane differently from the large-file traffic
> storage benchmarks usually report. Performance sizing for share
> workloads belongs to the validation programme (§11), measured with
> agent-shaped file patterns, not extrapolated from throughput figures.

---


## 6. Storage bounds and layer allocation

**The floor cluster is already large, and the layers consume it very
unevenly.** Given the published minimums (section 3), three questions
decide whether a commons fits: how much storage is configurable for
file shares, between what bounds; how much of it the semantic database
needs; and how much must be allocated to the KV-cache pool. The
answers differ by orders of magnitude, which is itself the sizing
insight (REQ-SIZ-04).

### Bounds for file shares in the worked example

WEKA documents net (usable) SSD capacity as a fixed formula
*[vendor-documented]*: raw capacity, reduced by hot-spare failure
domains, by the protection scheme (stripe width 3–16 data blocks plus
2 or 4 protection blocks, N+2 or N+4), and by a fixed 10% filesystem
overhead that cannot be configured:

```
net capacity = raw × (failure domains − hot spares) / failure domains
                   × stripe / (stripe + protection) × 0.9
```

At the 8-server dedicated floor the small-cluster penalty is real:
with one hot spare and 5+2 protection the factor is
7/8 × 5/7 × 0.9 = 0.5625 of raw — parity, hot spare, and the fixed
reserve consume about 44% before the first file is written, against
32.5% for Axon's fixed 16+4 with two hot spares at its 32-server
floor (67.5% net) *[arithmetic from the vendor formula]*. There is
no documented minimum drive count or capacity per server for
dedicated clusters, so usable capacity at the floor is entirely a
drive-population choice:

| 8-server configuration | Raw | Net usable (56.25%) |
|---|---|---|
| 6 × 7.68 TB NVMe per server | 369 TB | ≈207 TB |
| 14 × 7.68 TB NVMe per server | 860 TB | ≈484 TB |
| 14 × 15.36 TB NVMe per server | 1,720 TB | ≈968 TB |
| 14 × 30.72 TB NVMe per server | 3,441 TB | ≈1,935 TB |

The middle two rows are not merely arithmetic: an HPE reference
configuration on 14-drive servers publishes exactly 484 TB and
968 TB usable for an 8-node cluster *[vendor-documented]*, and an
older Lenovo reference design on the same building block published
204 TB to 982 TB usable across drive populations
*[vendor-documented]* (retrieved 2026-12-23). The practical reading:
**a reference-populated minimum cluster offers roughly half a
petabyte usable before the first share is created**, against a
workgroup workspace requirement of about 1.5 TB (section 5). File
shares are not capacity-constrained at the floor; they are
constrained by quota policy, snapshot retention, and metadata, in
that order. Any floor-capacity figure must name its drive population
and protection scheme, or it is marketing, not sizing.

Within that net capacity, shares are configurable across almost the
whole range. WEKA documents up to 1,024 filesystems per cluster,
thin provisioning with a minimum guaranteed capacity and a maximum
that may virtually exceed available SSD capacity, and — directly
relevant to §03 section 4 — separate filesystems per project as an
efficient pattern under thin provisioning *[vendor-documented]*
(WEKA filesystem documentation, retrieved 2026-12-23). Directory
quotas nest to four levels and may be over-provisioned within a quota
tree, with no documented cap on quota count or quota size
*[vendor-documented]*. No minimum filesystem or share size is
documented in the current public material reviewed; the smallest
share is a policy choice (a quota), not a platform bound. SMB
exports are bounded separately: at most 1,024 SMB shares per SMB
cluster, itself spanning 3–8 servers *[vendor-documented]* — a
project-bounded SMB/CIFS provisioning model (§03 section 4) must
count projects against that ceiling. At the top end, current WEKA
documentation states total SSD capacity up to 1 EiB, total capacity
with object store up to 14 EiB, up to 6.4 trillion files or
directories, and single files up to 4 PiB *[vendor-documented]*
(older documentation versions state 512 PB / 14 EB / 4 PB; the
current figures are cited here and the versions are not mixed).
Scale-out is described as hundreds of backend servers in a single
namespace; no exact maximum server count per cluster is documented,
and this architecture does not invent one. For a departmental commons
the binding maximums are therefore counts, not capacity: 1,024
filesystems (a filesystem per project exhausts it at a thousand
projects — beyond that, projects share filesystems under directory
quotas), 1,024 SMB shares, and the 256-tenant maximum (section 4).

> **Worth knowing:** because the floor is so far above the workspace
> requirement, the interesting allocation question inverts. The
> question is not "will the shares fit" but "what else claims the
> rest of the floor cluster" — and the answer is the KV pool,
> below. A department that sizes the cluster to its shares has bought
> a token warehouse whether it planned one or not; §11 should measure
> it as one.

### Semantic database footprint: small, and not the constraint

**The semantic database is the smallest layer in the building.**
Its size is claims × per-claim bytes, where per-claim bytes are
dominated by the embedding vector:

```
database ≈ claims × (dimensions × bytes/dimension
                     + text + metadata/provenance + audit + graph edges)
```

At 1,024 dimensions in float32 the vector alone is 4,096 bytes; a
governed claim — text, bi-temporal validity, provenance, audit rows,
edges, lexical index — plans at roughly 6 KB *[illustrative
arithmetic; no per-memory byte size is published for the worked
example]*:

| Governed claims | At ≈6 KB/claim | Provisioned (×2–3 for WAL, backup, replica) |
|---|---|---|
| 100,000 | ≈0.6 GB | ≈1–2 GB |
| 1,000,000 | ≈6 GB | ≈12–18 GB |
| 10,000,000 | ≈61 GB | ≈120–180 GB |

Even ten million governed claims — a large departmental corpus,
counting superseded history — provision inside a few hundred
gigabytes: one NVMe drive, or well under 0.1% of the floor cluster's
net capacity. The worked example stores memory in a single SQLite
file *[vendor-documented]* [20]; SQLite supports databases to 281 TB
and its project guidance treats sub-terabyte, low-writer-concurrency
storage as its home ground *[project-documented]*. Capacity is
therefore not the semantic layer's scaling limit at any tier in this
document. Its limits are write concurrency (one writer per database
file — shard by project namespace, §06, or serialize through the
gateway) and vector-search method (exact scan does not scale to tens
of millions of vectors; scoped candidate sets — project membership
first, §03 section 4 — and ANN indexing do). Project scoping is thus
also the semantic layer's scaling mechanism, not only its privacy
boundary.

### KV-cache allocation: the layer that sizes the cluster

**KV cache is allocated in terabytes, and retention — not session
count — is the sizing driver.** Per-token KV size is determined by
model architecture, not by the storage vendor:

```
bytes/token = 2 (K and V) × layers × KV heads × head dimension × bytes/element
pool        = bytes/token × unique cached tokens retained
```

Worked values at bf16/fp16 *[arithmetic from published model
configurations; dense-GQA rows reconcile with WEKA's published
per-token figures]*:

| Model class | Bytes/token | One 32k context | One 128k context |
|---|---|---|---|
| 8B GQA | 128 KiB | 4 GiB | 16 GiB |
| 70B GQA | 320 KiB | 10 GiB | 40 GiB |
| 405B GQA | 504 KiB | ≈16 GiB | 63 GiB |
| Large MoE, MLA attention | ≈69 KiB | ≈2 GiB | ≈9 GiB |

FP8 KV halves these figures. Two cautions: mixture-of-experts expert
count does not enter the formula — attention architecture does — and
at least one vendor table's MLA-model figure does not reconcile with
that model's published configuration (roughly 25× the config-derived
value); this architecture sizes MLA models from configuration
arithmetic and treats the vendor row as unverified pending vendor
clarification.

The pool is sized on *unique* tokens retained, because shared system
prompts, shared project corpora, and shared conversation prefixes
deduplicate: a thousand concurrent 128k sessions on a 70B-class model
is 39 TiB only if every context is unique and fully retained, and
far less under prefix sharing with a stated retention window. That
window is the policy lever: WEKA reports pooled-DRAM deployments
often holding under fifteen minutes of cache before recomputation
*[vendor-documented]*, which is the scarcity a persistent pool exists
to remove. Illustrative allocation bands *[proposed]*, against the
floor cluster's ≈0.5–1 PB net:

| Tier | KV pool allocation | What it holds (70B GQA, bf16) |
|---|---|---|
| Workgroup | 1–4 TiB | ≈3–13M unique tokens; hours of departmental context |
| Departmental | 10–40 TiB | ≈34–137M unique tokens; days of retained working context |
| Enterprise | 100 TiB and up, tiered | Token-warehouse scale; object tier behind flash |

Neither WEKA nor AMD publishes a KV sizing formula; both publish
capacity ceilings and reference deployments (WEKA: petabyte-scale
token warehouse claims, and a cited 287 TiB usable pool serving
100k-token contexts *[vendor-documented]*; AMD: qualitative guidance
only). The defensible model is the formula above with retention as
an explicit policy, measured in §11 — not a vendor headline.

**The allocation, in one line:** at the minimum cluster, workspace
shares take single-digit terabytes, the semantic database takes
gigabytes, and the KV pool takes everything the department chooses
to give it. Capacity planning for AMC-Enterprise is therefore KV
retention policy wearing a storage costume, and should be governed
as policy — per project, like everything else in §03 section 4,
since cached context inherits its project's restrictions
(REQ-GOV-09).

### Resource profile by layer: what actually consumes the cluster

**Capacity is only half the allocation; the layers also differ by
orders of magnitude in steady-state processing, and the same layer
dominates both budgets.** *[proposed]*

| Layer | Steady-state CPU / memory | What actually binds |
|---|---|---|
| File shares (SMB/CIFS, NFS, S3) | Low. The documented protocol overhead — 14.9 GiB of RAM per server and dedicated protocol cores (section 4) *[vendor-documented]* — is a fixed cost of running the protocol services, not a per-share cost; the marginal share costs metadata, not processing | Share count (1,024 SMB shares, section 6) and metadata operations: many small files, directory scans, ACL checks. Throughput-bound only if humans move large artifacts through the shares |
| Indexed memory tree (Layer 2) | Low transaction. Text writes at human and agent authoring rates; search reads against a derived index | Index rebuild cost after bulk import — a batch job, scheduled, not steady-state load. The text is the truth and the index is rebuildable (§07), so the expensive operation is always deferrable |
| Semantic memory (Layer 1) | Low steady-state: claim writes and scoped retrieval at agent decision rates, gigabytes of storage (above) | The exception is bulk corpus ingestion for RAG: embedding compute for every chunk plus write throughput into a single-writer store. That is a burst, and it is managed as one — scheduled, rate-limited, sharded by project (§06) — not provisioned as steady-state capacity |
| KV-cache pool (Layer 4) | Dominant. The pool is the cluster's capacity consumer (above) and its bandwidth consumer: every cache hit or fill moves gigabytes of computed context over the RDMA fabric at NVMe bandwidth, GPU-direct where the stack supports it (§03, §05) | Fabric bandwidth, NVMe read/write bandwidth, and retention policy. This is the layer the hardware is bought for |

> **Worth knowing:** the quiet layers are quiet in different ways.
> Shares and the memory tree are bounded by counts and metadata;
> semantic memory is quiet until someone ingests a corpus, at which
> point the load is embedding compute first and storage second. None
> of the three justifies sizing the cluster. All three ride along on
> capacity and bandwidth provisioned for the KV pool — which is the
> flexibility the worked example is selected for (§05): one namespace
> whose budget is prioritized to computed context, with governed
> memory and human file service carried at marginal cost. The
> exception to plan for is ingestion day, and §11 should measure it
> as a burst profile, not discover it as an outage.

### Host servers for Layers 1 and 2: EPYC compute, sized by index and concurrency

**The semantic database and the indexed-memory application run on AMD
EPYC CPU hosts in the fixed-core rack** (§03 section 2) *[proposed]* —
separate from the WEKA backends, whose cores and RAM belong to the data
plane, and separate from the Instinct GPU nodes, whose capacity belongs
to inference. The question this subsection answers is how large those
hosts must be. The short answer: small. Both layers are RAM-and-latency
services whose working sets are gigabytes, in a rack whose other budgets
are terabytes of KV pool and petabytes of namespace.

**Layer 1 sizes on vector-index RAM first, query concurrency second.**
The resident working set is the embedding index plus hot metadata:

```
index RAM ≈ claims × dimensions × bytes/dimension × ANN overhead (×1.3–1.5)
          + hot text/metadata cache
```

At 1,024 dimensions in float32 (4,096 bytes per vector, as above):
100,000 claims ≈ 0.4 GB of vectors, 1,000,000 ≈ 4 GB, 10,000,000
≈ 40 GB — 0.5 / 6 / 60 GB with ANN overhead and hot cache
*[illustrative arithmetic]*. Quantized vectors (int8 or binary with
rescoring) cut this by 4× or more where recall permits; the float32
figures are the conservative plan. Query concurrency is the second
term: scoped retrieval (§03 section 4) searches a project's candidate
set, not the whole corpus, so per-query cost stays in single-digit
milliseconds of CPU at departmental scale, and vCPU sizing follows
peak concurrent agent sessions (section 5) at roughly one vCPU per
10–20 concurrent sessions for retrieval, plus headroom for claim
writes, conflict detection, and audit. Write throughput is bounded by
the single-writer-per-database property noted above: the scaling unit
is the project shard, each with one writer host, not a bigger host.

**Layer 2 sizes on index size and search concurrency, and both are
small.** The tree's text is authoritative on the WEKA namespace; the
host carries the derived search index and a text cache on local NVMe.
Planning figures *[illustrative]*: a departmental tree of 500,000
documents averaging 4 KB is 2 GB of text and roughly 0.6–1 GB of
lexical index; even 5,000,000 documents is 20 GB of text with a
single-digit-GB index. Search is human-and-agent authoring-rate work
(resource profile, above); a handful of vCPUs serves departmental
concurrency, and index rebuild after bulk import is a deferrable batch
job that borrows cores, not a sizing term.

**The embedding service is the one Layer 1/2 component that can want a
GPU — during ingestion, not at steady state.** Steady-state embedding
load is claim and document writes at authoring rates: trivially CPU
work on the EPYC hosts. Bulk corpus ingestion inverts it: every chunk
of a RAG corpus must be embedded once, and throughput is measured in
tokens per second. Planning bands *[proposed; to be measured in §11 —
no vendor figure is cited, because embedding throughput depends on
model, sequence length, and batching more than on the host]*: a
sub-billion-parameter embedding model sustains on the order of
2,000–10,000 tokens/second batched on a modern EPYC socket, and
20,000–100,000+ tokens/second on one Instinct GPU. The consequence in
wall-clock terms: a 100-million-token corpus is roughly 3–14 hours of
CPU embedding, or roughly 20–80 minutes borrowed on one GPU. That is
why §03 places embedding as a scheduled batch tenant that may borrow
Instinct capacity: ingestion day is planned against a borrowed GPU or
an overnight CPU window, and neither justifies resident GPU capacity
for Layers 1 and 2. Query-time embedding — one short text per
retrieval — stays on CPU at every tier; its latency budget is
milliseconds and its volume is the query rate.

**HA is a pairing, not a cluster — the services are shared across
redundant servers, and no single host owns a project's memory.**
Each Layer 1 project shard and the Layer 2 index service run as an
active/passive pair across two EPYC hosts (active/active read
replicas where the worked example supports them), with the
authoritative data on the WEKA namespace and local NVMe holding only
rebuildable cache and write-ahead state. The MCP endpoint (§06
section 6) and the tree index service (§07 section 5) fail over
between pair members; the tree text itself needs no failover, living
on the redundant namespace. Failover costs an index reload from
local cache or namespace, measured in minutes at enterprise scale,
not data loss — and the sizing table below is per pair member, so
redundancy is already in the numbers, not an addition to them. At
workgroup tier the pair may be two modest hosts or two virtual
machines on shared EPYC hosts; the pairing is the requirement, the
iron is not.

Worked host sizing by tier *[proposed; illustrative, replace with
measured claim/document census and §11 numbers]*:

| Host role | Workgroup | Departmental | Enterprise |
|---|---|---|---|
| Assumed scale | 100k claims, 50k documents, 10 concurrent sessions | 1M claims, 500k documents, 60 concurrent sessions | 10M claims, 5M documents, 600 concurrent sessions |
| Layer 1 semantic DB host (per HA pair member) | 4–8 vCPU, 32 GB RAM, 0.5 TB local NVMe cache | 16–32 vCPU, 64–128 GB RAM, 1–2 TB local NVMe cache | 32–64 vCPU, 256 GB RAM per shard host, 2–4 TB local NVMe cache; shard by project |
| Layer 2 tree/index host (per HA pair member) | 2–4 vCPU, 16 GB RAM, 0.25 TB local NVMe cache | 8–16 vCPU, 32–64 GB RAM, 0.5–1 TB local NVMe cache | 16–32 vCPU, 128 GB RAM, 1–2 TB local NVMe cache |
| Embedding service | CPU on Layer 1 host; overnight window for bulk ingest | CPU steady-state; borrow 1 Instinct GPU for ingestion days | Dedicated embedding queue; 1–2 Instinct GPUs borrowed or reserved during ingestion programmes |
| Combined EPYC footprint | One HA pair of modest hosts (or VMs) carries Layers 1+2, gateway, and policy | One HA pair of mid-range EPYC hosts; headroom for ingest bursts | A small EPYC host pool (4–8 hosts) carrying sharded Layer 1, Layer 2, gateway, and policy |

Three readings. First, **RAM is the Layer 1 sizing term and it is
bought by the claim census, not by the department**: ten million
governed claims fit their index in 60 GB, so a single 256 GB host
carries an enterprise shard with the text cache resident — the
constraint that forces sharding is write concurrency and blast radius,
not memory. Second, **local NVMe on these hosts is cache, not
storage**: authoritative claims, tree text, and shares live on the
WEKA namespace under its protection scheme; host-local drives hold
indexes, write-ahead logs, and rebuild scratch, and are sized for
rebuild time, not retention. Third, **none of this competes with the
KV budget**: the entire Layers 1+2 host pool at enterprise tier is a
few EPYC servers beside a KV pool measured in hundreds of terabytes
and an inference rack measured in GPUs. That asymmetry is the
architecture working as intended — governance is cheap, computed
context is expensive, and the bill of materials should say so.

> **Worth knowing:** because these hosts are compute clients of the
> namespace rather than WEKA backends, the backend constraints in
> section 4 — Mellanox NICs for network spaces, the documented EPYC
> Rome-through-Turin backend support list — do not bind them directly.
> What binds them is client support: native POSIX client and protocol
> access from current-generation EPYC hosts, which is a §11 validation
> item, stated here so the distinction is not lost.

---


## 7. Model storage and GPU sizing: the inference bill of materials

**Two reservations remain: the models themselves, and the accelerators
that run them.** Neither is large next to the KV pool in capacity terms,
but the GPU count is usually the largest line in the bill of materials,
and it must be derived from measured demand — concurrent sessions,
tokens per second, latency targets — not from headcount (REQ-SIZ-01,
REQ-SIZ-05, REQ-SIZ-06).

### Reserving storage for LLM models

**Weights are arithmetic: parameters × bytes per parameter.**
*[arithmetic]*

| Model class | bf16 (2 B/param) | FP8 (1 B/param) | INT4 (0.5 B/param) |
|---|---|---|---|
| 8B | 16 GB | 8 GB | 4 GB |
| 32B | 64 GB | 32 GB | 16 GB |
| 70B | 140 GB | 70 GB | 35 GB |
| 405B | 810 GB | 405 GB | ≈200 GB |

Add 10–20% per model for tokenizer, configuration, adapters/LoRAs, and
quantization scales *[proposed planning allowance]*. Embedding and
reranking models are sub-billion to few-billion parameter and add
single-digit gigabytes each.

The reservation is not one copy of one model. It is a **library**,
distinct from the **resident set** actually loaded in HBM:

```
model reservation = Σ over library models (weights × versions retained)
                  + staging copy for the next version (rollback)
                  + adapters, embedding/rerank models, evaluation sets
```

Versions are the multiplier: a department that keeps current +
previous + candidate for every production model triples the naive
figure, and should — rollback without a retained previous version is
a re-download, not a rollback. Worked reservations *[illustrative]*:

| Tier | Illustrative library | Reservation |
|---|---|---|
| Workgroup | 8B FP8 + 32B FP8 + embedding/rerank, 2 versions each | ≈0.1 TB; reserve **0.25 TB** |
| Departmental | 70B (bf16 + FP8), 32B, 8B, 2–3 specialists, embedding/rerank, 2–3 versions each | ≈1–2 TB; reserve **2–4 TB** |
| Enterprise | 10–20 models incl. 405B-class and large MoE, multiple quantizations, 3 versions each | ≈5–15 TB; reserve **10–20 TB** |

Even the enterprise reservation is small against the floor cluster
(section 6) — model storage, like the semantic database, rides along.
What matters is placement. **The authoritative library lives on the
WEKA namespace** *[proposed]*: governed like any other commons
material, project-scoped where a fine-tune encodes project data,
snapshotted, and promoted through staging → candidate → production
with the same attribution discipline as claims. **Local NVMe on each
inference host caches the resident set** it serves, sized at roughly
2× its resident weights so a version swap does not evict the running
model before the new one loads. Load time is weights ÷ read
bandwidth: a 70 GB FP8 model is ~7 seconds at 10 GB/s from local
NVMe or a healthy RDMA namespace read, ~70 seconds at 1 GB/s
*[arithmetic]* — the difference between a rolling upgrade and a
maintenance window, and the reason the library belongs on the hot
door (§03), with cold versions tiered to object storage under the
same namespace.

### Sizing GPUs relative to the workgroup: demand first

**GPU count is a demand calculation with three independent
constraints — decode throughput, prefill throughput, and HBM
capacity — and the largest of the three wins.** *[proposed
methodology]*

**Demand variables** (measure these; do not assume them):

- **Concurrent sessions** at peak, and their duty cycle — an agent
  thinking, waiting on tools, or waiting on a human is not decoding.
- **Decode rate per session** the latency SLO requires: time per
  output token (TPOT) of 50 ms means 20 tokens/second sustained per
  actively decoding session; 25 ms means 40.
- **Prefill volume**: new (uncached) input tokens per second, and
  the time-to-first-token (TTFT) SLO. KV-cache hit rate (Layer 4)
  divides this term — it is where the commons pays for itself in
  GPUs not bought.
- **Context length** distribution, which sets resident KV per
  session (section 6 formula) and therefore HBM pressure.
- **Model mix**: which model classes serve which session classes,
  at which quantization. A router that sends routine work to an 8B
  and hard work to a 70B changes the GPU count more than any
  hardware choice.

**Supply** is per-GPU sustained throughput at the SLO, not peak
FLOPS. Decode is memory-bandwidth-bound: each decode step streams
the weights (amortized across the batch) plus each session's KV.
Vendor-documented HBM figures for the worked example: Instinct
MI350P (PCIe) 144 GB HBM3E at up to 4 TB/s; MI350X/MI355X 288 GB
HBM3E at 8 TB/s; MI455X 432 GB HBM4 at up to 23.3 TB/s
*[vendor-documented]*
([AMD Instinct MI350 series](https://www.amd.com/en/products/accelerators/instinct/mi350.html),
[AMD Instinct MI400 series](https://www.amd.com/en/products/accelerators/instinct/mi400.html),
retrieved 2026-12-23). Sustained aggregate decode throughput per GPU
at departmental batch sizes and TPOT SLOs is a §11 measurement, not
a datasheet number; planning bands *[illustrative, replace with
measured]*: 8B FP8 ≈2,000–6,000 tok/s per GPU, 32B FP8
≈800–2,500 tok/s, 70B FP8 ≈400–1,200 tok/s per GPU-equivalent
(tensor-parallel across 2 GPUs for HBM headroom at long context).

```
GPUs (decode)  = peak concurrent decoding sessions × tok/s per session
                 ÷ per-GPU sustained tok/s at SLO × headroom (1.5–2×)
GPUs (prefill) = uncached input tok/s ÷ per-GPU prefill tok/s × headroom
GPUs (HBM)     = (resident weights + resident KV + activations)
                 ÷ usable HBM per GPU
GPUs required  = max(decode, prefill, HBM), rounded to host/rack units, + N+1
```

Headroom covers peak-to-mean ratio, a host out of service, and
ingestion-day borrowing (§08 section 6) — stated as a factor, not
hidden in the throughput band.

**Worked examples** *[illustrative; session counts match section 5]*:

| Tier | Peak concurrent decoding | Demand | Illustrative GPU count |
|---|---|---|---|
| Workgroup | 10 sessions × 20 tok/s | 200 tok/s decode, mostly 8B/32B FP8 | **1–2 GPUs** (MI350P-class); HBM, not throughput, sets the floor — a 32B FP8 plus 10×32k KV (≈40 GiB, 8B-class KV) wants the 144 GB card |
| Departmental | 60 sessions × 25 tok/s | 1,500 tok/s, mixed 32B/70B FP8 | **4–8 GPUs** (MI350X-class); fits the Helion enterprise configuration's up-to-16 MI350P envelope (section 4) with room for the embedding borrow |
| Enterprise | 600 sessions × 25 tok/s | 15,000 tok/s, routed model mix | **32–72 GPUs**; one Helios-class rack (72× MI455X) is the ceiling unit, not the starting point |

Three readings. First, **batching is the efficiency**: aggregate
tok/s per GPU rises with concurrent sessions until TPOT SLO or HBM
binds, so a workgroup of agents sharing GPUs is far cheaper per
token than the same agents each pinned to a card — another reason
the commons, not the seat, is the sizing unit. Second, **quantization
is a capacity decision before it is a quality decision**: FP8 halves
both weight storage and HBM pressure against bf16 and roughly
doubles bandwidth-bound decode headroom; whether quality holds for
the department's tasks is an evaluation question (§11), answered per
model, not assumed. Third, **the KV pool and the GPU count trade
against each other**: every point of prefix-cache hit rate removes
prefill demand and TTFT pressure, so Layer 4 retention policy
(section 6) belongs in the GPU business case, quantified as GPUs
avoided at measured hit rates.

**A note on NPUs.** Client and edge NPUs (laptop/SoC neural
processors) are not rack inference accelerators and do not enter
this calculation: their memory capacity and bandwidth are orders of
magnitude below the HBM figures above, and they cannot hold
departmental model classes at departmental context lengths. Where
NPUs fit the architecture is at the edge of it — on-device
embedding, classification, redaction, and small-model assistance on
employee machines, feeding the commons rather than replacing its
inference layer *[proposed]*. An integrator who sizes departmental
inference in NPU TOPS is answering a different question.

### The methodology, as a VAR/GSI runs it

1. **Instrument first.** Two to four weeks of gateway logs: sessions,
   concurrency histogram, input/output tokens, context lengths,
   model mix, cache hit rate. No logs, no sizing — a pilot
   workgroup generates them.
2. **Set SLOs with the customer.** TTFT and TPOT targets per session
   class; batch/latency-insensitive work (ingestion, evaluation)
   separated from interactive work.
3. **Choose model mix and quantization by evaluation**, on the
   customer's tasks, before counting GPUs.
4. **Measure per-GPU sustained throughput** at those SLOs on the
   target stack (vLLM/SGLang on ROCm, §08 section 4) — or take §11
   measured bands with their conditions stated.
5. **Apply the three-constraint formula**, round to host/rack units,
   add N+1 and stated headroom.
6. **Reserve model storage and KV pool** from the tables above, per
   project where governance requires.
7. **Re-run quarterly** against actuals; GPU count follows measured
   demand growth, and the commons' hit-rate improvement is credited
   in the same review.

> **Worth knowing:** every number in this section except the HBM
> capacities is a planning band awaiting §11 measurement on the
> worked-example stack. That is the honest state of departmental
> inference sizing generally — per-GPU sustained throughput at a
> stated SLO, on a stated model and quantization, is a measurement,
> and any vendor or integrator figure quoted without those
> conditions should be treated as marketing. The methodology is the
> deliverable; the bands are placeholders with the arithmetic shown.

---

## 8. Growth path

Land at the deployment tier the workload justifies; expand by adding nodes, hosts, or
departments without changing the data model or governance invariants
*[proposed]*. Within the dedicated form this is scale-out from the
8-server floor. The converged form is not a rung on the same ladder: a
deployment does not grow into Axon by adding a few hosts, it crosses a
32-server, POSIX-only threshold into a different topology, and whether
a namespace migrates between dedicated and Axon forms without a copy is
a §11 validation question, not an assumed property. Because the periphery is swappable (§03), growth can also mean substituting
a semantic database or memory tree that fits the larger scale, under the
conformance profile (§11) — a designed migration, not a re-platforming.

---

## 9. Limits of the sizing guidance

Beyond the published minimums and overheads above, no capacities or
performance figures are asserted here. Departmental sizing numbers must come from the
validation programme (§11) measured against the workload variables above, not
from extrapolating vendor headline figures — including the credited
VAST lab multipliers in §05, which are evidence about a Layer 4 path,
not a sizing table. No validated WEKA-plus-AMD departmental reference
configuration was found in the public material reviewed: Helion is the
closest AMD rack design and is a blueprint without a BOM, WEKA on
Instinct is WEKA-tested rather than AMD-validated (§05), and the
Venice-host and Pensando network-space questions above are open.
*[open by design: no public WEKA/AMD departmental-scale reference
configuration suitable for citation; §11 milestone]* Until §11 produces measured numbers, the honest sizing
statement for the complete solution is the floor table, the protocol
overheads, and the workload variables — stated conditionally, as the
completeness claim itself is (§00, §11).
