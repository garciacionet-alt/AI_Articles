# 03 — Architecture

## 1. Five service layers

**The AMC shares three service layers between agents *[runs today]*.** AMC-Enterprise
adds Layers 4 and 5. Each layer has a distinct job; overlaps are
addressed explicitly below.

### Layer 1 — Semantic memory

Vector search, light retrieval-augmented generation, and the repository of
record for data objects that need attribution and observability. This is the
**governed-claims layer**: memories are claims with provenance, confidence,
and supersession history, corrected by superseding rather than erasing,
quarantined when they conflict, and rejected when they contain secrets.
Worked example: **Engraphis** (see
[06 — Selection: semantic memory](06-selection-semantic-memory.md)).
Answers REQ-GOV-01…05.

### Layer 2 — Indexed memory tree

Searchable, cross-linked, human- and machine-readable text. This is the
**inspectable layer**: a person can open it, read it, diff it, and correct
it. Its index is derived and rebuildable; the text is the truth. Worked
example: **Obsidian** (see
[07 — Selection: indexed memory tree](07-selection-memory-tree.md)).
Answers REQ-ACC-02.

The division of labor with Layer 1 is deliberate: memory-tree search finds
*documents a human can read*; semantic retrieval finds *claims an agent can
cite*. A deployment that collapses these into one store loses either
inspectability or governance, and usually both.

### Layer 3 — Shared filesystem / workspace

Project-organized repository for artifacts and drafts in flight, accessed by
many users under ACLs. The **working layer** — and, for agents, a home:
per-agent shares, project shares, and scratch are specified in section 3
below. Answers REQ-ACC-03 and REQ-ACC-05…08.

### Layer 4 — KV-cache sharing

Computed inference context as a shared, persistent asset: any authorized
inference host can serve any session with cache hits intact, rather than
recomputing prefill or pinning sessions to the host that first computed their
context *[vendor-documented for the worked example; see §05]*. Governance
note: a KV cache materialized from restricted material is itself restricted
(REQ-GOV-07), inherits its sources' ACLs (REQ-GOV-09), and must be
invalidated when its sources are superseded or revoked (REQ-GOV-08), which
requires cache-key identity bound to claim/document versions
(REQ-GOV-10). Answers REQ-INF-02 and REQ-GOV-08…10.

Worked-example mechanism: **AMD Infinity Context (AIC)**, AMD's open
KV-cache storage tier for distributed inference on Instinct
*[vendor-documented]* [12][13]. The stack as AMD describes it: llm-d on
Kubernetes for orchestration, vLLM for serving (SGLang to follow),
LMCache for KV block management, NIXL for transfer (AMD co-maintains
NIXL), hipFile/AIS for GPU-direct storage I/O bypassing the CPU, and
Pensando AI-NICs as the primary network path (Broadcom Thor2 and
Mellanox planned). Storage backends initially attach over NFS-over-RDMA;
object-over-RDMA, WekaFS, Lustre, and IBM GPFS are named as to follow
(see §05 — the backend status matters and is stated there plainly).
Upstream-first, with no proprietary layer, is AMD's stated posture [12].

Maturity, labeled honestly: the public `ROCm/rocm-aic` repository is an
early-access technology preview, with production use not recommended
*[vendor-documented]* [13]. AMD's roadmap claims — September 2026 tech
preview, Q4 2026 launch, H1 2027 hipObject — are vendor roadmap, cited
as such, not established fact [12]. This architecture therefore treats
AIC as the Layer 4 mechanism to build on and validate (§11), not as a
finished substrate whose properties can be presumed.

The layer boundary: **AIC moves computed context; the commons governs
it.** AIC decides how KV blocks are stored, transferred, and hit. The
commons decides what context exists, who asserted it, who may reuse it,
when it is promoted to KV, and when cached KV stops being true. Neither
layer substitutes for the other.

### Layer 5 — Inference infrastructure

Departmental inference inside the department's boundary. Worked example: an
AMD rack — EPYC processors, Instinct accelerators, Pensando networking —
with an open inference software stack *[vendor-documented]*: the Helion
enterprise configuration (up to 16 Instinct MI350P; blueprint, no published
bill of materials) is the closest departmental-scale AMD rack publicly
described, and ROCm 10.2's compatibility matrix validates vLLM 0.32 and
SGLang 0.5.21 (see §08 and references). Specific generations and software
versions are cited per deployment. Answers REQ-INF-01.

---

## 2. One namespace, three doors

