# 11 — Validation plan

*[Proposed throughout.]* This chapter proposes a validation program; it
does not claim one exists. Its purpose is to make the architecture's claims
testable — by integrators substituting components, and by the worked
example's vendors validating the combination. Completeness claims for the
fixed AMD + WEKA core elsewhere in this document are conditional on this
programme: against the criteria in §05, and subject to the validation
programme in this chapter. Until it runs, the core is unvalidated as a
combination and the document says so wherever completeness is asserted.

## 1. Conformance profile for swappable components

A substitute semantic database, memory tree, harness, embedding model, or
identity provider conforms if it demonstrably preserves the governance
invariants (REQ-MOD-02). Minimum testable properties:

**Semantic database** (reference implementation: Engraphis)
- Authenticated attribution on every write; self-asserted identity rejected
  (REQ-GOV-01).
- Provenance from claim to evidence, queryable (REQ-GOV-02).
- Correction by supersession with history preserved (REQ-GOV-03).
- Conflict quarantine with resolution workflow (REQ-GOV-04).
- Secret rejection at ingestion (REQ-GOV-05).
- Entity mapping onto §04 (Claim, Evidence, Supersession, QuarantineItem).

**Indexed memory tree** (reference example: Obsidian vault)
- Text readable and editable without the tool running (REQ-ACC-02).
- Cross-links explicit in the text.
- Index deletion and rebuild from text with no loss.
- Access control and audit supplied by surrounding commons layers (§09).

**Harness**
- All memory access through the specified interfaces with scoped agent
  identity (REQ-INF-03, REQ-ENT-01); no side-channel memory of record.

**Embedding model**
- Re-embedding migration path that preserves claim identity and provenance;
  embeddings are derived artifacts under REQ-GOV-07.

---

## 2. Worked-example validation

For the AMD + WEKA core, the program would establish, with published
methodology:

1. **AIC-backend validation (first milestone)** — WekaFS as a storage
   backend for AMD Infinity Context (§03), which AMD names as "to
   follow" behind initial NFS-over-RDMA backends (VAST, Dell PowerScale,
   HPE, NetApp) [12]. Concrete exit criteria: AIC tech-preview stack
   (llm-d, vLLM, LMCache, NIXL, hipFile) running against NeuralMesh at
   departmental scale; KV publish/lookup/evict behavior measured;
   governance hooks demonstrated — invalidation on supersession
   (REQ-GOV-08), ACL inheritance to cached KV (REQ-GOV-09), cache-key
   identity bound to claim/document versions (REQ-GOV-10). Until this
   milestone runs, WEKA-as-AIC-backend is a proposal, and §05 says so.
2. **Combination validation** — WEKA NeuralMesh (including Augmented Memory
   Grid) on AMD Instinct/EPYC/Pensando configurations at departmental
   scale, with validation status stated precisely. Current public status:
   WEKA-tested, not AMD-validated, in WEKA's own Instinct sizing brief
   (§05); joint validation is the milestone, not the starting point.
3. **Protocol-door behavior** — POSIX/SMB/NFS/S3 consistency on one
   namespace under commons policy; ACL-semantics mapping tests (§05
   caveats).
4. **KV economics** — cache-hit rates, time-to-first-token, and tokens per
   dollar/watt for departmental agent workloads, measured, not extrapolated
   from headline figures.
5. **Sizing measurements** — the workload variables of §08 mapped to deployment-tier
   footprints, including protocol-services overhead in the workgroup deployment tier.
6. **Governance tests** — attribution, quarantine, supersession, audit
   completeness across doors, derived-artifact restriction inheritance
   including KV caches.

---

## 3. ISV validation

Semantic-memory, memory-tree, and observability suppliers validate against
the conformance profile and telemetry seam (§10), so an integrator can
substitute with evidence. Each validated component makes the reference
architecture more deployable; each deployment makes validation more
valuable. The profile, not any single product, is the stable artifact.

---

## 4. Questions for the worked example's vendors

Precise questions that public material does not answer, posed for
the vendors concerned:

- Protocol-services sizing in the workgroup (converged) deployment tier: node/CPU
  overhead for SMB/NFS at departmental file-share load?
- AMD validation status of WEKA on Instinct, and what a joint validation
  would require?
- Axon versus dedicated at departmental scale: where is the crossover, in
  workload terms?
- Augmented Memory Grid integration points for open inference stacks
  (vLLM/SGLang, LMCache, NIXL) on AMD accelerators? Public evidence is
  NVIDIA-shaped; the AMD path is the AIC programme above.
- Pensando support for WEKA network spaces (documented assumption:
  Mellanox on every backend, §05); WEKA support for EPYC
  6th-generation "Venice" hosts; cross-site replication semantics for
  a multi-protocol namespace (§05, §08)? WEKA NFS-over-RDMA is not an
  open question: documented NFS requires `proto=tcp` (§05), so no
  interim NFS path into AIC exists.
- AIC backend roadmap: what does WekaFS-as-AIC-backend require, from
  AMD and from WEKA, and on what timeline is "to follow" [12] expected
  to land? What governance metadata (source identity, ACL, invalidation)
  can the AIC/LMCache layer carry, and what must the commons enforce
  above it (REQ-GOV-08…10)?
