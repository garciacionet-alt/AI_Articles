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
Organized by project — namespace per project, or project attribution enforced at retrieval (section 4; REQ-ACC-10). **Agents reach it through MCP tools, never by opening database files** (section 2). Answers REQ-GOV-01…05.

### Layer 2 — Indexed memory tree

Searchable, cross-linked, human- and machine-readable text. This is the
**inspectable layer**: a person can open it, read it, diff it, and correct
it. Its index is derived and rebuildable; the text is the truth. Worked
example: **Obsidian** (see
[07 — Selection: indexed memory tree](07-selection-memory-tree.md)).
Organized by project — vault or top-level tree per project, or policy-scoped within one tree (section 4; REQ-ACC-10). **Agents reach it on the filesystem, as plain text** (section 2). Answers REQ-ACC-02.

The division of labor with Layer 1 is deliberate: memory-tree search finds
*documents a human can read*; semantic retrieval finds *claims an agent can
cite*. A deployment that collapses these into one store loses either
inspectability or governance, and usually both.

### Layer 3 — Shared filesystem / workspace

Project-organized repository for artifacts and drafts in flight, accessed by
many users under ACLs. The **working layer** — and, for agents, a home:
per-agent shares, project shares, and scratch are specified in section 3
below. Share provisioning is bounded by project (section 4; REQ-ACC-12). Answers REQ-ACC-03 and REQ-ACC-05…12.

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
versions are cited per deployment. Model weights are a governed
library on the namespace with a resident-set cache on each inference
host, and GPU count is sized from measured session demand —
concurrency, tokens per second, latency SLOs — by the methodology in
§08 section 7. Answers REQ-INF-01.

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

**Hosting placement: Layers 1 and 2 run on AMD EPYC CPU hosts in the
fixed-core rack — not on GPU nodes, and not on the storage backends.**
*[proposed]* The semantic database and the indexed-memory application are
CPU-and-RAM services: vector search, lexical search, and claim governance
are latency work, not accelerator work, and placing them on Instinct
nodes would spend GPU capacity and GPU-node power on services that never
touch a tensor core. Equally, they do not run on WEKA backend servers,
whose cores and RAM are committed to the data plane and its protocol
services (§08). The placement is therefore three host classes in one
rack: EPYC compute hosts for Layers 1 and 2 (plus gateway, identity, and
policy enforcement), Instinct hosts for Layer 5 inference, and WEKA
backends for the namespace Layers 2, 3, and 4 share. Data lives on the
WEKA namespace; the EPYC hosts carry working copies and derived indexes
on local NVMe cache, rebuildable from the namespace. One deliberate
exception: embedding generation during bulk corpus ingestion is
accelerator-shaped work, and the embedding service may borrow Instinct
capacity as a scheduled batch tenant (§08) — borrowing, not residency,
so inference keeps priority and the memory services keep their own hosts.
Host sizing by tier is in §08 section 6.

### How agents reach Layers 1 and 2 — MCP for claims, filesystem for text

**The two memory layers present two different faces to agents, and the
difference is deliberate.** *[proposed]* Layer 1 is a governed service:
the semantic database **publishes via MCP** (Model Context Protocol),
and agents call tools — search, assert, supersede, resolve quarantine —
rather than opening database files. Layer 2 is inspectable text: agents
**access indexed memories on the filesystem**, through the same
POSIX/SMB/NFS doors as every other file, reading and writing plain
Markdown with wikilinks. No special API is required to read the tree,
and no filesystem access is permitted to the claims store. Each layer
is reached the way its governance model demands:

| | Layer 1 — Semantic memory via MCP | Layer 2 — Indexed memory tree via filesystem |
|---|---|---|
| **Interface** | MCP tool calls: `search`, `assert`, `supersede`, quarantine resolution; structured arguments and results | Files: read, write, rename plain-text documents; wikilinks are text, search is an index over the files |
| **Identity** | Authenticated agent identity stamped at the gateway on every call; attribution cannot be self-asserted | Filesystem identity under commons policy; writes attributed by share ACLs and audit, as in Layer 3 |
| **Governance enforcement point** | Inside the service, before ranking: project scope, provenance, confidence, supersession, secret rejection, quarantine | At the namespace and in the promotion act: project-scoped vaults/exports, membership-derived ACLs; the text itself carries no enforcement |
| **Failure modes** | Service unavailable means claims unavailable — failover to the redundant host (below); a malformed call is rejected, never partially written | Index unavailable means search degrades, text remains readable; a bad edit is a file version, recoverable by snapshot, visible to any reader |
| **Why this face** | Claims must be believed, so every read and write passes the governance checkpoint | Documents must be inspectable, so nothing stands between a reader — human or agent — and the text |

**Both services are shared across redundant servers; no single host
owns a project's memory.** *[proposed]* Layer 1 runs per project shard
as an active/passive pair (active/active read replicas where the
worked example supports them): one writer host per shard at a time,
a standby ready to take the MCP endpoint over, authoritative data on
the namespace, local NVMe holding only rebuildable index cache and
write-ahead state. Layer 2's text needs no failover at all — it lives
on the redundant namespace — and its derived index service runs the
same paired pattern, since a lost index is a rebuild, not a loss.
Failover is therefore an endpoint moving between hosts, measured in
an index reload, not a recovery operation; and a host failure degrades
one shard's write path briefly rather than taking a project's memory
with it. Sizing and pairing by tier are in §08 section 6.

