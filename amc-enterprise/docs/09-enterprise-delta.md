# 09 — Enterprise delta

What a department requires that a workgroup can defer. This section is
organised by **capability class**, not by product and not by any particular
deployment: a complete solution must state, for each class, which layer
discharges it and what remains to be built. The central separation is
between the **storage data plane** (in the worked example, WEKA NeuralMesh),
which moves and protects bytes, and the **commons governance plane** —
semantic memory, gateway, and policy — which decides what the bytes mean,
who asserted them, and who may reuse them. Neither substitutes for the
other: fabric isolation does not govern a claim, and claim provenance does
not isolate a network.

## 1. Epistemic labels used here

- *[commons-core]* — a design principle of the Agent Memory Commons that
  this architecture carries forward as a conformance requirement. It is
  not, by itself, a claim about any deployment; this section uses no
  "runs today" label, reserving that label for capabilities with a public
  source.
- *[data-plane-native]* — a capability attributed to the storage data
  plane in vendor material, cited in the references. Vendor-documented
  is a statement about the vendor's public material, not independent
  verification.
- *[enterprise-delta: required]* — new architecture a departmental or
  enterprise deployment must add beyond the commons core.
- *[open-problem]* — a known gap or trade-off requiring explicit
  enterprise policy, stated rather than smoothed over.

---

## 2. Identity, authentication, and scoping

