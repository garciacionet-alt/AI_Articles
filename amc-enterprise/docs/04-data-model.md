# 04 — Data model

Architecture-level entities. This is an entity-relationship model, not a
physical schema: storage layout, indexing, and wire formats are
implementation choices below the conformance profile. Machine-readable
sketches are in [`../schemas/`](../schemas/); the diagram source is
[`../diagrams/erd.mmd`](../diagrams/erd.mmd).

## 1. Entities

**Person** — a human user, authenticated via the enterprise identity
provider (REQ-ENT-01). Attributes: identity reference, display name, roles, project memberships (via Membership).

**Agent** — a registered software agent with scoped identity and least-
privilege access (REQ-GOV-01, REQ-ENT-01). Attributes: identity reference,
owning person/team, harness, scope, authority level, project grants (via Membership). An employee may operate several Agents; each keeps its own identity (REQ-ACC-09). Attribution in
semantic memory resolves to an Agent or a Person, never to a free-text
string.

**Project** — the organizing unit of shared memory (REQ-ACC-09): a
chartered body of work whose members — employees and the agents policy
grants them — share claims, tree nodes, workspace shares, and cached
context with each other and, by default, with nobody else. Attributes:
charter/owner, lifecycle state (active / closing / archived), retention
rule reference, provisioning mode (by configuration — own namespace,
vault, and share set — or by policy — attribution enforced in shared
stores; REQ-ACC-10/12). A Project is realized as one or more Subspaces,
one per layer it touches.

**Membership** — the many-to-many relation that makes project scoping
work: a Person belongs to one or more Projects with a role; an Agent
acts in the Projects policy grants it, which need not be every Project
its owning Person belongs to. Attributes: member (Person|Agent),
project, role, granted-by, valid-from / valid-to. Membership is the
input to every visibility decision (REQ-ACC-10) and to derived share
access lists (REQ-ACC-12); revocation is a Membership ending, audited
like any policy change (REQ-GOV-06).

**Subspace** — a named partition of the commons (department, workgroup,
project, per-agent private space) carrying its own policy. Attributes:
owner, visibility, retention rule reference. A project's subspaces are
its Layer 1 namespace, Layer 2 tree, and Layer 3 share set, bound
together by the Project entity above.

**Workspace** — project-organized shared storage within a subspace
(REQ-ACC-03). Contains DataObjects. A project's Workspace is
provisioned with its share set and SMB/CIFS export as one unit
(REQ-ACC-12).

**DataObject** — any governed artifact: document, dataset, draft, media.
Attributes: identifier, subspace, layer residency (workspace / tree /
semantic / KV), classification, provenance reference. A DataObject may have
representations in several layers simultaneously; layer residency records
where, and the promotion path (§03) records how it got there.

**TreeNode** — a node in the indexed memory tree: human-readable text with
cross-links to other TreeNodes and references to DataObjects/Claims
(REQ-ACC-02). Carries project attribution (REQ-ACC-10): a node belongs to a project's tree, or to a personal subspace, and cross-project links are governed references, not ambient readability (REQ-ACC-11). The text is authoritative; any index over TreeNodes is
derived and rebuildable.

**Claim** — the semantic-memory unit: an asserted memory with provenance,
confidence, validity, and supersession history (REQ-GOV-02/03). Attributes:
subject key, assertion, asserter (Agent|Person), project attribution, confidence, valid-from /
valid-to, status (active / superseded / quarantined / disposed).

**Evidence** — source material a Claim rests on: a DataObject, TreeNode,
conversation record, or external reference. Claims link to Evidence via
**ProvenanceLink**, which records derivation (asserted-from, extracted-from,
summarized-from, corrected-by).

**Supersession** — a directed relation from a newer Claim to the Claim it
replaces, with reason and asserter. Superseded claims remain readable under
policy; they are history, not garbage (REQ-GOV-03).

**QuarantineItem** — a conflicting write held for resolution, linked to the
Claims it conflicts with and to its eventual resolution (REQ-GOV-04).

**Promotion** — a recorded transition of a DataObject between layers, with
actor, time, and policy check result (REQ-ACC-04).

**Derivation** — a recorded derivation of one artifact from another
(embedding, summary, KV materialization), carrying restriction inheritance
(REQ-GOV-07).

