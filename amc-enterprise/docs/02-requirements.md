# 02 — Requirements

Requirements are numbered for traceability. Each requirement names the
architecture element that answers it and, where applicable, the data-model
entities involved (see [04 — Data model](04-data-model.md)). Requirements
describe the commons, not any vendor's product; worked examples are selected
against them in chapters 05–07.

## 1. Governance and memory

- **REQ-GOV-01 — Authenticated attribution.** Every write to semantic memory
  is attributed to an authenticated agent or human identity, stamped by the
  gateway before ingestion, never merely self-asserted by the writer.
  *Architecture:* identity and gateway, §03/§09. *Entities:* Agent, Person,
  Claim.
- **REQ-GOV-02 — Provenance.** Every governed claim records its source
  evidence and derivation, sufficient for a reviewer to reconstruct why the
  commons believes it. *Architecture:* semantic memory, §03. *Entities:*
  Claim, Evidence, ProvenanceLink.
- **REQ-GOV-03 — Supersession, not erasure.** Corrections supersede prior
  claims, preserving history; deletion is a governed, audited act under
  retention policy, not an update mechanism. *Entities:* Claim,
  Supersession.
- **REQ-GOV-04 — Conflict quarantine.** A write that conflicts with existing
  governed claims is quarantined for resolution rather than silently
  overwriting or being silently dropped. *Entities:* Claim, QuarantineItem.
- **REQ-GOV-05 — Secret rejection.** Material identified as secret
  (credentials, keys) is rejected from semantic memory at ingestion.
  *Architecture:* ingestion policy, §09.
- **REQ-GOV-06 — Audit across doors.** Reads and writes are auditable
  regardless of which protocol door (POSIX, SMB, NFS, S3, API) they arrived
  through. *Architecture:* single namespace, policy enforced once, §03/§05.
  *Entities:* AuditEvent.
- **REQ-GOV-07 — Derived-artifact inheritance.** Artifacts derived from
  restricted material — embeddings, summaries, KV caches — inherit the
  restrictions of their sources. *Entities:* DataObject, Derivation,
  Policy.
- **REQ-GOV-08 — KV invalidation on supersession/revocation.** When a
  governed claim or document is superseded or revoked, KV cache entries
  materialized from it are invalidated or quarantined from further reuse,
  within a stated bound, and the invalidation is auditable. A shared
  KV-cache mechanism (Layer 4) moves context; the commons decides when
  moved context stops being true. *[proposed]* *Architecture:* semantic
  memory + KV interface, §03; open mechanics in §12. *Entities:* Claim,
  Supersession, KVCacheEntry, AuditEvent.
- **REQ-GOV-09 — ACL inheritance to cached KV.** Access restrictions on
  source material are inherited by KV cache entries derived from it
  (REQ-GOV-07 applied to Layer 4): a cache hit must never serve context
  to an identity that could not read the source. Enforcement point —
  lookup, materialization, or both — is a design decision the deployment
  must state. *[proposed]* *Architecture:* KV interface, §03/§09.
  *Entities:* KVCacheEntry, Policy, Derivation.
- **REQ-GOV-10 — Cache-key identity bound to versions.** KV cache keys
  (or the metadata bound to them) identify the claim/document versions
  the cached context was materialized from, so invalidation
  (REQ-GOV-08) and audit (REQ-GOV-06) can find every entry a
  supersession affects. Content-hash-only keys that cannot be traced to
  governed sources do not meet this requirement. *[proposed]*
  *Architecture:* KV interface, §03; data model, §04. *Entities:*
  KVCacheEntry, Claim, DataObject, ProvenanceLink.

---

## 2. Access and sharing

- **REQ-ACC-01 — One namespace, multiple doors.** Agents/GPUs (POSIX over
  RDMA), people (SMB/NFS), and applications (S3) address the same data
  without copies or translation lag. *Architecture:* data/memory plane, §05.
- **REQ-ACC-02 — Human-readable memory.** A cross-linked text layer exists
  that people can read, edit, and diff directly; its search index is derived
  and rebuildable. *Architecture:* indexed memory tree, §07. *Entities:*
  TreeNode.
- **REQ-ACC-03 — Project workspace.** Project-organized shared storage for
  artifacts in flight, accessible to many users under ACLs. *Architecture:*
  shared workspace, §03. *Entities:* Workspace, DataObject.
- **REQ-ACC-04 — Promotion path.** Data objects can be promoted workspace →
  memory tree → governed claim → KV cache, with provenance preserved across
  promotions. *[proposed as a specified lifecycle]* *Entities:*
  DataObject, Promotion.
