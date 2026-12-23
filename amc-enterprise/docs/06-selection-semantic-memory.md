# 06 — Selection: semantic memory

## 1. Criterion

Layer 1 of the complete AMC-Enterprise solution (§00, §03): the governed
semantic memory whose claims the upper layers reuse and whose
supersessions must eventually invalidate cached context. The Layer 4
mechanism, AMD Infinity Context, moves that context at inference speed;
it does not govern it, and nothing in this selection is a claim about
cache performance.

The weighting, stated once and up front: in this reference architecture
**agent attribution is weighted first, above retrieval sophistication**,
and the weighting is load-bearing — it is the criterion that selects the
worked example in this chapter. Engraphis is named frequently below because
its mechanisms are what the conformance profile (§11) must specify, not
because the conclusion preceded the criterion. Weight retrieval benchmarks
or temporal graph reasoning first and a different selection follows; the
conclusion of this chapter is conditional on the weighting, and the
weighting is the claim. A workgroup commons is written by many agents and people, of
differing authority, over long periods. The central questions are therefore
who asserted a memory, on what evidence, with what confidence, and what
superseded it (REQ-GOV-01…04). Retrieval quality matters, but a fast answer
from an unauditable memory is a liability in a department, not an asset.

Attribution must be authenticated, not self-asserted: the gateway
authenticates agent identity and stamps it before ingestion (§03, §09). A
semantic database that records whatever identity string the writer supplies
does not meet REQ-GOV-01, whatever its other strengths.

---

## 2. Worked example: Engraphis

Engraphis is the semantic memory in the Agent Memory Commons *[runs today]*,
and it differentiates on the criterion weighted first here: it is designed
for workgroup use, where memories are claims with provenance, confidence,
and supersession history — corrected by superseding rather than erasing,
quarantined when they conflict, and rejected when they contain secrets.
In a commons, memory is not a cache of what was said; it is a record the
workgroup can audit. That is the property this architecture is unwilling to
trade away.