**KVCacheEntry** — a shared computed-context entry: model identity, context
fingerprint, source DataObjects/Claims **with their versions** (cache-key
identity, REQ-GOV-10), classification and ACLs inherited from sources
(REQ-GOV-07/09), residency, eviction, and invalidation policy
(REQ-INF-02, REQ-GOV-08).

**Policy** — access, retention, and handling rules attachable to subspaces,
DataObjects, Claims, and derived artifacts. **RetentionRule** and legal hold
are policy specializations (REQ-ENT-03).

**AuditEvent** — an append-only record of reads, writes, promotions,
supersessions, quarantine resolutions, and policy changes, regardless of
protocol door (REQ-GOV-06).

**Role** — a named bundle of permissions assignable to Persons and Agents
within a subspace.

---

## 2. Relationships (summary)

- Person —operates→ Agent (one-to-many); Person/Agent —member of→ Project
  (Membership, many-to-many, with role and validity); Project —realized as→
  Subspace (one per layer); visibility of Claim/TreeNode/Workspace/KVCacheEntry
  is decided by Membership + Policy before retrieval (REQ-ACC-10).
- Person/Agent —asserts→ Claim; Claim —rests on→ Evidence (ProvenanceLink).
- Claim —supersedes→ Claim (Supersession); Claim —conflicts with→
  QuarantineItem.
- Subspace —contains→ Workspace, TreeNode, Claim, DataObject; Project
  —bounds→ its subspaces' provisioning, quota, and archive lifecycle
  (REQ-ACC-12); cross-project movement is a Promotion or Policy grant
  (REQ-ACC-11). Policy
  —governs→ Subspace/DataObject/Claim/KVCacheEntry.
- DataObject —promoted via→ Promotion —between layers→; DataObject
  —derived into→ DataObject/KVCacheEntry (Derivation).
- KVCacheEntry —materialized from→ Claim/DataObject; inherits classification.
- AuditEvent —records→ any of the above transitions, with actor identity.

---

## 3. Traceability

| Requirement | Entities |
|---|---|
| REQ-GOV-01 attribution | Agent, Person, Claim |
| REQ-GOV-02 provenance | Claim, Evidence, ProvenanceLink |
| REQ-GOV-03 supersession | Claim, Supersession |
| REQ-GOV-04 quarantine | QuarantineItem, Claim |
| REQ-GOV-06 audit | AuditEvent |
| REQ-GOV-07 inheritance | Derivation, Policy, KVCacheEntry |
| REQ-GOV-08 KV invalidation | Claim, Supersession, KVCacheEntry, AuditEvent |
| REQ-GOV-09 ACL inheritance to KV | KVCacheEntry, Policy, Derivation |
| REQ-GOV-10 cache-key version identity | KVCacheEntry, Claim, DataObject, ProvenanceLink |
| REQ-ACC-02 readable tree | TreeNode |
| REQ-ACC-09 project organizing unit | Person, Agent, Project, Membership |
| REQ-ACC-10 project-scoped visibility | Project, Membership, Claim, TreeNode, Policy |
| REQ-ACC-11 explicit cross-project sharing | Project, Promotion, Policy, AuditEvent |
| REQ-ACC-12 project-bounded provisioning | Project, Workspace, Policy, RetentionRule |
| REQ-ACC-04 promotion | DataObject, Promotion |
| REQ-INF-02 shared KV | KVCacheEntry |
| REQ-ENT-01 identity | Person, Agent, Role |
| REQ-ENT-03 retention | Policy, RetentionRule |

---

## 4. Notes

- Engraphis, the worked example for Layer 1, implements the Claim/Evidence/
  Supersession/Quarantine core in the AMC today *[runs today]*; the entity
  names here are this architecture's, and a substitute semantic database
  must map its model onto them under the conformance profile (§11).
  Public citation: [engraphis.com](https://engraphis.com),
  [Coding-Dev-Tools/engraphis](https://github.com/Coding-Dev-Tools/engraphis)
  (Apache-2.0 local core, retrieved 2026-12-23) [20]; hosted Team
  treated as founding pilot.
- Confidence and validity semantics are deliberately underspecified at this
  level; §12 lists them as an open problem.
