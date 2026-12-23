# 07 — Selection: indexed memory tree

## 1. Criteria

Layer 2 of the complete AMC-Enterprise solution (§00, §03): the
inspectable text layer beneath the governed semantic memory of §06 and
above the Layer 4 KV-cache mechanism, which shares computed context but
supplies no readable record. This layer is where a person can audit what
the commons holds without trusting any index.

The indexed memory tree is the commons' inspectable layer (§03). We value,
in order:

1. **Human-readable text as the truth** — files a person can open, read,
   edit, and diff without the commons running (REQ-ACC-02).
2. **Cross-linking** — explicit links between notes that compound into a
   navigable graph for people and agents alike.
3. **Derived, rebuildable index** — search is a convenience over the text,
   never the durable record. Deleting the index must lose nothing.
4. **Plain-format portability** — the tree survives tool substitution; this
   layer is swappable by design (REQ-MOD-01).

---

## 2. Worked example: Obsidian

**Obsidian is the memory tree in the Agent Memory Commons *[runs today]*:** a
vault of Markdown files with wikilinks, searchable and cross-linked,
readable by people in the Obsidian client and by agents as plain text. It
satisfies the criteria directly — Markdown is the truth, links are explicit
in the text, and any index over the vault is derived.

Two qualifications, stated plainly. Obsidian is a client and a format more
than a service; this architecture names the service generically (indexed
memory tree) with Obsidian as the worked example, parallel to Engraphis in
§06. And a departmental deployment must supply what a personal vault does
not: access control, concurrent-write discipline, and audit — provided here
by the commons layers around the tree (single namespace, policy enforced
once, §03/§09), not by the tree tool itself.
Licensing does not obstruct that deployment: Obsidian is proprietary
software, free for all purposes including commercial use, with optional
paid Catalyst and Commercial licences; data is stored locally and is not
sent to the vendor's server in ordinary use *[vendor-documented]*
(Obsidian, License Overview, last updated 2025-02-20,
https://obsidian.md/license, retrieved 2026-12-23). The enterprise
question is therefore not licence cost but the closed client: the
architecture's commitment is to the Markdown format, which survives
replacing the client, not to the client itself.

---

## 3. Alternatives, mentioned

- **Basic Memory** stores notes as Markdown files that are the source of
  truth, with typed relations written as `- relation_type [[Target]]`,
  categorized observations, and a local SQLite index rebuildable from
  the files, exposed over MCP *[vendor-documented]* [11] — a natural
  substitute where MCP-native access is valued. It is AGPL-3.0 and
  described by its project as suitable for air-gapped deployment *[vendor-documented]*
  [11]; the copyleft licence, not the format, is what an enterprise
  integrator must clear. It should not be confused with the MCP
  reference memory server (`@modelcontextprotocol/server-memory`),
  whose source of truth is a single JSONL graph file rather than a text
  tree and which therefore fails criterion 1 outright
  *[vendor-documented]* [11].
- **EverOS** keeps Markdown files as source of truth, partitioned by
  `<app_id>/<project_id>` into `users/` and `agents/` scopes, with
  derived SQLite/LanceDB indexes rebuildable from the Markdown and no
  external database required; it is Apache License 2.0
  *[vendor-documented]* [10]. Mentioned in §06 as well, because it spans
  both layers, which an integrator may count as simplicity or as
  coupling.
- **OpenViking** organizes memory, resources, and skills as a tiered
  Markdown filesystem under `viking://` URIs, with `.abstract.md` (L0)
  and `.overview.md` (L1) summaries above full detail (L2)
  *[vendor-documented]* [11], relevant where tiered context loading is
  the priority. Its licensing is split: the server core is AGPL-3.0,
  while the SDKs, CLI, and RAGFS components are Apache License 2.0
  *[vendor-documented]* [11] — a distinction an integrator embedding
  only the client components may find material.

Primary sources for the licensing and format claims above, retrieved
2026-12-23: Basic Memory README and note format
(https://raw.githubusercontent.com/basicmachines-co/basic-memory/main/docs/NOTE-FORMAT.md);
EverOS README and storage layout
(https://raw.githubusercontent.com/evermind-ai/everos/main/docs/storage_layout.md);
OpenViking README
(https://raw.githubusercontent.com/volcengine/OpenViking/main/README.md);
MCP reference memory server README
(https://raw.githubusercontent.com/modelcontextprotocol/servers/main/src/memory/README.md).
Repository `main` branches are undated and moving; the claims are
stated as of retrieval.

---

## 4. Project scoping

**The memory tree is organized by project the way the workspace layer
is provisioned by project** (REQ-ACC-10/12): the pleasant default is
that an employee opening the tree sees their projects, and each
project's tree is the inspectable record of that project's work. By
configuration, each project receives its own vault or top-level tree
on the shared namespace, exported to members through the same
membership-derived access list as its SMB/CIFS share (§03 section 4)
— in the worked example, an Obsidian vault per project over Markdown
files *[runs today as format; per-project vault provisioning is
proposed]*. By policy, one tree carries project attribution in path
and front-matter, and the commons layers around the tree (§03/§09)
enforce membership on read, write, and search — necessary because the
tree tool itself supplies no access control, as section 2 states.
EverOS's `<app_id>/<project_id>` Markdown partition, separating
`users/` from `agents/` scopes *[vendor-documented]* [10], is the
alternative whose layout most directly anticipates this requirement.
Cross-links between projects are governed references (REQ-ACC-11): a
link may name another project's node, but following it requires
membership or an explicit share — the link graph must not become a
side channel around project visibility. When a project closes, its
vault archives with its share set and semantic namespace
(REQ-ENT-03), readable as plain Markdown long after the commons that
governed it has moved on — criterion 1 paying its way.

---

## 5. Access on the filesystem: plain text, no special API

**Agents access indexed memories on the filesystem.** *[proposed]*
The tree is plain-text documents with wikilinks on the shared
namespace, reached through the same doors as Layer 3 shares —
POSIX over RDMA inside the fabric for agents, SMB/NFS for the people
collaborating on the same project (§03 sections 2–3). An agent reads
a memory by opening a file, writes one by writing a file, and follows
a wikilink by resolving a path. Search runs against the derived
index, but the index is a convenience: with the index service down,
every document remains readable, greppable, and diffable, because
the text is the truth and the index is rebuildable (section 1).

**No special API is required, and that is the design.** Any harness
that can read files can use the tree; any human with share access can
inspect exactly what agents read, byte for byte; any tool that
understands Markdown and links participates without integration work.
Governance for this layer therefore lives where filesystem governance
lives — project-scoped vaults and membership-derived exports
(section 4), snapshot recovery, and the governed promotion act that
asserts tree material as Layer 1 claims (§03 section 6) — not in an
API checkpoint. The contrast with Layer 1 is intentional and stated
in §03 section 2: claims are reached through MCP because they must
pass a governance checkpoint; documents are reached through the
filesystem because they must remain inspectable without one.

**Redundancy comes from the namespace, not from a tree server.**
The text lives on the redundant data plane; the index service runs
paired across EPYC hosts (§08 section 5) and can be rebuilt from
text after any failure. No single host owns a project's tree, and
the failure of every index host still leaves the record readable —
the inspectable layer degrades to files, never to absence.

---

## 6. Conclusion, conditional

Against these criteria Obsidian fits as the worked example because the AMC
already operates it and the format properties are exactly the criteria. The
architecture's commitment is to the format properties — readable text,
explicit links, derived index — not to the client. Any substitute meeting
the conformance profile (§11) preserves the design.