Engraphis's model maps directly onto the entity model in §04: Claim,
Evidence, ProvenanceLink, Supersession, and QuarantineItem are
generalizations of mechanisms Engraphis already operates in the AMC
*[runs today]*. A substitute semantic database must map its model onto the
same entities under the conformance profile (§11); Engraphis is the
reference implementation against which that profile is written.
Public citation: [engraphis.com](https://engraphis.com) and
[Coding-Dev-Tools/engraphis](https://github.com/Coding-Dev-Tools/engraphis)
(Apache-2.0 local core, retrieved 2026-12-23) [20]. The public root
documents scoped local memory, bi-temporal history instead of silent
overwrite, and bounded cited recall; this architecture cites the local core
only, and treats the hosted Team layer as a founding pilot, not a
generally available surface. Secret-rejection and quarantine are implemented in the public local
core and cited at file level *[implemented, main branch as of
2026-12-23]*: capture-time secret rejection that never includes the
matched value
([secrets.py](https://github.com/Coding-Dev-Tools/engraphis/blob/main/engraphis/core/secrets.py));
sticky quarantine of untrusted payloads, overriding approval, with
prompt-eligibility gating and inspection-only retention
([poisoning.py](https://github.com/Coding-Dev-Tools/engraphis/blob/main/engraphis/core/poisoning.py));
deterministic duplicate/refinement/contradiction/obsolescence conflict
detection — a standalone detector that never mutates storage; any
review-surface claim requires its own citation and is not asserted here
([conflicts.py](https://github.com/Coding-Dev-Tools/engraphis/blob/main/engraphis/core/conflicts.py));
and a bi-temporal schema (`valid_from`, `valid_to`,
`valid_to_recorded_at`, `ingested_at`) with `provenance` columns and an
`audit` table
([schema.py](https://github.com/Coding-Dev-Tools/engraphis/blob/main/engraphis/core/schema.py)).
Confidence defaults are not uniform across that schema: `memories`
defaults to 1.0, `edge_supports` confidence to 0.5, and `edges` carries
`weight` with no confidence column; `provenance` defaults to `'{}'`
across all three. These are moving `main`-branch citations; pin a commit
for an archival edition.

Two Engraphis properties deserve specific mention because they are easy to
undervalue in a feature comparison. First, **supersession as the correction
mechanism**: when the commons learns better, the prior claim remains,
marked superseded, so "what did we believe when we decided that?" stays
answerable. Second, **quarantine on conflict**: a write that contradicts
governed claims is held for resolution instead of winning by recency. In a
multi-agent commons, last-write-wins is an authority model nobody chose;
Engraphis refuses it by design.

---

## 3. Alternatives, mentioned

Each alternative is credited on the same criteria — attribution,
provenance, and update semantics — rather than surveyed. All three are
Apache License 2.0 in their public repositories and self-hostable
*[vendor-documented]* [8][9][10]; licensing therefore does not
discriminate among them, and none removes the gateway's obligation to
authenticate and stamp identity (§03, §09), because in each case the
identity recorded is a caller-supplied scoping key, not an authenticated
principal.

- **Zep / Graphiti** builds a bi-temporal knowledge graph in which facts
  carry validity windows — when a fact became true and when it was
  superseded — with provenance back to raw source episodes
  *[vendor-documented]* [8]. On provenance and temporal validity it is
  the strongest alternative here, and a reader who values temporal graph
  reasoning above workgroup governance would reasonably select it. Its
  attribution, however, is namespace scoping (`group_id`): the project
  states that the operator builds tenancy and access control around it,
  and that its servers do not authenticate callers *[vendor-documented]*
  [8]. It also requires a graph database backend (Neo4j, FalkorDB,
  Amazon Neptune, or an embedded option) *[vendor-documented]* [8], an
  operational commitment the embedded worked example does not impose.
- **Mem0** is designed for per-user conversational personalization,
  scoping memories by caller-supplied `user_id`, `agent_id`, `app_id`,
  and `run_id`, with each extracted fact attributed to its speaker
  *[vendor-documented]* [9]. Its update semantics are LLM-adjudicated
  add/update/delete over extracted facts, with a per-memory change
  history; superseded and expired memories are hidden from search by
  default and retrievable as labelled history *[vendor-documented]* [9]
  — closer to supersession than a plain overwrite, and credited as such.
  Provenance, though, is that change log rather than a traversable link
  to preserved source episodes, and attribution remains a scoping key,
  not a governed claim.
- **EverOS** takes a local-first, Markdown-as-source-of-truth approach we
  admire for inspectability: memory is partitioned by
  `<app_id>/<project_id>`, separating `users/<user_id>` from
  `agents/<agent_id>`, over derived SQLite/LanceDB indexes with no
  external database required *[vendor-documented]* [10]. Scoping is
  therefore explicit, but the identifiers are caller-supplied, and consolidation is an
  offline reflection process that soft-archives replaced entries
  (`deprecated_by`) rather than adjudicating conflict at write time
  *[vendor-documented]* [10]. It reappears in §07 as a memory-tree
  alternative, which is where its strengths align with this architecture.

Primary sources for the licensing, attribution, and update-semantics
claims above, retrieved 2026-12-23: Graphiti README and LICENSE
(https://raw.githubusercontent.com/getzep/graphiti/main/README.md);
Mem0 LICENSE and API reference
(https://raw.githubusercontent.com/mem0ai/mem0/main/LICENSE);
EverOS README, LICENSE, and storage layout
(https://raw.githubusercontent.com/evermind-ai/everos/main/docs/storage_layout.md).
Repository `main` branches are undated and moving; the claims are
stated as of retrieval.

---

## 4. Project scoping

**Semantic memory is where project boundaries are easiest to leak and
most important to hold** (REQ-ACC-10): a similarity search over one
undifferentiated store will happily return another project's claim to
a well-phrased question. The architecture therefore requires Layer 1
to be organized by project, by configuration or by policy (§03
section 4), with scope enforced before ranking — the candidate set is
the requester's projects (plus personal subspace), and similarity
ranks only within it.

By configuration, each project receives its own workspace/namespace
in the semantic store — in the worked example, a scoped Engraphis
workspace per project *[runs today as scoped local memory; per-project
provisioning at enterprise scale is proposed]* [20] — so cross-project
retrieval is structurally impossible rather than policy-discouraged.
By policy, one store carries project attribution on every claim and
the gateway stamps and checks it on write and retrieval alike, the
same authenticated-stamping discipline REQ-GOV-01 already requires
for identity. The alternatives show the scoping keys exist but are
caller-supplied, which is precisely what the gateway must not trust:
Graphiti's `group_id`, Mem0's `user_id`/`agent_id`/`app_id`, and
EverOS's `<app_id>/<project_id>` partition are all namespace scoping
the operator must authenticate around *[vendor-documented]* [8][9][10]
— EverOS's explicit project partition is the closest in shape to this
requirement, and it is credited for it in §07. Cross-project sharing
(REQ-ACC-11) is then a governed promotion of a claim into another
project's namespace or a shared subspace, supersession and provenance
intact — never a widening of the search scope.

---

## 5. Publication via MCP: agents call tools, never open files

**The semantic database publishes via MCP for agents; there is no
filesystem door to Layer 1.** *[proposed]* An agent searches, asserts,
supersedes, and resolves quarantined conflicts by calling MCP tools
exposed by the service — structured calls with structured results —
and never by opening, attaching, or querying the database files
directly. This is not an integration preference. The gateway stamps
the agent's authenticated identity on every call (REQ-GOV-01), project
scope is enforced inside the service before ranking (section 4),
secret rejection and quarantine run at assertion time, and every act
lands in the audit record. A file-level path around any of that —
a copied database, a direct SQL session, a shared service account —
would silently downgrade every invariant this layer exists to keep,
so the architecture does not provide one: database files live on the
namespace under service-only access, and the MCP endpoint is the
sole agent-facing surface.

**The service is shared across redundant servers.** Each project
shard runs active/passive across paired EPYC hosts (§03 section 2,
§08 section 5): one writer at a time, the standby holding rebuildable
index cache and write-ahead state, the MCP endpoint failing over
between them. No single host owns a project's claims; a host failure
moves the endpoint and costs an index reload, not the memory. Where
the worked example supports read replicas, search scales
active/active while assertion stays single-writer per shard — the
scaling unit remains the project, not the host.

> **Worth knowing:** MCP publication is also what makes the layer
> swappable (§03 section 5). A substitute semantic database must
> present the same tool surface — search, assert, supersede,
> quarantine resolution — under the same identity-stamping and
> scope-enforcement contract. Agents bind to the tools and the
> governance, not to a vendor's storage format.

---

## 6. Conclusion, conditional

Against these criteria, with attribution weighted first, Engraphis fits
because workgroup governance is its design center, not an added feature.
The frequency with which Engraphis appears in this document follows from
that: the reference implementation for a load-bearing criterion must be
described specifically enough for substitutes to be measured against it.
Weight retrieval benchmarks or temporal graph reasoning first and a
different selection follows — the document's claim is about the criterion,
and Engraphis is the worked example that satisfies it.
