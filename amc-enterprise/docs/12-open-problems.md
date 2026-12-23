# 12 — Open problems

Items here are unsolved in this architecture. Listing them is part of
the method: a reference architecture that conceals its open problems
cannot be evaluated, and several of these are invitations to partners
and integrators.

## 1. Observability layer

The AMC has elements of observability but no actual layer; agent
observability across harness, memory, KV-cache layer, and inference under one
correlation identity — without leaking restricted content into telemetry —
is unsolved here. Full treatment in
[10 — Observability](10-observability.md). REQ-OBS-01/02 stand unmet by
this architecture.

---

## 2. Confidence and validity semantics

Claims carry confidence and validity (§04), but their semantics — how
confidence composes across derivations, how validity windows interact with
supersession, who may set them — are underspecified. Engraphis operates a
working model in the AMC *[runs today]*; generalizing it into the
conformance profile without overfitting to one implementation is open.

---

## 3. Federation semantics

The enterprise deployment tier (§08) federates departmental commons. Which claims
replicate, under whose authority, with what conflict behavior when two
departments' commons disagree — and how quarantine works across a
federation boundary — is not specified.

---

## 4. KV-cache governance mechanics, including invalidation semantics

REQ-GOV-07 requires KV caches to inherit source restrictions, but the
mechanics — fingerprinting context to sources, eviction under legal hold,
sharing boundaries between tenants with overlapping corpora — need design
and vendor input.

The sharpest unsolved piece is **KV invalidation semantics**
(REQ-GOV-08…10). A shared KV mechanism such as AMD Infinity Context
(§03) is built to maximize reuse; the commons sometimes requires the
opposite — cached context derived from a superseded or revoked claim
must stop being served, everywhere it has been shared, within a stated
bound. Open questions: how cache keys bind to claim/document versions
without leaking restricted identity into shared metadata; whether
invalidation is push (evict on supersession) or pull (version check on
lookup), and what each costs in hit rate; what "invalidated" means for
sessions mid-generation; and how invalidation is audited across hosts
that never saw the source. No layer in the worked example solves this
today *[proposed requirements; mechanics open]*. It is, plainly, the
governance problem that decides whether shared context can be both fast
and trustworthy.

---

## 5. Evaluation of memory quality

Retrieval quality, claim accuracy, and agent answer quality against the
commons have no agreed evaluation harness here. Without one, "the commons
is working" is an anecdote. Candidate observability ISVs (§10) supply
pieces; the commons-level evaluation design is open.

---

## 6. Migration from existing estates

**Departments arrive with file shares, wikis, and vector stores.** Ingestion
that preserves provenance and ACLs — rather than flattening everything into
unattributed text — is specified as a requirement (REQ-GOV-02/06) but not
as a procedure.

---

## 7. Sizing numbers

§08 defines workload variables and deployment tiers but asserts no measured sizing.
Numbers must come from the validation program (§11), and until they do,
every sizing conversation is provisional.
