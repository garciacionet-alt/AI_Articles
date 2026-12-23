# References

**Public sources for vendor and competitor claims.** Vendor-documented
claims are the vendors' own; citation is not verification. Claims that
public sources do not support are not asserted; open items are recorded
in the changelog by disposition.

> **A note on how to read these entries.** An undated vendor page is a
> weaker source class than a dated one, and the entries say so where it
> applies. Where public material is silent or contradictory, the
> architecture text states the gap rather than resolving it by assertion.

---

## 1. Citation convention

**Each reference records three things:** the URL; the page's own date where the
page carries one; and the retrieval date. Vendor documentation pages
frequently carry no date. An undated vendor page is a **weaker source
class**: it is flagged as such below and must not be the sole support for a
claim that can move (product status, validation status, edition
definitions). Where the page carries no date,
the entry says so and is treated as undated — weaker class — until the date
is verified from the page itself. The retrieval date lets a later reader
tell whether a claim was fresh when it was made.

---

## 2. Sources

**The sources, in citation order.**

[1] WEKA, NeuralMesh reference architecture (multi-protocol: POSIX, NFS,
SMB, S3; single namespace).
https://www.weka.io/resources/reference-architecture/nvidia-hgx-h100-h200-and-b200-reference-architecture-for-cloud-partners
Page date: not yet recorded — treat as undated vendor page (weaker
source class) until verified from the page. Retrieved: 2026-12-23.

[2] HPE, Solutions with WEKA (NeuralMesh protocol support: POSIX, NFS, S3,
SMB; minimum cluster sizing for that solution).
https://www.hpe.com/psnow/downloadDoc/HPE%20Solutions%20with%20WEKA%20for%20NVIDIA%20Cloud%20Partner%20on%20HPE%20ProLiant%20DL325%20Gen11-a50011715enw.pdf?id=a50011715enw&isFutureVersion=true&ver=2&form=false&preview=false&print=&hf=regular
Page date: not yet recorded — treat as undated vendor page (weaker
source class) until verified from the page. Retrieved: 2026-12-23.

[3] WEKA, Augmented Memory Grid (persistent KV cache / token warehouse;
dedicated and converged deployment).
https://www.weka.io/article/unlocking-scalable-inference-with-weka-augmented-memory-grid
Page date: not yet recorded — treat as undated vendor page (weaker
source class) until verified from the page. Retrieved: 2026-12-23.

[4] WEKA, AI storage and scalable inference (Augmented Memory Grid in
NeuralMesh; Axon converged on GPU hosts; open-source LMCache/NIXL
integrations).
https://www.weka.io/article/democratizing-ai-inference-the-future-of-ai-should-take-minutes-not-weeks
Page date: not yet recorded — treat as undated vendor page (weaker
source class) until verified from the page. Retrieved: 2026-12-23.

[5] VAST Data, AI Operating System (DataStore NFS/SMB/S3, DataBase,
InsightEngine real-time RAG, AgentEngine).
https://www.vastdatastore.ai/
Page date: not yet recorded — treat as undated vendor page (weaker
source class) until verified from the page. Retrieved: 2026-12-23.

[6] DDN platform map (EXAScaler parallel filesystem; Infinia inference/data
platform; protocol services).
https://ddnfg.com/learn/ddn-platform-map/
Page date: not yet recorded — treat as undated vendor page (weaker
source class) until verified from the page. Retrieved: 2026-12-23.

[7] DDN, Infinia 2.4 (multi-tenancy, identity, native POSIX, S3, KV-cache
acceleration claims).
https://www.ddn.com/blog/infinia-2-4-launch-for-gpu-utilization-production-ai/
Page date: not yet recorded — treat as undated vendor page (weaker
source class) until verified from the page. Retrieved: 2026-12-23.

[8] Graphiti (Zep) — bi-temporal context graph, validity windows, episode
provenance, Apache-2.0; operator builds tenancy/access control.
https://raw.githubusercontent.com/getzep/graphiti/main/README.md
Page date: none (moving main branch — weaker source class for status
claims). Retrieved: 2026-12-23.

