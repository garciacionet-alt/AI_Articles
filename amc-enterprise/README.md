# AMC-Enterprise

**A reference architecture for governed, shared agent memory in the enterprise.**

**AMC-Enterprise is a complete solution vision** for the enterprise Agent Memory
Commons: five service layers — semantic memory, an indexed memory tree, a
shared workspace, KV-cache sharing, and inference infrastructure — composed
under one governance model of authenticated attribution, provenance,
supersession, access control, and audit. It is a fork of the
[Agent Memory Commons](https://github.com/garciacionet-alt/AI_Articles),
extending a working shared-memory environment for agents and people to
enterprise scale: many users, many agents, formal identity and audit, shared
computed context, and inference inside the enterprise's own boundary.

> **A note on how to read the claims.** Every claim in this document set
> carries an epistemic label — *[runs today]*, *[vendor-documented]*, or
> *[proposed]* — so that what operates, what vendors document, and what this
> architecture proposes are never blurred together. The distinction is
> load-bearing: completeness claims are conditional on the validation
> programme (§11), and open problems are listed plainly (§12), not smoothed
> over. See §6 below and [00 — Positioning and method](docs/00-positioning.md).

---

## 1. The problem

**Enterprises adopting AI agents accumulate a memory problem before they
accumulate a model problem.** Each agent, harness, and vendor tool keeps its own
context, in its own format, under its own access rules. Knowledge asserted by
one agent cannot be found, trusted, or reused by another; computed context is
discarded and recomputed at full GPU cost; and no one can answer the questions
an enterprise must answer about its own information: who asserted this, on
what evidence, who may see it, what replaced it, and what must be forgotten.

The result is duplicated work, inconsistent answers, ungoverned data exposure,
and inference spend that grows with context length rather than with value.
Point solutions address fragments — a vector store here, a cache tier there —
but the enterprise needs the whole: memory that is shared, governed, and
reusable across agents, sessions, and departments.

---

## 2. The solution

**AMC-Enterprise defines that whole as five service layers** under a single
governance model. Three layers operate today in the Agent Memory Commons; the
architecture completes the vision with shared computed context and enterprise
inference.

| Layer | Function | Worked example |
|---|---|---|
| **1 — Semantic memory** | Governed claims with attribution, provenance, confidence, and supersession; vector search and light retrieval-augmented generation | Engraphis |
| **2 — Indexed memory tree** | Searchable, cross-linked, human- and machine-readable text; the inspectable record | Obsidian |
| **3 — Shared workspace** | Project-organized filesystem for many users and agents under access control | Multi-protocol namespace |
| **4 — KV-cache sharing** | Computed inference context as a shared, reusable asset across hosts and sessions | AMD Infinity Context over WEKA |
| **5 — Inference infrastructure** | Enterprise inference inside the customer's boundary | AMD EPYC + Instinct + Pensando |

**Governance is not a sixth layer bolted on afterwards.** Authenticated
attribution, provenance, supersession instead of erasure, access control, and
audit are invariants every layer must preserve — including cached KV, which
inherits the classification of the material it was computed from and is
invalidated when its source claims are superseded or revoked.

---

## 3. Architecture at a glance

**Fixed core, swappable periphery.** In the worked example, the AMD rack and
the WEKA data plane are the fixed core — selected against stated criteria
(§05) and subject to the validation programme (§11). The semantic database,
memory tree, agent harness, embedding model, and identity provider are
swappable by design, provided a substitute meets the conformance profile
(§11) and preserves the governance invariants. Customization at the swap
points is where integrators differentiate; the invariants are where the
architecture does not bend.

**One namespace, three doors.** Layers 2, 3, and 4 share a single data-plane
namespace, reached through three access paths: a hot POSIX-over-RDMA door for
agents, GPU servers, and KV traffic inside the inference fabric; SMB/NFS doors
for the people and applications that already speak those protocols; and an S3
door for pipelines and programmatic access. Governance is the authority;
protocol access controls are its enforcement.

**Agent file shares.** Layer 3 gives every registered agent a durable,
quota-bounded home share under its own identity — beside shared project
shares and ephemeral scratch — snapshotted, tiered when cold, and reached
through the same namespace's POSIX, SMB/NFS, and S3 doors, whose differing
locking and ACL semantics are stated plainly (§03, §05, §08).

**The project is the organizing unit.** Employees operate one or more
agents and participate in one or more projects; each project shares
memory with its members — people and their granted agents — and with
nobody else by default. Semantic memory and the memory tree are
organized by project, by configuration or by policy; share provisioning,
including the SMB/CIFS exports people see, is bounded by project; and
cross-project sharing is a governed, credited act rather than ambient
readability (§03, §06, §07, §09).

**Two faces for agents.** Semantic memory publishes via MCP — agents
call search, assert, and supersede tools with identity stamped at the
gateway, and never open database files — while indexed memories are
accessed on the filesystem as plain text through the same doors as
every other file. Both services run shared across redundant servers,
so no single host owns a project's memory (§03, §06, §07).

**Promotion path.** Data objects mature across layers with provenance
preserved at each step:

```
workspace document ──► memory-tree document ──► governed claim ──► KV cache
     (Layer 3)              (Layer 2)              (Layer 1)        (Layer 4)
```

Working material becomes inspectable record, inspectable record becomes
attributed claim, and attributed claims become shared computed context — each
transition governed, audited, and reversible by supersession.

**The AIC boundary.** AMD Infinity Context (AIC) is the Layer 4 mechanism in
the worked example. AIC makes shared context fast; AMC-Enterprise is the
complete governed solution that makes shared context trustworthy and
reusable. AIC moves computed context between inference hosts; it does not
govern that context, and does not claim to. Attribution, provenance, access
control, and audit belong to the solution around it. The current backend
status — including which storage systems are named AIC backends today and
which are announced — is stated plainly in §05.

---

## 4. Worked example

**The architecture is argued through a worked selection example:** an AMD
inference rack (EPYC processors, Instinct accelerators, Pensando networking)
with WEKA NeuralMesh and Augmented Memory Grid as the data and memory plane,
Engraphis as the semantic memory, and Obsidian as the memory tree. Each
selection chapter states its criteria first, weighs named alternatives against
them, credits competitors where they are stronger, and reaches conditional
conclusions: a reader who weights the criteria differently should reach a
different selection, and the text is written to make that possible.

**The combination is proposed, not claimed as validated.** Completeness claims
are conditional on the validation programme in §11, whose first milestone —
WEKA as an AIC backend with governance hooks demonstrated — is concrete and
bounded.

**Deployment is sized by workload, not headcount,** across workgroup,
departmental, and enterprise tiers (§08). Departmental is a footprint of the
solution, not its identity; the same architecture and governance model apply
at every tier.

**Every tier is configurable in every dimension.** The solution is
designed for GSI and VAR implementation, and its sizing methodology
(§08) treats persistent storage, KV-cache pool, GPU count, host
servers, semantic memory, and indexed memory as independent knobs,
each set by its own measured demand variable. A small team with
long-running projects buys retention and corpus volume; a large team
with demanding projects buys KV cache and GPUs; neither buys the
other's shape. Memory elements are swappable by customer preference
under the conformance profile, so customers buy only what they need.
The approach is described in full; §11's validation programme turns
its planning bands into measured reference configurations.

---

## 5. Document roadmap

| Document | Purpose |
|---|---|
| [00 — Positioning and method](docs/00-positioning.md) | What kind of document this is; criteria-first selection method; epistemic rules |
| [01 — Problem and personas](docs/01-problem-and-personas.md) | The enterprise memory problem and the people the solution serves |
| [02 — Requirements](docs/02-requirements.md) | Numbered, traceable requirements and explicit non-goals |
| [03 — Architecture](docs/03-architecture.md) | Five service layers, agent file shares and protocol options, fixed/swappable contract, three doors, promotion path |
| [04 — Data model](docs/04-data-model.md) | Entities and relationships: agents, claims, provenance, policies, objects |
| [05 — Selection: data/memory plane](docs/05-selection-data-plane.md) | WEKA worked example weighed against VAST Data and DDN; AIC backend status |
| [06 — Selection: semantic memory](docs/06-selection-semantic-memory.md) | Engraphis worked example; attribution as the load-bearing criterion |
| [07 — Selection: indexed memory tree](docs/07-selection-memory-tree.md) | Obsidian worked example with named alternatives |
| [08 — Sizing and deployment tiers](docs/08-sizing-and-tiers.md) | Sizing methodology (every tier configurable); workload-based sizing; published minimums; agent-share sizing model; resource profile by layer; model-storage reservation and GPU sizing methodology; growth path |
| [09 — Enterprise delta](docs/09-enterprise-delta.md) | Identity, tenancy, audit, retention, and keys at enterprise scale |
| [10 — Observability](docs/10-observability.md) | Elements that exist, the layer that does not, and candidate seams |
| [11 — Validation plan](docs/11-validation-plan.md) | Validation programme, conformance profile, vendor questions |
| [12 — Open problems](docs/12-open-problems.md) | Unsolved items stated plainly, observability first |
| [Diagrams](diagrams/) | Mermaid sources: architecture and entity-relationship model |
| [Schemas](schemas/) | Architecture-level entity and interface sketches |
| [References](references.md) | Public sources for vendor and competitor claims, with retrieval dates |
| [Changelog](CHANGELOG.md) | Version history and open items by disposition |

---

## 6. Method

**Every claim carries an epistemic label.** *[runs today]* — operating in the
Agent Memory Commons. *[vendor-documented]* — claimed in a vendor's public
material and cited in the references. *[proposed]* — part of this reference
architecture, not known to exist as described. Vendor and competitor claims
are traceable to public sources with page and retrieval dates; where public
material is contradictory or silent, the text says so rather than resolving
the gap by assertion. Open problems are listed in §12, not smoothed over.

---

## 7. Status, author, and license

Version 0.1, published 2026-12-23. This is a reference architecture with a
worked selection example — not a deployment report and not a product
announcement.

**Author.** Gary Garcia.

**License.** Documentation text is licensed under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); schemas and diagram
sources under [Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0).
See [LICENSE](LICENSE).
