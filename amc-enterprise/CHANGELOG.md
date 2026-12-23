# Changelog

**Version history and open items by disposition.** Each release states
what it contains and what it deliberately leaves open.

---

## 1. v0.1 — 2026-12-23

**Initial publication** of the AMC-Enterprise reference architecture: positioning
and method, problem and personas, numbered requirements, five-layer
architecture, data model, criteria-first selection chapters (WEKA, Engraphis,
and Obsidian as worked examples), sizing and deployment tiers, enterprise
delta, observability, validation plan and conformance profile, and open
problems — with diagrams, architecture-level schemas, and references to
public sources. Revised the same day to specify the workspace layer in
full: agent file shares and protocol options (§03), shares as a
data-plane selection criterion (§05), and a workspace-layer sizing model
(§08), with requirements REQ-ACC-05…08 and REQ-SIZ-03 (§02). Revised
again the same day to make the project the organizing unit —
employee/agent/project relationships, project-scoped semantic and
tree organization by configuration or policy, project-bounded
SMB/CIFS share provisioning, explicit cross-project sharing
(§03, §04, §06, §07, §09; REQ-ACC-09…12) — and to state storage
bounds and layer allocation: configurable share capacity at the
8-server floor and at documented maximums, semantic-database
footprint by claim count, and KV-pool allocation by bytes per token
and retention (§08; REQ-SIZ-04).

### Open items

**Stated here by disposition;** each is treated in the section cited.

- **Vendor questions:** Pensando support for WEKA network spaces
  (§05, §08, §11); WEKA EPYC 6th-generation "Venice" host support
  (§08, §11); WEKA cross-site replication semantics (§08, §11).
- **Open by design:** a public WEKA/AMD departmental reference
  configuration (§08; first milestone of the §11 validation programme);
  the observability layer (§10, §12).
- **Citation refinement:** Engraphis MCP conflict-review surface to be cited
  at file level; Engraphis references to be pinned to a commit for the
  archival edition.