[9] Mem0 — multi-level scoping (user/agent/app/run), LLM-managed fact
updates, Apache-2.0.
https://raw.githubusercontent.com/mem0ai/mem0/main/LICENSE
https://docs.mem0.ai/llms-full.txt
Page date: none (moving main branch / undated docs — weaker class).
Retrieved: 2026-12-23.

[10] EverOS — Markdown source of truth, derived SQLite/LanceDB indexes,
app/project scoping, deprecated_by soft-archive, Apache-2.0.
https://raw.githubusercontent.com/evermind-ai/everos/main/README.md
https://raw.githubusercontent.com/evermind-ai/everos/main/docs/storage_layout.md
Page date: none (moving main branch — weaker class). Retrieved: 2026-12-23.

[11] Memory-tree alternatives — Basic Memory (Markdown, typed relations,
AGPL-3.0), OpenViking (viking:// virtual filesystem, AGPL-3.0 server /
Apache-2.0 SDKs), Obsidian licensing (free for commercial use, optional
Commercial licence).
https://raw.githubusercontent.com/basicmachines-co/basic-memory/main/README.md
https://raw.githubusercontent.com/volcengine/OpenViking/main/README.md
https://obsidian.md/license
Page dates: repositories undated (weaker class); Obsidian licence page
2025-02-20. Retrieved: 2026-12-23.

[12] AMD, ROCm AMD Infinity Context (AIC): open KV-cache storage tier
for distributed inference on Instinct; stack (llm-d, vLLM, LMCache,
NIXL, hipFile/AIS, Pensando); initial NFS-over-RDMA backends VAST, Dell
PowerScale, HPE, NetApp; WekaFS/Lustre/IBM GPFS/object-over-RDMA to
follow; roadmap claims (Sep 2026 tech preview, Q4 2026 launch, H1 2027
hipObject) are vendor roadmap.
https://rocm.blogs.amd.com/software-tools-optimization/amd-infinity-context/README.html
Page date: 2026-07-22. Retrieved: 2026-12-23.

[13] ROCm/rocm-aic repository: early-access technology preview,
production use not recommended.
https://github.com/ROCm/rocm-aic
Page date: not yet recorded — repository, treat as undated (weaker
source class) for maturity claims until a dated release is cited.
Retrieved: 2026-12-23.

[14] WEKA documentation — licensing editions (XPS/XCL/XOS), additional
protocols, Axon overview, native multi-tenancy and maximums (256 tenants
incl. root), prerequisites/compatibility, hardware planning, filesystems.
https://docs.weka.io/licensing/overview
https://docs.weka.io/additional-protocols/additional-protocols-overview
https://docs.weka.io/neuralmesh-axon/neuralmesh-axon-overview
https://docs.weka.io/operation-guide/weka-native-multi-tenancy-management
https://docs.weka.io/operation-guide/weka-native-multi-tenancy-management/multi-tenancy-maximums
https://docs.weka.io/planning-and-installation/prerequisites-and-compatibility
Page date: none recorded (undated vendor docs — weaker class).
Retrieved: 2026-12-23.

[15] WEKA — Instinct sizing brief ("WEKA-tested, not AMD-validated");
NeuralMesh 6 announcement.
https://www.weka.io/resources/technical-brief/sizing-weka-client-front-end-cores-for-amd-instinct-gpu-servers
https://www.weka.io/news/neuralmesh-6-enterprise-agentic-ai
Page date: not yet recorded — weaker class until verified from page.
Retrieved: 2026-12-23.