- **REQ-ACC-05 — Agent file shares.** Every registered agent has a durable
  home share of its own, distinct from shared project shares and from
  ephemeral scratch space. An agent's working files, artifacts, and logs
  have a governed place to live that survives sessions and hosts, rather
  than accumulating on whichever machine ran the agent last. *[proposed]*
  *Architecture:* agent file shares, §03. *Entities:* Agent, Workspace,
  DataObject.
- **REQ-ACC-06 — Share lifecycle bound to agent identity.** A home share is
  provisioned when an agent is registered and archived — not silently
  deleted — when the agent is retired, under retention policy
  (REQ-ENT-03). Access is bound to the agent's own scoped identity
  (REQ-ENT-01), never to a shared service account whose writes cannot be
  attributed. *[proposed]* *Architecture:* §03, §09. *Entities:* Agent,
  Workspace, Policy, AuditEvent.
- **REQ-ACC-07 — Quotas, snapshots, and tiering on shares.** Agent and
  project shares carry capacity quotas (with soft warning before hard
  refusal), point-in-time snapshots under a stated retention schedule, and
  a tiering path that moves cold artifacts to object storage without
  changing their namespace address. One agent filling its share must not
  starve its neighbours. *[proposed]* *Architecture:* §03, §05, §08.
  *Entities:* Workspace, Policy, RetentionRule.
- **REQ-ACC-08 — Protocol choice with stated semantics.** Each share class
  names the protocol door(s) it is served through — POSIX over RDMA, NFS,
  SMB, S3 — and the locking, ACL, and consistency semantics that door
  actually provides. Simultaneous writes to one file through different
  protocol doors are out of contract unless the data plane documents
  cross-protocol locking for that combination. *[proposed]*
  *Architecture:* §03, §05.
- **REQ-ACC-09 — Project as the organizing unit.** The enterprise commons
  serves employees, each of whom may operate one or more agents, and
  employees participate in one or more projects. The project — not the
  department alone, and not the individual agent — is the unit that
  bounds shared memory: project membership (people and their agents)
  determines who shares what. An employee's agents inherit the
  employee's project memberships only as policy grants, never by
  ambient possession of the employee's credentials. *[proposed]*
  *Architecture:* §03 section 4. *Entities:* Person, Agent, Project,
  Membership.
- **REQ-ACC-10 — Project-scoped memory visibility.** Semantic memory
  (Layer 1) and the indexed memory tree (Layer 2) are organized by
  project — by configuration (a workspace, namespace, or vault per
  project) or by policy (project attribution on every claim and tree
  node, enforced at retrieval) — so that a project's memories are
  visible to its members and not, by default, to anyone else.
  Retrieval must enforce the scope before ranking, not filter after
  it: a similarity search that can surface another project's claim
  and then hide it has already leaked. *[proposed]* *Architecture:*
  §03 section 4, §06, §07. *Entities:* Project, Claim, TreeNode,
  Policy.
- **REQ-ACC-11 — Cross-project sharing is explicit.** Memory moves
  between projects only by a governed act — promotion, publication to
  a shared subspace, or a policy grant naming source project, target
  audience, and scope — recorded with attribution and auditable like
  any other promotion (REQ-ACC-04). There is no ambient
  enterprise-wide readability of project memory to opt out of; the
  default is bounded, and sharing is the exception that must be
  stated. *[proposed]* *Architecture:* §03 section 4. *Entities:*
  Project, Promotion, Policy, AuditEvent.
- **REQ-ACC-12 — Project-bounded share provisioning.** File-share
  provisioning is bounded by project: each project receives its share
  set (project share, commons inbox path, and the SMB/CIFS export
  humans see) as one provisioned unit with its own quota, snapshot
  schedule, and membership-derived access list, created when the
  project is chartered and archived under retention policy when it
  closes (REQ-ENT-03). Agent home shares remain per-agent
  (REQ-ACC-05); what a project bounds is everything shared.
  *[proposed]* *Architecture:* §03 sections 3–4, §08. *Entities:*
  Project, Workspace, Policy, RetentionRule.

---

## 3. Inference and context

- **REQ-INF-01 — Departmental inference.** Inference runs inside the
  department's boundary on infrastructure the department controls.
  *Architecture:* inference layer, §03.
- **REQ-INF-02 — Shared KV cache.** Computed context persists beyond a
  single host/session and can serve any authorized inference host, avoiding
  redundant prefill. Worked-example mechanism: AMD Infinity Context
  (AIC), §03. *Architecture:* KV-cache sharing, §03/§05. *Entities:*
  KVCacheEntry.
