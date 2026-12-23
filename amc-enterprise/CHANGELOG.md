# Changelog
## Final precision fixes 2026-12-23

Arize Phoenix telemetry on by default stated in §10 (air-gap configured,
not default; `PHOENIX_TELEMETRY_ENABLED=false`). Broadcom limitation
scoped to VLAN tagging/network spaces in §05, not general NIC support.
Engraphis exact file URLs integrated in §06/§09/§10 and references [20];
markers 6-7 closed as implemented facts; confidence defaults stated
non-uniform (memories 1.0, edge_supports 0.5, edges weight/no
confidence); conflicts.py cited as detector-only, MCP surfacing claim
narrowed out pending its own URL. WEKA "synchronous snapshots" flagged
in §08 as incremental point-in-time snapshots, not synchronous
replication; snapshot-based scheduled/background upload wording adopted.
## Final integration pass 2026-12-23 (before Gary review)

Adversarial-review correction incorporated: Severity 1 retracted by
Friendly (256 tenants incl. root documented); draft text was correct.
Citation repairs applied: Arize Phoenix dead URLs replaced with current
docs (ELv2 server, Apache-2.0 client/OpenInference, SSO free to
self-host; stale SAML-to-AX claim dropped); Pensando/network-spaces
stated as documented Mellanox-on-every-backend assumption with Pensando
the open exception; replication marker kept as vendor question
(licensing page does not document semantics); Engraphis claims narrowed
to public root/README support with exact file URLs still owed.
Engraphis cited publicly (engraphis.com, Coding-Dev-Tools/engraphis,
Apache-2.0 local core; hosted Team as founding pilot). WEKA
NFS-over-RDMA settled negative (documented NFS requires `proto=tcp`);
no interim NFS path into AIC. Markers closed with primary URLs and
retrieval dates: §09 directory/tenancy/QoS/KMS (multi-tenancy maximums),
§09 scoped identity (AMC/bot-identity pattern files), §10 WEKA/AMD/vLLM
observability surfaces, §10 Phoenix licence, §10 Datadog posture,
§04/§06 Engraphis citation.

### Remaining [VERIFY] inventory

No inline `[VERIFY: …]` markers remain in docs. Open items, by
disposition:

- **Vendor questions:** Pensando support for WEKA network spaces
  (§05, §08, §11); WEKA EPYC 6th-generation "Venice" host support
  (§08, §11); WEKA cross-site replication semantics (§08, §11).
- **Open by design:** public WEKA/AMD departmental reference
  configuration (§08; §11 validation milestone); observability layer
  (§10, §12).
- **Owed exact URL:** Engraphis MCP conflict-review surface only —
  secret-rejection, quarantine, conflict detection, and
  bi-temporal/provenance/audit schema now cited at file level
  (secrets.py/poisoning.py/conflicts.py/schema.py, main branch
  2026-12-23) and closed as implemented facts (markers 6-7). Pin commit
  for archival edition.
- **Phase 0 (Gary):** name, license, venue, attribution.

Not published. Draft ready for Gary review.
## Phase 2 integration 2026-12-23

Phase 1 fact files (WP1-WP7) spot-verified against primary sources and
integrated into §05-§10; references [8]-[11] replaced with primary sources,
[14]-[19] added with retrieval dates. Sizing re-cut around published
minimums (Axon 32 POSIX-only; dedicated 8; VAST/DDN minimums credited);
observability memory-span gap stated as finding; enterprise delta recast
as capability classes with data-plane/commons separation. Verification
corrections applied: Graphiti backend list current (Kuzu dropped), Mem0
superseded-as-history credited, EverOS explicit scoping corrected,
Phoenix/OpenInference 11 span kinds, OTel GenAI 9 operation values,
Phoenix licence and Datadog air-gap left unverified rather than asserted.

## Unreleased — draft for review (2026-12-23)

### Complete-solution positioning 2026-12-23

- Per Gary's direction, AMC-Enterprise now leads as the more complete
  solution vision — five service layers, governance, identity, audit,
  observability posture, and sizing as one system — in the README
  opening, §00 positioning, and §01 problem framing. Departmental is a
  deployment tier (§08), not the solution's identity; phrasing that made
  the architecture sound like an edition, a workgroup tool, or an add-on
  to AIC was removed.