[16] AMD — Helion rackscale solutions; open rack blueprint; ROCm release
notes and compatibility matrix (ROCm 10.2: vLLM 0.32, SGLang 0.5.21);
Pollara/storage data-movement blog.
https://www.amd.com/en/products/rackscale-solutions/helion.html
https://newsroom.amd.com/news/open-rack-blueprint-scale-agentic-ai/
https://rocm.docs.amd.com/en/latest/compatibility/compatibility-matrix.html
https://www.amd.com/en/blogs/by-author/accelerating-data-movement-between-storage-and-ai-compute-.html
Page date: not yet recorded for product pages (weaker class).
Retrieved: 2026-12-23.

[17] VAST — EBox introduction (11-unit), whitepaper (VoC/DBox minimums),
AMD inference blog (9x TTFT / 9.7x throughput, lab conditions, §05).
https://www.vastdata.com/blog/introducing-the-ebox
https://www.vastdata.com/whitepaper
https://www.vastdata.com/blog/beyond-hbm-limits-accelerating-inference-with-vast-amd
Page date: not yet recorded — weaker class. Retrieved: 2026-12-23.

[18] DDN — CORE unified data engine; Infinia platform guides (7-instance
cloud minimums; internal-docs host — a public-facing URL is wanted
for a future edition); EXAScaler cloud.
https://www.ddn.com/press-releases/ddn-launches-ddn-core-the-unified-data-engine-powering-the-ai-factory-era/
https://internal-docs.ddn.io/infinia/platforms/google-cloud-platform
https://wiki.whamcloud.com/display/PUB/EXAScaler+Cloud
Page date: not yet recorded — weaker class. Retrieved: 2026-12-23.

[19] Observability candidates — Langfuse observation types/self-host/
OTel; Phoenix span kinds/self-hosting/RBAC; LangSmith self-hosted/run
types/OTel; Datadog LLM observability terms/OTel; Grafana Tempo
architecture/licensing; OpenTelemetry GenAI attribute registry. Span-kind
vocabularies as enumerated in §10 (no distinct memory span type found).
https://langfuse.com/docs/observability/features/observation-types.md
https://arize.com/docs/phoenix/tracing/concepts-tracing/otel-openinference/span-kinds
https://docs.langchain.com/langsmith/self-hosted
https://docs.datadoghq.com/llm_observability/quickstart/terms/
https://grafana.com/docs/tempo/latest/introduction/architecture/
https://opentelemetry.io/docs/specs/semconv/registry/attributes/gen-ai/
Page date: none recorded (undated docs — weaker class; re-sample for a
future edition, GenAI conventions are moving). Retrieved: 2026-12-23.

[20] Engraphis — local-first inspectable memory; Apache-2.0 local core,
bi-temporal history, scoped project knowledge, bounded cited recall.
Hosted Team layer cited as founding pilot only (site/README availability
wording differs; local core is the cited surface).
https://engraphis.com
https://github.com/Coding-Dev-Tools/engraphis
https://github.com/Coding-Dev-Tools/engraphis/blob/main/engraphis/core/secrets.py
https://github.com/Coding-Dev-Tools/engraphis/blob/main/engraphis/core/poisoning.py
https://github.com/Coding-Dev-Tools/engraphis/blob/main/engraphis/core/conflicts.py
https://github.com/Coding-Dev-Tools/engraphis/blob/main/engraphis/core/schema.py
File-level citations close secret-rejection, quarantine, conflict
detection, and bi-temporal/provenance/audit schema as implemented facts
(main branch as of 2026-12-23; pin a commit for archival edition).
Confidence defaults non-uniform: memories 1.0, edge_supports 0.5, edges
weight/no confidence. conflicts.py is detector-only; MCP review-surface
claim not asserted without its own URL.
Page date: repository created 2026-06-30; README undated (weaker class
for status claims). Retrieved: 2026-12-23.

[21] AMC pattern and bot identity — per-agent subspaces,
write-in-your-own-space, per-bot credentialing and admission authority.
https://github.com/garciacionet-alt/AI_Articles/blob/main/agent-memory-commons/PATTERN.md
https://github.com/garciacionet-alt/AI_Articles/blob/main/bot-identity/PATTERN.md
https://github.com/garciacionet-alt/AI_Articles/blob/main/bot-identity/IMPLEMENTATION.md
Page date: none (moving main branch — weaker class). Retrieved: 2026-12-23.

