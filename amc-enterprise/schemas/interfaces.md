# Interfaces (architecture level)

**Interface contracts implied by the requirements.** Signatures are
sketches: operations, identity requirements, and invariants — not wire
protocols.

> **A note on what these sketches are.** They state what any conforming
> implementation must preserve — authenticated identity, provenance,
> supersession, audit — not how a particular product exposes it.

---

## 1. Memory interface (Layer 1)

**Every call carries authenticated identity,** stamped by the gateway
(REQ-GOV-01). Reference implementation: Engraphis.

- `assert(claim, evidence[]) -> claimId | quarantineId`
  May quarantine on conflict (REQ-GOV-04); rejects secrets (REQ-GOV-05).
- `supersede(claimId, newClaim, reason) -> claimId`
  Prior claim preserved, marked superseded (REQ-GOV-03).
- `retrieve(query, scope) -> claim[]`
  Returns claims with provenance and confidence; scope enforced by policy.
- `resolveQuarantine(quarantineId, decision) -> claimId`
  Audited (REQ-GOV-06).

---

## 2. Tree interface (Layer 2)

- `read(nodeId) / write(nodeId, text, links[]) / search(query) -> node[]`
  Text authoritative; `rebuildIndex()` from text must always succeed with
  no loss (REQ-ACC-02).

---

## 3. Workspace interface (Layer 3)

**POSIX / SMB / NFS / S3 file access to the single namespace under commons
policy (REQ-ACC-01/03). No separate API is specified; protocol ACLs enforce,
commons policy governs.

---

## 4. KV interface (Layer 4)

- `publish(entry, sources[]) -> kvId`
  Classification inherited from sources (REQ-GOV-07).
- `lookup(modelIdentity, contextFingerprint, identity) -> entry | miss`
  Authorization checked against inherited classification.
- `evict(kvId, reason)` — audited; legal hold blocks eviction/disposition
  (REQ-ENT-03).

---

## 5. Telemetry interface (open problem)

**OpenTelemetry-shaped traces with agent and memory-object identity attached
(REQ-OBS-01), governed to the standard of the material described
(REQ-OBS-02). **Not specified further in this architecture** — see
[../docs/10-observability.md](../docs/10-observability.md).
