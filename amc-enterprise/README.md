# AMC-Enterprise

**A complete solution vision: a reference architecture for the enterprise Agent Memory Commons.**

> **Status: v0.1, published 2026-12-23.** This document set is a reference architecture
> with a worked selection example. It is not a deployment report, not a
> product announcement, and not a claim that the complete solution described
> here has been implemented as described. Where a component runs today in the Agent Memory
> Commons, the text says so; where a capability is vendor-documented, the text
> says that; where something is proposed, the text says that too. See
> [Positioning and method](docs/00-positioning.md) for the epistemic rules
> that govern every claim in this repository.

Author: Gary Garcia.

## What this is

AMC-Enterprise is a complete solution vision, stated as a reference
architecture: five service layers, governance invariants, identity and
audit, an observability posture, and deployment sizing, composed as one
system rather than assembled from parts after the fact. It is a fork of the
**Agent Memory Commons (AMC)** ([garciacionet-alt/AI_Articles](https://github.com/garciacionet-alt/AI_Articles)) — related to and building on that work, but
separate from it. The AMC is a shared memory environment in which multiple
agents and people work against common services: a semantic memory, an
indexed memory tree, and a shared filesystem/workspace *[runs today]*.
AMC-Enterprise takes that commons as its ancestor and completes the vision
for the enterprise: many users, many agents, formal identity and audit
requirements, shared computed context, and inference infrastructure inside
the enterprise's own boundary rather than in a hyperscale cloud.

Departmental is a deployment tier of this solution (§08), not its identity.
The same complete architecture deploys at workgroup, departmental, and
enterprise footprints; what changes across tiers is scale and tenancy, not
what the solution is.

The five service layers of the complete solution:

1. **Layer 1 — Semantic memory** — vector search, light retrieval-augmented generation,
   and the repository of record for objects that need attribution and
   observability. Worked example: **Engraphis**.
2. **Layer 2 — Indexed memory tree** — searchable, cross-linked, human- and
   machine-readable text. Worked example: **Obsidian**.
3. **Layer 3 — Shared filesystem / workspace** — project-organized repository for many
   users.
4. **Layer 4 — KV-cache sharing** — computed inference context as a shared asset.
   Worked example: **AMD Infinity Context (AIC)** as the sharing mechanism,
   over **WEKA** NeuralMesh with Augmented Memory Grid as the data plane
   (see §05 for the current backend status, stated plainly).
5. **Layer 5 — Inference infrastructure** — worked example: an **AMD** rack
   (EPYC processors, Instinct accelerators, Pensando networking).

In the worked example, the AMD rack and WEKA are the fixed core — against
the criteria in §05, and subject to the validation programme in §11; the
combination is not claimed as already validated. The semantic
database, indexed memory tree, agent harness, embedding model, and identity
provider are swappable by design, subject to a conformance profile that
preserves the commons' governance invariants: authenticated attribution,
provenance, supersession, access control, and audit.

**AIC makes shared context fast; AMC-Enterprise is the complete governed
solution that makes shared context trustworthy and reusable** across agents,
sessions, and departments. AMD Infinity Context is one mechanism within
that solution — the Layer 4 KV-sharing mechanism in the worked example. It
moves computed context between inference hosts and shares it. It does not
govern that context, and does not claim to: attribution, provenance,
supersession, access control, and audit are properties of the complete
solution, in Layers 1–3 and the governance invariants. AMC-Enterprise is
not an add-on to AIC and not a competitor to it; AIC is a component the
vision incorporates. The layer boundary is stated in
[00 — Positioning](docs/00-positioning.md).

## How to read this

- [00 — Positioning and method](docs/00-positioning.md): what kind of
  document this is, and how technology selections are argued.
- [01 — Problem and personas](docs/01-problem-and-personas.md)
- [02 — Requirements](docs/02-requirements.md): numbered requirements and
  non-goals.
- [03 — Architecture](docs/03-architecture.md): the five service layers, the
  fixed/swappable contract, and the data-object promotion path.
- [04 — Data model](docs/04-data-model.md): entities and relationships.
- [05 — Selection: data/memory plane](docs/05-selection-data-plane.md):
  WEKA as worked example, weighed against DDN and VAST Data.
- [06 — Selection: semantic memory](docs/06-selection-semantic-memory.md):
  Engraphis as worked example, with named alternatives.
- [07 — Selection: indexed memory tree](docs/07-selection-memory-tree.md):
  Obsidian as worked example, with named alternatives.
- [08 — Sizing and deployment tiers](docs/08-sizing-and-tiers.md): sizing by workload,
  not headcount.
- [09 — Enterprise delta](docs/09-enterprise-delta.md): identity, tenancy,
  audit, retention, keys.
- [10 — Observability](docs/10-observability.md): elements that exist, the
  layer that does not, and candidate seams.
- [11 — Validation plan](docs/11-validation-plan.md): proposed validation
  program and conformance profile.
- [12 — Open problems](docs/12-open-problems.md): candidly unsolved items,
  observability first.
- [References](references.md): public sources for vendor and competitor
  claims. Claims awaiting source verification are marked `[VERIFY: …]` in
  the text and collected in the changelog.

Diagrams live in [`diagrams/`](diagrams/) as Mermaid sources; architecture-
level entity and interface schemas live in [`schemas/`](schemas/).

## Conventions

- **Epistemic labels.** *[runs today]* — operating in the Agent Memory
  Commons. *[vendor-documented]* — claimed in a vendor's public material,
  cited in [references.md](references.md). *[proposed]* — part of this
  reference architecture, not known to exist as described.
- **Conditional verbs.** Selections follow from stated criteria. A reader who
  weights the criteria differently should reach a different selection; the
  text tries to make that easy.
- **Layers and tiers.** Service layers are the five functions (Layer 1
  semantic memory through Layer 5 inference); deployment tiers are the
  workgroup/departmental/enterprise footprints of §08. "Tiering" means
  storage/cache tiering only.
- **Alternatives are mentioned, not surveyed.** Each swappable layer names one
  or two alternatives in a clause, as evidence that the swap point is real.

## License

License decision pending; see [LICENSE](LICENSE). Until a license is
recorded there, no reuse rights are granted by this draft.