In the worked example, Layers 2, 3, and 4 live in one WEKA NeuralMesh
namespace, addressed through three doors (see §05 for the selection
argument):

- **Hot door — POSIX over RDMA.** Agents, GPU servers, KV-cache layer. Confined to
  the inference fabric; never exposed to the office LAN.
- **Human door — SMB/NFS.** Department shares, document drop zones, the
  commons inbox where human knowledge enters governed memory.
- **API door — S3.** Applications, ingestion pipelines, tiering to object
  storage.

Policy is defined once in the commons and enforced at every door; protocol
ACLs are enforcement mechanisms, not the authority (REQ-GOV-06, REQ-ACC-01).
Layer 1 may run on the same namespace but is a swappable layer, not a
property of the storage.

---

## 3. Agent file shares *[proposed]*

**An agent without a file share is a tenant in someone else's home
directory.** Its working files land on whichever host ran it, under
whatever service account the harness happened to use, with no quota, no
snapshot, and no answer to "where does this agent's work live, and who may
read it?" Layer 3 answers that question as architecture, not as an
accident of deployment (REQ-ACC-05…08). Four share classes cover the
workspace layer:

| Share class | Owner | Durability | Typical contents |
|---|---|---|---|
| **Agent home share** | One registered agent | Durable; snapshotted | Working files, drafts, tool state, retained logs, artifacts awaiting promotion |
| **Project share** | A project or workgroup | Durable; snapshotted | Shared artifacts and drafts in flight; the human–agent collaboration surface |
| **Scratch** | A session | Ephemeral; never snapshotted or backed up | Intermediate computation, unpacked corpora, build trees, temporary exports |
| **Commons inbox** | The commons | Durable until dispositioned | Human drop zone where knowledge enters governed memory (§03 section 2) |

**Scratch and durable space are different contracts, and conflating them
is expensive in both directions.** Scratch is sized for concurrent
sessions and performance, carries a time-to-live, and is excluded from
snapshots, tiering, and retention — losing it costs recomputation, not
knowledge. Home and project shares are sized for retained volume (§08),
snapshotted on a stated schedule, and tiered to object storage when cold
(REQ-ACC-07). An agent that writes durable work to scratch, or scratch
volume to its home share, breaks the contract; the harness, not the
agent's discretion, should place each write.

**Identity-bound access is the point.** A home share is provisioned when
an agent is registered, with access bound to that agent's scoped identity
(REQ-ENT-01) — readable by the agent, by its owning workgroup under
policy, and by auditors, and by no other agent by default. Writes arrive
attributed to the agent, not to a shared service account, so the audit
trail (REQ-GOV-06) can answer who wrote a file with the same confidence
it answers who asserted a claim. Project shares invert the default:
membership is the access list, and every member — human or agent — writes
under its own identity. When an agent is retired, its home share is
archived under retention policy (REQ-ENT-03), its promoted artifacts
already living in the tree and semantic memory; the share is evidence of
how the work was done, and deleting it on retirement would destroy
exactly the record an auditor later wants (REQ-ACC-06).

**Quotas, snapshots, and versioning keep shares governable.** Each share
carries a capacity quota by agent class (§08) with a soft warning before
hard refusal, so one runaway agent fills its own share and stops, rather
than filling the namespace and stopping everyone. Snapshots give
point-in-time recovery of a share — the workspace analogue of
supersession: a bad bulk edit, a corrupted artifact tree, or a
compromised agent can be rolled back to a stated point, and the rollback
itself is audited. Snapshot retention is a costed policy, not a default
(§08): retention days multiplied by daily churn is capacity the
deployment pays for. Where the data plane offers object versioning on
the S3 door, it complements snapshots for artifact buckets; it does not
replace share-level snapshots, because versioning semantics differ by
door (below).

**The promotion path starts here.** A draft in an agent's home share, or
an artifact in a project share, is Layer 3 material: attributed,
quota-bounded, recoverable, but not yet governed knowledge. Promotion to
the memory tree (Layer 2) and assertion as a claim (Layer 1) are the
governed acts of section 5; the share is where work is *done*, the tree
is where it becomes *inspectable*, and semantic memory is where it
becomes *believed*. Keeping those apart is what lets agents work messily
in their own shares without polluting the commons — and lets the commons
refuse a promotion without confiscating the workspace.

### Protocol options for shares

**The same share can be reached through several doors; the doors are not
interchangeable.** Protocol choice is a semantics choice (REQ-ACC-08):