> **Worth knowing:** the asymmetry is the security model. An agent
> with filesystem access to the tree can read everything its project
> membership allows — that is the point of inspectable text. The same
> agent has no filesystem path to the claims store at all: the only
> door is MCP, where identity is stamped, scope is enforced before
> ranking, and every assertion is audited. Governance that can be
> bypassed by opening a file is not governance.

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
governed acts of section 6; the share is where work is *done*, the tree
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

## 4. The project as organizing unit *[proposed]*

**An enterprise commons does not serve "users"; it serves employees,
their agents, and the projects both belong to.** An employee may operate
several agents — an interactive assistant, a research agent, a batch
pipeline — and participate in several projects at once. Each project is
a sharing boundary: the people working on it, and the agents they bring
to it, share memories with each other because they are working on the
same thing, and with nobody else by default (REQ-ACC-09). Department
and tenancy (§09) bound the infrastructure; the project bounds the
knowledge. Conflating the two — one department-wide memory everyone can
read — is how a commons becomes a leak with good search.

The relationships are many-to-many, and the architecture states them
plainly:

| Relationship | Shape | Consequence |
|---|---|---|
| Employee → agents | One employee, one or more agents | Each agent keeps its own identity and home share (§03 section 3); attribution resolves to the agent, authority derives from the employee |
| Employee → projects | One employee, one or more projects | Membership is per project, with a role; leaving a project revokes that project's memory, not the employee's other work |
| Agent → projects | An agent acts in the projects policy grants it | An agent does not inherit every membership its owner holds; a research agent chartered for one project must not read another project's claims because its owner happens to belong to both |
| Project → memories | Claims, tree nodes, shares, and cached KV carry project scope | Visibility is decided by membership and policy at retrieval time, before ranking (REQ-ACC-10) |

**Memory visibility is scoped by project membership, enforced before
retrieval.** Every governed claim (Layer 1) and tree node (Layer 2)
carries its project attribution, and a retrieval — semantic search,
tree search, or KV lookup — is evaluated against the requester's
memberships before results are ranked or cache hits are served
(REQ-ACC-10, REQ-GOV-09). Filtering after ranking is not enforcement:
the ranking itself leaks (a result count, a snippet, a cache hit that
should not exist). Personal memory — an employee's or agent's own
subspace, outside any project — remains a first-class scope beside
project memory, so not everything an agent learns must be filed under
a project to be kept.

**Organization by configuration or by policy — either discharges the
requirement, and deployments may mix them.** By configuration, each
project gets its own workspace or namespace in semantic memory, its
own vault or top-level tree in the indexed memory tree, and its own
share set in the workspace layer: the boundary is structural, and a
misconfigured query cannot cross it because there is nothing to query
across. By policy, one store carries project attribution on every
object and the gateway enforces membership on every read and write:
the boundary is logical, cheaper to provision for many small projects,
and exactly as strong as the enforcement point. The architecture's
preference, stated as guidance rather than requirement: configuration
for projects whose material is restricted (the boundary should survive
a policy bug), policy for the long tail of ordinary projects (the
boundary should not cost a provisioning project of its own). §06 and
§07 state what each layer's worked example supports.

**Share provisioning is bounded by project.** When a project is
chartered, it is provisioned as one unit (REQ-ACC-12): a project share
with its quota and snapshot schedule, a commons-inbox path where
members drop material for promotion, and the SMB/CIFS export through
which the project's people see both from Windows and Mac desktops —
the human door of section 2, scoped to the project. The export's
access list is derived from project membership, not maintained by
hand: joining the project grants the share, leaving revokes it, and
the derivation is auditable (REQ-GOV-06). Agent home shares stay
per-agent (REQ-ACC-05) — what the project bounds is everything
*shared*: project artifacts, project memory, and the human-visible
exports of both. When a project closes, its share set, tree, and
semantic namespace are archived together under retention policy
(REQ-ENT-03), so the project's record survives as a record, not as
orphaned folders in three systems.

**Cross-project sharing is a governed act, not a default.**
(REQ-ACC-11) A claim, document, or artifact moves from one project to
another — or to a department-wide shared subspace — by promotion or
policy grant naming the source project, the target audience, and the
scope, with attribution preserved and the act audited, exactly as
promotion between layers is governed (section 6). This is the
pleasant path, not merely the safe one: a project that publishes its
findings to the department is making a contribution the commons can
credit, and a reader in another project can trust what they find
because someone chose to share it, under policy, rather than because
the walls were never built.

> **Worth knowing:** project scoping is also what makes the sizing in
> §08 honest. Quotas, snapshot schedules, and retention attach to
> projects as provisioned units, so capacity planning counts projects
> and their memberships — a variable an enterprise actually knows —
> instead of guessing at undifferentiated "corpus growth."

---

## 5. Fixed core, swappable periphery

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

## 6. Data-object promotion path *[proposed]*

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

## 7. Interfaces

Architecture-level interfaces (schemas in [`../schemas/`](../schemas/)):

- **Memory interface** — published via MCP: search, assert, supersede,
  and quarantine-resolve tools, with authenticated agent identity
  stamped at the gateway on every call; agents never open database
  files (REQ-GOV-01).
- **Tree interface** — the filesystem itself: read/write cross-linked
  plain text through the POSIX/SMB/NFS doors, search via derived
  index; index rebuild from text must always be possible
  (REQ-ACC-02).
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

## 8. Diagram

See [`../diagrams/architecture.mmd`](../diagrams/architecture.mmd).
