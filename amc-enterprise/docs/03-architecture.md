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
many users under ACLs. The **working layer**. Answers REQ-ACC-03.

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

## 3. Fixed core, swappable periphery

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

## 4. Data-object promotion path *[proposed]*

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

## 5. Interfaces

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

## 6. Diagram

See [`../diagrams/architecture.mmd`](../diagrams/architecture.mmd).