| Door | Who uses it | Semantics that matter | Choose it when | Caveats |
|---|---|---|---|---|
| **POSIX over RDMA** | Agents, GPU servers, inference hosts | Full POSIX: byte-range locking, rename atomicity, memory-mapped files, parallel metadata | Agent home/project shares on the inference fabric; corpus and KV-adjacent data | Native client on every host; confined to the inference fabric, never the office LAN |
| **NFS** | Linux/Unix estates, legacy applications, human users on Unix | Close-to-open consistency; locking and ACL strength depend on NFS version (v3 vs v4.x) | Existing Unix estates must see the same shares without a native client | In the worked example, documented WEKA NFS mounts require `proto=tcp` — no NFS-over-RDMA transport is documented (§05) |
| **SMB** | Windows/Mac knowledge workers | Windows ACL model, opportunistic locking, change notification | Human collaboration on project shares and the commons inbox | POSIX and SMB/AD ACL semantics differ; commons policy is the authority, protocol ACLs the enforcement (§03 section 2) |
| **S3** | Applications, ingestion pipelines, tiering targets | Object semantics: no partial writes, no directory rename, versioning/locking are bucket features | Artifact buckets, pipeline exchange, cold tier for share contents | Not a filesystem; tools expecting paths, locks, or mmap do not belong here |

> **Worth knowing before mixing doors:** addressing the same file
> through two doors is not the same as safely writing it through both.
> In the worked example, WEKA documents that a lock taken by an SMB
> client is not honoured by an NFS client, or vice versa, with
> corruption risk on simultaneous cross-protocol writes
> *[vendor-documented]* (§05). The contract in this architecture:
> a file has one writing door at a time; other doors read, or write
> different files. A data plane that documents cross-protocol locking
> (§05) relaxes the contract; it does not remove the need to state it.

The default assignment follows from the table: agent home and project
shares are served POSIX-first inside the fabric, with SMB/NFS doors on
the same namespace for the humans who collaborate on them, and S3 for
pipelines and the cold tier. No copies, no ingestion gateway, no
translation lag (REQ-ACC-01) — but also no pretence that the doors are
semantically identical.

---

## 4. Fixed core, swappable periphery

Fixed in this worked example, against the criteria in §05 and subject to
the validation programme in §11: the AMD rack and WEKA. The combination is
not asserted as already validated; completeness claims in this document are
conditional on that programme. Swappable by design,
subject to the conformance profile in
[11 — Validation plan](11-validation-plan.md): semantic database, indexed
memory tree, agent harness, embedding model, identity provider
(REQ-MOD-01/02).

The invariants a substitution must preserve are REQ-GOV-01…10. An integrator
who swaps Engraphis for another semantic database, or Obsidian for another
memory tree, is exercising designed flexibility — provided the substitute
meets the profile. That proviso is the difference between modularity and
drift.

---

## 5. Data-object promotion path *[proposed]*

Data objects mature across layers, with provenance preserved at each step
(REQ-ACC-04):

```
workspace draft ──► memory-tree document ──► governed claim ──► KV cache
   (Layer 3)            (Layer 2)               (Layer 1)          (Layer 4)
```

Promotion is a governed act: asserting a tree document as a claim requires
attribution and evidence (REQ-GOV-01/02); materializing a claim into KV
cache inherits its restrictions (REQ-GOV-07). Demotion and disposition
follow retention policy (REQ-ENT-03). The entity model for this lifecycle
is in [04 — Data model](04-data-model.md).

---

## 6. Interfaces

Architecture-level interfaces (schemas in [`../schemas/`](../schemas/)):

- **Memory interface** — assert, supersede, quarantine-resolve, retrieve
  claims, with authenticated identity on every call (REQ-GOV-01).
- **Tree interface** — read/write/search cross-linked text; index rebuild
  from text must always be possible (REQ-ACC-02).
- **Workspace interface** — POSIX/SMB/NFS/S3 file access under commons
  policy (REQ-ACC-01/03).
- **KV interface** — publish, lookup, evict, and invalidate shared
  context entries, bound to source restrictions and source versions
  (REQ-INF-02, REQ-GOV-07…10). In the worked example this interface sits
  above AIC's block management; the commons supplies governance metadata,
  AIC supplies movement.
- **Telemetry interface** — OpenTelemetry-shaped traces with agent and
  memory-object identity (REQ-OBS-01; unsolved, see §10).

---

## 7. Diagram

See [`../diagrams/architecture.mmd`](../diagrams/architecture.mmd).