| Capability class | Layer | Status | Requirement |
|---|---|---|---|
| Cryptographic agent identity | Commons gateway | *[commons-core]* | Identity is issued and verified by an admission authority, never self-asserted in a prompt or a writer-supplied name string. Agents hold short-lived, scoped credentials bound to workspaces and capabilities; unauthenticated caller strings are rejected (REQ-GOV-01, REQ-ENT-01). |
| Trust labelling | Commons gateway | *[commons-core]* | Every memory write carries a tri-state trust label — `verified`, `claimed`, or `unattributed`. A self-asserted identity is at most `claimed` and cannot satisfy a governed claim. |
| Directory and SSO federation | Dual-layer | Storage: *[data-plane-native]*; commons: *[enterprise-delta: required]* | Human identity comes from the enterprise identity provider (OIDC, SAML 2.0, directory federation); the commons consumes it, never replaces it (NG-02). WEKA documents one LDAP configuration per tenant *[vendor-documented]* ([WEKA multi-tenancy maximums](https://docs.weka.io/operation-guide/weka-native-multi-tenancy-management/multi-tenancy-maximums), retrieved 2026-12-23), with independent LDAP/AD directory services per virtual tenant in vendor architecture material [15]; independently, the commons gateway must validate federated tokens at ingress for agents and operators. |
| Privilege elevation and break-glass | Commons gateway | *[enterprise-delta: required]* | No permanent standing superuser. Emergency recovery is a distinct, dual-authorised, time-bounded elevation that emits high-priority audited events; day-to-day agent credentials never satisfy it. |

Per-agent subspaces and write-in-your-own-space discipline are the
commons-core expression of scoped identity *[commons-core]*
([agent-memory-commons/PATTERN.md](https://github.com/garciacionet-alt/AI_Articles/blob/main/agent-memory-commons/PATTERN.md),
[bot-identity/PATTERN.md](https://github.com/garciacionet-alt/AI_Articles/blob/main/bot-identity/PATTERN.md),
[bot-identity/IMPLEMENTATION.md](https://github.com/garciacionet-alt/AI_Articles/blob/main/bot-identity/IMPLEMENTATION.md),
retrieved 2026-12-23); enterprise
SSO integration and scoped agent credentials as specified here are
*[enterprise-delta: required]*.

---

## 3. Multi-tenancy and isolation

| Capability class | Layer | Status | Requirement |
|---|---|---|---|
| Network and data-fabric isolation | Storage data plane | *[data-plane-native]* | Physical and virtual network separation between departmental tenants, in the worked example via WEKA virtual multi-tenancy and 256 isolated network spaces per cluster, mapped to tenants *[vendor-documented]* ([WEKA multi-tenancy maximums](https://docs.weka.io/operation-guide/weka-native-multi-tenancy-management/multi-tenancy-maximums), retrieved 2026-12-23). Network spaces require an NVIDIA Mellanox NIC on every backend server (§05). |
| Storage capacity and QoS quotas | Storage data plane | *[data-plane-native]* | Per-tenant QoS throughput/IOPS maximums are documented per tenant *[vendor-documented]* ([WEKA multi-tenancy maximums](https://docs.weka.io/operation-guide/weka-native-multi-tenancy-management/multi-tenancy-maximums), retrieved 2026-12-23), so one workgroup's agent fleet cannot starve another's (REQ-ENT-02). |
| Semantic-memory namespace isolation | Semantic memory | *[enterprise-delta: required]* | Logical workspace boundaries scope retrieval, but enterprise multi-tenancy requires more: per-tenant encryption or physically separate claim/vector stores, so that similarity search cannot leak across tenants. Storage isolation without semantic isolation is half a guarantee, and vice versa. |
| Execution isolation | Inference and harness | *[commons-core]* | Sandboxed tool-use environments with strict network-egress policy between heterogeneous agents. |

The data plane's native multi-tenancy, where present, is an enforcement
mechanism under commons policy, not a substitute for it.

**Tenancy and project are different boundaries, and the enterprise
needs both.** Tenancy (§03 section 4, REQ-ENT-02) isolates departments
and workgroups at the fabric and capacity level — network spaces,
QoS, quotas. The project (REQ-ACC-09…12) bounds shared knowledge
inside a tenant: employees participate in several projects, operate
several agents, and share memory by project membership, with
semantic and tree organization by configuration or policy and
SMB/CIFS share provisioning bounded by project. A tenant boundary
cannot express "these twelve people and their agents, across two
departments, share this project's memory and nothing else"; a project
boundary cannot isolate network traffic. Mapping projects onto
tenants one-to-one would exhaust the documented tenant maximum (256
per cluster including root, §08) on ordinary project churn, so
projects live *inside* tenants as commons-level scopes, and only
projects whose material demands fabric isolation are promoted to
tenants of their own. Membership changes — joining, leaving, an
agent's grant expiring — are commons policy events, audited
(REQ-GOV-06), with derived share access lists following membership
rather than being maintained beside it.

---

## 4. Auditability, provenance, and observability

Audit answers "who asserted, who accessed, what changed"; observability
(§10) answers "how is it behaving." The two are distinct, and neither
discharges the other.

| Capability class | Layer | Status | Requirement |
|---|---|---|---|
| Read-time join reporting | Commons governance | *[commons-core]* | Activity and attribution reports are assembled at read time from the primary registries, not maintained as a second mutable copy of the truth. If a primary record is wrong, the report is wrong in the same way and says so, rather than being confidently different. |
| Immutable provenance chains | Semantic memory | *[commons-core]* | Every governed claim links to its source hashes, timestamps, and authenticated caller identity (REQ-GOV-02); derived claims trace back to verifiable raw inputs. |
| Supersession, not erasure | Semantic memory | *[commons-core]* | Corrections supersede prior claims via validity windows or explicit retirement markers, never in-place overwrite (REQ-GOV-03). Conformance caveat: what survives supersession is the hash and provenance in the audit chain; superseded text is removed from active retrieval. A claim of "history preserved" that does not state which of those it means is underspecified. |
| Door-unified audit | Commons governance | *[enterprise-delta: required]* | Reads, writes, promotions, supersessions, quarantine resolutions, and policy changes are audited across every protocol door (REQ-GOV-06), unified with claim-level provenance. |
| Audit-log content policy | Dual-layer | *[open-problem]* | Operational metadata (model, tokens, latency, cost, tool calls) is logged comprehensively; raw prompt and retrieved content is excluded by default, because the log is itself an exfiltration surface (REQ-OBS-02). Enterprise compliance may demand content inspection. The default posture proposed here is metadata-only, with opt-in encrypted payload capture under separate access control; the trade-off must be decided as policy, not discovered in review. |
| Delegated-agent attribution | Gateway and mesh router | *[open-problem]* | Delegated execution must not bypass the attribution ledger. Where delegated agents reach inference by a path the gateway does not mediate, routing or router-side reporting must close the gap; a governed-claims layer whose audit misses the delegation path is not a governed-claims layer. |

---

## 5. Retention, lifecycle, and legal hold

| Capability class | Layer | Status | Requirement |
|---|---|---|---|
| Visible drop lifecycle | Commons governance | *[commons-core]* | Expiration is explicit and audited, never silent: silent truncation is indistinguishable from an outage. Systems emit drop tombstones of the form "N records older than the retention window purged on \<date\>". |
| Configurable retention windows | Storage and commons | *[enterprise-delta: required]* | Retention is configurable by compliance tier, up to multi-year audit horizons, and applies uniformly to claims, tree, workspace, and derived artifacts including KV caches (REQ-ENT-03, REQ-GOV-07). Two stores with different retention clocks are an audit hazard; one policy must be authoritative. |
| Legal hold and freezes | Commons governance | *[enterprise-delta: required]* | A hold immediately suspends purge cycles for designated tenants, agents, or subject keys, and must reach derived artifacts or it is theatre. Disposition under policy is the governed exception to supersession, executed and audited. |

---

## 6. Encryption and key management

| Capability class | Layer | Status | Requirement |
|---|---|---|---|
| Storage-at-rest encryption with external KMS | Storage data plane | *[data-plane-native]* | One KMS configuration per tenant is documented *[vendor-documented]* ([WEKA multi-tenancy maximums](https://docs.weka.io/operation-guide/weka-native-multi-tenancy-management/multi-tenancy-maximums), retrieved 2026-12-23), with external KMS integrations (HashiCorp Vault, AWS KMS) in vendor architecture material [15]; envelope encryption with per-tenant keys under enterprise KMS control is the requirement this must discharge. Rewrap without downtime is a requirement to validate, not an assumed capability (REQ-ENT-04). |
| Semantic-store encryption | Semantic memory | *[enterprise-delta: required]* | Embedded claim/vector stores require their own encryption at rest (native store encryption or volume encryption) tied to the same enterprise KMS. Data-plane encryption of the volume beneath a store does not by itself govern keys per tenant inside the store. |
| Secrets-manager bootstrap | Inference and harness | *[commons-core]* | Runtimes obtain provider credentials from the enterprise secrets manager at process launch; no persistent plaintext credentials in environment files or images. |
| Zero credential printing | Commons gateway | *[commons-core]* | Logs, memory stores, and traces are sanitised of API keys and bearer tokens; registries persist cryptographic fingerprints, never raw keys. Secret rejection at ingestion (REQ-GOV-05) and quarantine routing for conflicting claims (REQ-GOV-04) are the ingestion-policy expression of the same principle *[commons-core; implemented in the public Engraphis local core — capture-time secret rejection ([secrets.py](https://github.com/Coding-Dev-Tools/engraphis/blob/main/engraphis/core/secrets.py)), sticky quarantine with inspection-only retention ([poisoning.py](https://github.com/Coding-Dev-Tools/engraphis/blob/main/engraphis/core/poisoning.py)), deterministic conflict detection ([conflicts.py](https://github.com/Coding-Dev-Tools/engraphis/blob/main/engraphis/core/conflicts.py)), main branch as of 2026-12-23]*; departmental policy-configuration surfaces are *[enterprise-delta: required]*. |

Telemetry and audit stores are encrypted and access-controlled to the
standard of the material they describe (REQ-OBS-02).

---

## 7. Summary: what is native where, and what is the delta

- **Native to the data plane** *[data-plane-native, cited above]*:
  multi-protocol unification over one namespace, network-space fabric
  isolation, QoS throttling, and storage-tier KMS integration. These
  protect and move bytes; they assert nothing about claims.
- **Native to the commons** *[commons-core]*: authenticated attribution
  with tri-state trust labelling, immutable claim provenance,
  supersession with audit-chain survival, read-time join reporting,
  visible drop lifecycle, and secret rejection/redaction. These govern
  meaning; they isolate no network.
- **The enterprise delta** *[enterprise-delta: required]*: federated
  OIDC/SAML authentication for agents and operators; semantic-namespace
  isolation with per-tenant keys; door-unified audit; configurable
  multi-year retention with legal-hold override reaching derived
  artifacts; elimination of standing break-glass privilege; and
  semantic-store encryption under enterprise KMS.
- **Open problems carried explicitly** *[open-problem]*: audit-log content
  policy, and attribution across delegated execution paths. Both are
  policy-and-mechanism questions the complete solution must answer; this
  draft states them and does not pretend they are answered.
