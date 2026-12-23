# 01 — Problem and personas

## 1. Problem

**An enterprise that adopts AI agents quickly accumulates a memory problem.**
Each agent, each harness, and each vendor tool keeps its own context: chat
histories, vector stores, project folders, cached prompts. Knowledge that one
agent establishes — a decision, a correction, a customer's constraint — is
invisible to the next agent, and invisible to the people accountable for the
work. When an agent is wrong, there is often no record of what it believed,
where that belief came from, or who asserted the fact it relied on.

The Agent Memory Commons addresses this at workgroup scale with three shared
service layers: a semantic memory of governed claims, an indexed memory tree of
human-readable text, and a shared workspace *[runs today]*. That is an
ancestor and an evidence base, not the complete solution. Stating the
complete enterprise vision — the same commons completed with shared
computed context, inference inside the enterprise boundary, and enterprise
governance — raises problems a workgroup deployment can defer:

- **Identity and authority.** Many users and many agents write to the same
  memory, with differing authority. Attribution must be authenticated, not
  self-asserted, and access control must hold across every protocol door
  into the commons.
- **Audit and retention.** The enterprise must be able to reconstruct what
  the commons contained, who asserted it, and what superseded it — and to
  retain or dispose of records under policy.
- **Inference locality.** Enterprise data often cannot leave the
  enterprise's boundary, for regulatory, contractual, or practical reasons.
  Inference therefore runs on enterprise infrastructure, and its computed
  context — the KV cache — becomes a shared asset worth governing like any
  other.
- **Heterogeneous access.** Agents and GPU servers want a high-performance
  file interface; knowledge workers arrive over SMB from Windows and Mac
  desktops; legacy applications speak NFS; pipelines speak S3. If these
  doors lead to different copies of the data, the commons fragments.

This reference architecture proposes the complete solution: a five-layer
design that keeps the AMC's governance model, completes it with KV-cache
sharing and inference inside the enterprise boundary, and specifies
identity, audit, observability posture, and sizing as part of the same
vision. Departmental deployment is one footprint of that solution (§08),
not its scope. The document states the criteria by which each layer's
worked example was selected, so the vision can be re-derived under
different constraints rather than merely admired.

---

## 2. Personas

**Commons administrator.** Owns the solution as a service, at whatever deployment tier: identity and
tenancy configuration, retention policy, capacity and cost. Needs audit
answers without engineering help, and sizing guidance expressed in workload
terms. Cares that a substituted component cannot silently weaken governance.

**Knowledge worker.** Contributes and consumes enterprise knowledge through
ordinary tools — file shares, documents, search. May never address an agent
directly. Needs the commons to be reachable over SMB/NFS, and needs human-
readable text (the indexed memory tree) rather than only embeddings.

**Agent operator.** Runs agent fleets against the commons: registers agent
identities, scopes their access, monitors what they write. Needs attribution
and quarantine when an agent writes something conflicting or wrong, and
observability into agent behavior — the layer this architecture does not
claim to solve (see [10 — Observability](10-observability.md)).

**Integrator / reseller engineer.** Deploys and customizes the architecture
for an enterprise: selects swappable components, migrates existing shares and
corpora, configures identity and policy, operates the result. Needs swap
points specified as conformance profiles, deployment sizing tiers, and selection
criteria that can be re-run under local constraints. Customization is this
persona's margin; the architecture is designed to make it legitimate work
rather than fork-and-pray.

**Compliance reviewer.** Asks who asserted a memory, on what evidence, who
accessed it, and whether retention and legal-hold policy held. Needs the
governed-claims record in semantic memory, audit across protocol doors, and
assurance that derived artifacts — including KV caches materialized from
restricted material — inherit the restrictions of their sources.

---

## 3. Scope note

**Personas are stated to discipline requirements, not as market research.** A
deployment that serves only some of these personas — a single workgroup, say,
with no compliance reviewer — would reasonably weight the selection criteria
in later chapters differently, and the text says where.