- **REQ-INF-03 — Harness neutrality.** Multiple agent harnesses can use the
  commons concurrently through specified interfaces; no harness owns the
  memory. *Architecture:* interfaces, §03; schemas/.

---

## 4. Modularity and sizing

- **REQ-MOD-01 — Swappable periphery.** Semantic database, indexed memory
  tree, harness, embedding model, and identity provider are substitutable
  subject to a conformance profile. *Architecture:* fixed/swappable
  contract, §03; profile in §11.
- **REQ-MOD-02 — Invariants under substitution.** Substitution must not
  weaken REQ-GOV-01…10. Conformance is testable, not asserted. *[proposed]*
- **REQ-SIZ-01 — Workload sizing.** Capacity guidance is expressed in
  concurrent sessions, context/KV working set, corpus size and churn, and
  file-share load — not headcount. *Architecture:* §08.
- **REQ-SIZ-02 — Tiered deployment footprints.** The same commons software and data
  model deploy at workgroup (converged), departmental (dedicated), and
  enterprise (federated) footprints. *Architecture:* §08.
- **REQ-SIZ-03 — Workspace-layer sizing model.** Agent-share capacity is
  sized from agent count by class, per-agent working set and retained
  artifacts/logs, project-share volume, snapshot retention cost driven by
  churn, and scratch sized by concurrent sessions — with the arithmetic
  shown, not a single capacity figure asserted. *Architecture:* §08.
- **REQ-SIZ-04 — Storage bounds and layer allocation.** Sizing guidance
  states the configurable bounds of the data plane — minimum and
  maximum usable capacity for file shares at the published server
  floors and at scale-out, with protection overhead shown — and
  allocates that capacity across the layers that consume it:
  workspace shares (§08 section 4), the semantic database (sized by
  claim count, vector dimension, and governance overhead), and the
  KV-cache pool (sized by bytes per token, unique cached tokens, and
  retention). Vendor-documented bounds and illustrative arithmetic are
  labelled as such and never blended. *Architecture:* §08.
- **REQ-SIZ-05 — Model-storage reservation.** Sizing guidance reserves
  storage for the model library — weights by model class and
  quantization, versions retained for rollback, staging copies, and
  embedding/rerank models — distinct from the resident set in HBM,
  with placement stated (authoritative library on the namespace,
  resident-set cache on inference-host NVMe). *Architecture:* §08.
- **REQ-SIZ-06 — GPU sizing methodology.** Accelerator count is
  derived from measured demand — peak concurrent decoding sessions,
  tokens per second per session at a stated latency SLO, uncached
  prefill volume and KV hit rate, context length, and model mix —
  against per-GPU sustained throughput and HBM capacity, with
  headroom and N+1 stated, not from headcount or peak FLOPS.
  *Architecture:* §08.

---

## 5. Enterprise concerns

- **REQ-ENT-01 — SSO and scoped identity.** Human identity via the
  enterprise identity provider; agent identity scoped per agent with least
  privilege. *Architecture:* §09. *Entities:* Person, Agent, Role.
- **REQ-ENT-02 — Multi-tenancy with QoS.** Departments/workgroups isolated
  logically, with quotas and performance policy. *Architecture:* §09.
- **REQ-ENT-03 — Retention and legal hold.** Retention, disposition, and
  legal hold apply to claims, tree, workspace, and derived artifacts.
  *Entities:* Policy, RetentionRule.
- **REQ-ENT-04 — Encryption and keys.** Encryption in transit and at rest,
  with key management the enterprise controls. *Architecture:* §09.

---

## 6. Observability

- **REQ-OBS-01 — Agent observability.** Traces span harness, memory
  retrieval/write, KV-cache layer, and inference under one correlation identity,
  with agent and memory-object identity attached, exportable in
  OpenTelemetry-shaped form. **Status: not solved in this architecture** — see
  [10 — Observability](10-observability.md) and
  [12 — Open problems](12-open-problems.md).
- **REQ-OBS-02 — Telemetry confidentiality.** Observability data must not
  leak restricted content; telemetry is itself governed. *[proposed]*

---

## 7. Non-goals

- **NG-01.** Not a hyperscale training platform. Training/checkpointing at
  AI-factory scale is out of scope; departmental inference and memory are
  the subject.
- **NG-02.** Not a replacement for enterprise content management, records
  systems, or the identity provider. The commons integrates with them.
- **NG-03.** Not a single-vendor stack. Worked examples are selections
  against criteria, and the swap points are real.
- **NG-04.** Not an observability product. The architecture specifies seams
  and requirements; the layer itself is an open problem with candidate ISV
  suppliers.
- **NG-05.** No claim of implementation for the complete solution. See
  [00 — Positioning](00-positioning.md).