[22] Observability surfaces — WEKA LWH Prometheus exporter; AMD SMI;
vLLM metrics; Arize Phoenix current docs (ELv2 server, Apache-2.0
client/OpenInference, SSO free to self-host); Datadog LLM Observability
(hosted, span-metered; no documented self-hosted backend).
https://docs.weka.io/monitor-the-weka-cluster/the-wekaio-support-cloud/export-cluster-metrics-to-prometheus
https://rocm.docs.amd.com/projects/amdsmi/en/latest/
https://docs.vllm.ai/en/latest/serving/metrics.html
https://arize.com/docs/phoenix
https://docs.datadoghq.com/llm_observability/
Page date: Arize docs updated 2026-12-22; others undated (weaker
class). Retrieved: 2026-12-23.

[23] WEKA capacity and filesystem documentation — net-capacity formula
(hot spare, stripe 3–16 plus protection 2 or 4, fixed 10% filesystem
overhead); filesystem limits (1,024 filesystems; 1 EiB SSD; 14 EiB
with object store; 6.4 trillion files; older versions state
512 PB / 14 EB); thin provisioning and filesystem-per-project
pattern; directory quotas (four nesting levels, over-provisioning,
no documented count/size cap); SMB maximum 1,024 shares per SMB
cluster (3–8 servers).
https://docs.weka.io/weka-system-overview/filesystems-object-stores-and-filesystem-groups.md
https://docs.weka.io/weka-system-overview/cluster-capacity-and-redundancy-management.md
https://docs.weka.io/weka-filesystems-and-object-stores/quota-management/quota-management
https://docs.weka.io/additional-protocols/smb-support/smb-management-using-the-gui.md
Page date: none recorded (undated vendor docs — weaker class).
Retrieved: 2026-12-23. HPE, Solutions with WEKA
(14 × 7.68/15.36 TB per server; 8-node usable 484/968 TB) [2].
Lenovo, EveryScale design architecture for
WEKA storage (8-server building block, 204–982 TB usable).
https://lenovopress.lenovo.com/lp1698-lenovo-everyscale-design-architecture-for-weka-storage
Page date: 2023-03-10 update (older OEM reference; drive populations
have moved since). Retrieved: 2026-12-23.

[24] Semantic-store and KV sizing inputs — SQLite appropriate-use
guidance (281 TB database limit; sub-terabyte comfort; one writer);
WEKA Augmented Memory Grid per-token figures and token-warehouse
claims (dense-GQA rows reconcile with configuration arithmetic; the
MLA-model row does not and is treated as unverified in §08).
https://a1.sqlite.org/whentouse.html
https://www.weka.io/article/why-prefill-has-become-the-bottleneck-in-inference-and-how-augmented-memory-grid-helps
Page date: none recorded (undated — weaker class). Retrieved:
2026-12-23.

---

## 3. Sources still needed

**Worth knowing:** the gaps below are stated plainly rather than papered
over — each one bounds a claim the architecture does not yet make.

- Exact MCP server file URL before naming any Engraphis conflict-review
  tool as an implemented surface (§06); conflicts.py cited for detection
  only. Pin Engraphis commit for archival edition.
- Vendor answers (not sources): Pensando support for WEKA network
  spaces; WEKA EPYC 6th-generation "Venice" host support; WEKA
  cross-site replication semantics (§05, §08, §11).
- Axon POSIX-only verbatim public quote (§05, §08).
- DDN Infinia public-facing documentation URL replacing internal-docs
  host [18].
- Exact maximum WEKA backend-server count per cluster (§08 states
  hundreds, as documented, and no exact maximum); vendor clarification
  of the MLA-model per-token KV figure (§08).
- AIC dated release / current status superseding [13] maturity note;
  Infera relationship; hipFile GA (ROCm 7.14) primary page.