- AIC layer boundary kept: AIC is one mechanism (Layer 4 KV sharing)
  within the complete governed solution, neither competitor nor host
  product. "AIC makes shared context fast; AMC-Enterprise is the
  complete governed solution that makes shared context trustworthy and
  reusable."

### AIC positioning integrated 2026-12-23

- AMD Infinity Context (AIC) named as the Layer 4 mechanism in the
  worked example (README, §00, §03): iteration/complement, not
  competitor. "AIC makes shared context fast; AMC-Enterprise makes
  shared context trustworthy and reusable." Layer boundary stated:
  AIC moves computed context; the commons governs it.
- §03 Layer 4 describes the AIC stack (llm-d, vLLM, LMCache, NIXL,
  hipFile/AIS, Pensando) with epistemic labels and maturity:
  early-access tech preview per the public repo; Q4 2026 launch is a
  vendor-roadmap claim [12][13].
- §05 states plainly that initial AIC backends are VAST, Dell
  PowerScale, HPE, and NetApp via NFS-over-RDMA, with WekaFS "to
  follow"; competitors credited with the initial-backend head start.
  WEKA-as-AIC-backend is a §11 validation milestone (now the concrete
  first milestone), not existing fact.
- New requirements REQ-GOV-08 (KV invalidation on
  supersession/revocation), REQ-GOV-09 (ACL inheritance source →
  cached KV), REQ-GOV-10 (cache-key identity bound to claim/document
  versions), with traceability; invariants updated to REQ-GOV-01…10
  (§02, §03). §12 gains KV invalidation semantics as an open problem.
- References [12] AMD AIC blog (page date 2026-07-22, retrieved
  2026-12-23) and [13] ROCm/rocm-aic repo (retrieved 2026-12-23,
  undated weaker class for maturity) added under the citation
  convention.

### Revisions 2026-12-23 (following Friendly's review)

- Terminology: the five services are now **service layers** (Layer 1
  semantic memory, Layer 2 indexed memory tree, Layer 3 shared workspace,
  Layer 4 KV-cache sharing, Layer 5 inference infrastructure) throughout
  docs, diagrams, and schemas. "Tier" is reserved for deployment tiers
  (workgroup / departmental / enterprise, §08) and "tiering" for
  storage/cache tiering. Schema field `tierResidency` renamed
  `layerResidency`.
- Attribution criterion made explicitly load-bearing: weighting stated once,
  up front, in §00 and §06, so the worked example's frequency follows from
  the criteria rather than reading as advocacy.
- Completeness claims for the fixed AMD + WEKA core tied explicitly to the
  validation programme (§11) wherever asserted; the unvalidated-core
  admission kept in the open.
- Citation convention adopted (§00, references.md): URL, page's own date
  where present, and retrieval date per reference; undated vendor pages
  flagged as a weaker source class.


First draft of the AMC-Enterprise reference architecture: positioning and
method, problem and personas, numbered requirements, five-service
architecture, data model, criteria-first selection chapters (WEKA,
Engraphis, Obsidian as worked examples), deployment sizing tiers, enterprise delta,
observability as candid open problem, proposed validation plan and
conformance profile, open problems, diagrams, schemas, references.

Not published. License decision pending (see LICENSE). Name is a working
name.

### Open verification items in this draft

Collected from `[VERIFY: …]` markers in the text; each must gain a public
source or be removed before publication:

- Engraphis public documentation URL (§04, §06).
- WEKA NFS-over-RDMA as AIC backend; Pensando network spaces; EPYC
  "Venice" host support; cross-site replication; public WEKA/AMD
  departmental reference configuration (§05, §08).
- WEKA directory/SSO, tenancy, QoS, encryption/KMS precise public claims;
  public source for commons identity/secret-rejection/quarantine before
  "runs today" labels (§09).
- WEKA/AMD observability surfaces; Phoenix licence; Datadog air-gap (§10).
- Phase 0 decisions: name, license, venue, attribution (LICENSE, README).
