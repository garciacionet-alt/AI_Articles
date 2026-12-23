# 05 — Selection: data/memory plane

## 1. Criteria

**A departmental commons asks its data plane to play four roles at once:**
inference KV-cache layer, departmental data lake, RAG corpus store, and host
for governed agent memory (Layers 2–4 of §03) — plus a fifth, quieter
role: authoritative model library, from which inference hosts load
weights over the hot door (§08 section 6). We value, in order:

1. **Single-namespace multi-protocol access** — POSIX, SMB, NFS, and S3
   addressing the same data without copies (REQ-ACC-01).
2. **Software-defined deployment on open hardware** — commodity or OEM
   servers, converged or dedicated, at departmental scale (REQ-SIZ-02).
   As §08 shows, the two forms are not interchangeable at small scale:
   in the worked example the dedicated form is the departmental one and
   the converged form is a fleet-scale one.
3. **An architecture that does not compete with the commons layer above it**
   — the data plane should be a foundation partners build on, not a
   platform whose roadmap absorbs the commons (REQ-MOD-01).

This chapter selects a data plane for the complete solution, not a cache
in isolation. AMC-Enterprise is the governed system — memory, workspace,
identity, provenance, audit — in which a KV-cache mechanism such as AMD
Infinity Context (AIC) is one component (§00). A candidate that moves
context fastest but cannot host the human doors, the corpus, and the
governed memory on one namespace does not satisfy the criteria, however
strong its cache numbers; conversely, a candidate that hosts all four
roles but has no validated path to the Layer 4 mechanism carries that
gap openly, as the worked example does below.

---

## 2. Worked example: WEKA NeuralMesh

Against these criteria, and subject to the validation programme in §11,
WEKA NeuralMesh is an instructive fit
*[vendor-documented]*. NeuralMesh serves the same data over POSIX, NFS,
SMB, and S3 in a single namespace, with parallel POSIX access via a native
client and protocol services for the human and API doors [1][2]. Its
Augmented Memory Grid persists inference KV cache in a shared token
warehouse on NeuralMesh, so any inference host can serve any session with
cache hits intact, in dedicated or converged (Axon) deployment on the GPU
hosts' own NVMe [3][4]. WEKA is software on multi-vendor hardware and does
not field a competing agent or RAG platform; its open-source contributions
around KV-cache integration (LMCache/GPUDirect Storage, NIXL plugin) are
consistent with that posture [4].

### Editions are licensing; protocol posture is configuration

WEKA's public licensing documentation names three core editions
*[vendor-documented]* ([WEKA licensing overview](https://docs.weka.io/licensing/overview),
page dated 2026-10-05, retrieved 2026-12-22):

- **XPS** (Extreme Performance and Scale Performance Edition), the core
  on-premises flash license, includes POSIX, S3, SMB, NFS, and NVIDIA
  GPUDirect Storage (GDS) protocol support and local snapshots.
- **XCL** (Extreme Performance and Scale Hybrid Cloud Edition), the
  hybrid-cloud license, includes the same protocols and local snapshots,
  plus local Snap-To-Object for one local object-store repository.
- **XOS** (Extreme Performance Object Edition) is a standalone or add-on
  license for a cluster operating exclusively as an S3 object target.

The distinction this architecture cares about — POSIX-only versus
multi-protocol — is therefore not an edition boundary. XPS already
licenses all four doors; whether a given cluster serves them is a
deployment configuration. In a baseline configuration the frontend
containers serve native POSIX, and NFS, SMB, and S3 are added as protocol
containers *[vendor-documented]*
([WEKA additional protocol containers](https://docs.weka.io/additional-protocols/additional-protocols-overview),
page dated 2026-11-10, retrieved 2026-12-22). One deployment form is
POSIX-only by construction: NeuralMesh Axon, the converged form, which
also carries a 32-server minimum (§08). An Axon-only footprint therefore
does not by itself meet criterion 1; the multi-protocol configuration
this architecture selects is the dedicated form, or a converged fleet
paired with protocol services elsewhere on the same namespace — a pairing
whose exact topology is a §11 validation item, not an asserted fact.

The multi-protocol configuration is the relevant one for this architecture.
A POSIX-over-RDMA-only configuration is the right inference path inside the
rack, but a departmental product lives on the humans around the agents:
knowledge workers arrive over SMB, legacy estates speak NFS, pipelines
speak S3. Without those doors on the same namespace, every human
contribution needs an ingestion gateway or a copy step — precisely the copy
tax a single namespace exists to eliminate.

### Tenancy and QoS: VRDF, with a stated contradiction

NeuralMesh's native multi-tenancy isolates tenants in network spaces —
VLAN-backed, VPC-like, permitting overlapping IP ranges — over WEKA's
Virtualized RDMA Data Fabric (VRDF), with mount validation against the
tenant's assigned network spaces *[vendor-documented]*
([WEKA native multi-tenancy management](https://docs.weka.io/operation-guide/weka-native-multi-tenancy-management),
page dated 2026-12-10, retrieved 2026-12-22;
[WEKA NeuralMesh 6 announcement](https://www.weka.io/news/neuralmesh-6-enterprise-agentic-ai),
2026-07-21, retrieved 2026-12-22). Performance isolation is two-tier:
hard per-tenant limits on maximum throughput and IOPS, and filesystem
preferred QoS, under which I/O up to a preferred rate runs at normal
priority and I/O above it, up to the maximum, runs at low priority
*[vendor-documented]* (multi-tenancy management, above;
[WEKA manage filesystems](https://docs.weka.io/weka-filesystems-and-object-stores/managing-filesystems/managing-filesystems-1),
page dated 2026-10-05, retrieved 2026-12-22). For the commons this is
enforcement machinery the governance layer can use — per-workgroup caps
and a soft priority band for interactive agent traffic over bulk ingest —
not a substitute for commons-level attribution and audit (§03, §09).

The tenant ceiling is contradicted within WEKA's own public material,
and the contradiction stands unresolved in the public material. The documentation's
maximums page states 256 tenants per cluster including the root tenant
(255 user tenants plus root) and 256 network spaces
*[vendor-documented]*
([WEKA multi-tenancy maximums](https://docs.weka.io/operation-guide/weka-native-multi-tenancy-management/multi-tenancy-maximums),
page dated 2026-11-15, retrieved 2026-12-22). The NeuralMesh 6 press
release claims virtual multi-tenancy scales to more than 1,000 isolated
logical tenants per cluster. Both are vendor statements; they cannot both
be the engineering maximum for the same configuration. This architecture
sizes and makes guarantees against the documented maximum of 256 and
treats the press figure as an unreconciled vendor claim until WEKA
publishes a maximums page that supports it. For departmental tenancy —
workgroups, not thousands of tenants — 256 is not a binding constraint,
but a reference architecture must not quote the larger number because it
is larger.

A hardware qualification attaches to network spaces: WEKA's prerequisites
documentation states that network spaces for native multi-tenancy use VLAN
tagging and require an NVIDIA Mellanox NIC on every backend server, and
that Broadcom NICs do not support VLAN tagging or network spaces — a limitation specific to VLAN tagging/network spaces, not a general statement about Broadcom NIC support, as some Broadcom models are listed as supported NICs generally
*[vendor-documented]*
([WEKA prerequisites and compatibility](https://docs.weka.io/planning-and-installation/prerequisites-and-compatibility),
page dated 2026-12-22, retrieved 2026-12-22). AMD Pensando NICs — the
networking in the AMD worked example — appear nowhere in that
prerequisites statement. The documented design assumption is therefore
Mellanox on every backend server for network spaces, with Pensando as
the open exception, not an equally unknown alternative
*[vendor-question: Pensando support for WEKA network spaces]*. A design
that needs VRDF tenant isolation on an all-Pensando backend is
unvalidated until WEKA answers, and the bill of materials must either
include Mellanox backend NICs or forgo network-space isolation and lean
on commons-level governance.

---

## 3. Agent file shares as a selection criterion

**The workspace layer is where a data plane earns or loses the commons
daily.** KV-cache numbers are episodic; agent home shares, project
shares, quotas, and snapshots (§03) are touched by every agent session
and every human collaborator. Weighed on that workload, the criteria of
section 1 sharpen into four share-specific questions: does one namespace
serve the agent door (POSIX) and the human doors (SMB/NFS) and the
pipeline door (S3) on the same data; are quotas and QoS enforceable per
tenant, filesystem, or share; are snapshots and object tiering native;
and what do cross-protocol locking and ACL semantics actually promise?

**The worked example answers the first three well.** NeuralMesh serves
POSIX, NFS, SMB, and S3 in a single namespace [1][2], so an agent's home
share written over POSIX/RDMA is the same data a knowledge worker opens
over SMB and a pipeline reads over S3 — no copy step in the promotion
path. Capacity quotas and QoS caps are documented per tenant under
native multi-tenancy *[vendor-documented]*
([WEKA native multi-tenancy management](https://docs.weka.io/operation-guide/weka-native-multi-tenancy-management),
retrieved 2026-12-23), with filesystem preferred QoS beside them
(section 2) — the enforcement machinery REQ-ACC-07 needs, at tenant and
filesystem grain. Local snapshots are included in the XPS and XCL core
licenses, XCL adds local Snap-To-Object, and the DPO add-on adds tiering
and local/remote Snap-To-Object *[vendor-documented]* (licensing
overview, section 2; [14]) — so snapshot retention and cold tiering of
share contents are licensed features of the worked example, not a second
product. Object tiering extends the same namespace onto S3-compatible
object storage rather than forking it *[vendor-documented]*
([WEKA managing object stores](https://docs.weka.io/weka-filesystems-and-object-stores/managing-object-stores),
retrieved 2026-12-23). On the fourth question the worked example is
weaker, and section 4 states it plainly: SMB/NFS cross-protocol locking
is documented as not honoured across doors, and POSIX versus SMB/AD ACL
semantics differ. The architecture's one-writing-door contract (§03)
exists because of that documented limit, not in ignorance of it.

**VAST is credited with the strongest documented share semantics of the
three.** DataStore serves the same data over NFS, SMB, and S3
simultaneously — a file written over NFS is an object in the bucket —
with a view exposing one path to several protocols at once
*[vendor-documented]*
([VAST DataStore overview](https://docs.vastdata.com/develop/docs/dev-datastore-overview),
retrieved 2026-12-23) [5]. VAST claims distributed file locking across
NFS, SMB, and S3 and one permission model enforced consistently across
the three *[vendor-documented]*
([VAST DataStore](https://www.vastdata.com/platform/datastore),
retrieved 2026-12-23) — precisely the cross-protocol guarantees the
worked example documents as absent, and a reader weighting share
semantics first should weigh that heavily. Per-tenant quotas and QoS,
per-view/per-user QoS caps across NFS/SMB/S3, and snapshots are likewise
documented *[vendor-documented]*
([VAST multi-tenancy considerations](https://docs.vastdata.com/docs/1-multi-tenancy-considerations);
[VAST DataStore concepts](https://docs.vastdata.com/develop/docs/dev-datastore-concepts-index),
retrieved 2026-12-23). Two qualifications stand: buckets with object
locking or versioning are S3-only and cannot also be used over NFS or
SMB *[vendor-documented]* (DataStore overview, above), so versioned
artifact buckets leave the shared namespace; and VAST offers no native
parallel POSIX door of the kind criterion 1 values for the agent side —
its agent-facing path is NFS, including NFS over RDMA, where it is
strong (section 5). The share-semantics lead is real; it is bought
inside the closed platform criterion 3 weighs against.

**DDN answers the share questions across its two-engine seam.** On the
EXAScaler side, POSIX is native and NFS/SMB and S3 arrive as data
services (NSDS and S3DS) exporting the filesystem *[vendor-documented]*
([DDN EXAScaler support subscription](https://www.ddn.com/resources/brochures-and-datasheets/exascaler-sw-support-subscription/),
retrieved 2026-12-23) [6], with per-tenant quota enforcement in its
multi-tenancy offering *[vendor-documented]*
([DDN multi-tenant AI factories](https://www.ddn.com/press-releases/ddn-accelerates-inference-and-lowers-cost-per-token-while-expanding-multi-tenant-training-for-ai-factories/),
retrieved 2026-12-23). On the Infinia side, native POSIX and S3 with
production-grade multi-tenancy and fine-grained access control are
documented in 2.4 *[vendor-documented]* [7] — but the human SMB/NFS
doors are not part of Infinia's documented protocol set in the public
material reviewed, so a commons whose agents live on Infinia still
needs EXAScaler, or another system, for its human shares. That is the
seam of section 5 felt at share level: each engine answers some of the
four questions, neither answers all four on one namespace.

The share-level reading therefore matches the chapter's: WEKA's
conjunction — one namespace, all four doors, quotas, snapshots, and
tiering as licensed features, on open hardware, without a competing
commons layer — is the fit against these criteria, with cross-protocol
locking and ACL semantics as its documented weakness and VAST's
documented strength. A deployment whose dominant risk is simultaneous
cross-protocol writes, rather than composability, has a defensible
selection in VAST on this criterion alone, and the text says so.

---

## 4. Caveats, stated plainly

> **A note on this section.** The caveats below are part of the selection
> argument, not footnotes to it — each one is a cost, a limit, or a
> contradiction in the public record that a deployment must plan around.

- **Protocol services have a published price.** Multi-protocol deployment
  requires a dedicated persistent configuration filesystem, conventionally
  named `.config_fs`, of 100 GB, without tiering or thin provisioning;
  additional protocols (NFS/SMB/S3) are allocated 14.9 GiB of RAM per
  server, and the protocol containers consume dedicated CPU cores
  alongside the frontend containers *[vendor-documented]*
  ([WEKA additional protocol containers](https://docs.weka.io/additional-protocols/additional-protocols-overview),
  page dated 2026-11-10, retrieved 2026-12-22;
  [WEKA plan hardware requirements](https://docs.weka.io/planning-and-installation/system-installation-on-bare-metal-servers/plan-hardware-requirements),
  page dated 2026-11-10, retrieved 2026-12-22). In cloud deployments,
  protocol services may not run on the backend instances; dedicated
  protocol gateway instances are required (additional protocol
  containers, above). Sizing must carry these costs explicitly (§08);
  the human door is not free, and pretending otherwise is how departmental
  deployments fail their first file-share load test.
- **Cross-protocol locking is not uniform.** WEKA documents that a file
  lock acquired by an SMB client is not honored by an NFS client, or
  vice versa, with data-corruption risk if different protocols write the
  same file simultaneously *[vendor-documented]* (additional protocol
  containers, above). The commons' promotion path (§03) must therefore
  treat simultaneous cross-protocol writes to one file as out of contract,
  whatever the namespace promises about addressing.
- ACL semantics differ between POSIX and SMB/Active Directory. The commons'
  governance layer is the authority; protocol ACLs are enforcement (§03).
- Each additional protocol is attack surface, answered by network
  segmentation: SMB/NFS on the office network, POSIX/RDMA confined to the
  inference fabric.
- **WEKA on AMD Instinct is WEKA-tested, not AMD-validated.** WEKA
  publishes client sizing guidance for Instinct MI300-series (MI300X,
  MI325X) and MI350-series (MI350X, MI355X) servers, and states in the
  same brief: "All results were measured by WEKA on AMD EPYC hosts
  without GPUs installed; these configurations are WEKA-tested, not
  AMD-validated" *[vendor-documented]*
  ([WEKA, Sizing WEKA Client Front-End Cores for AMD Instinct GPU Servers](https://www.weka.io/resources/technical-brief/sizing-weka-client-front-end-cores-for-amd-instinct-gpu-servers),
  page dated 2026-12-03, retrieved 2026-12-22). AMD has publicly
  validated its Pensando Pollara 400 AI NIC alongside NeuralMesh
  *[vendor-documented]*
  ([AMD, Accelerating Data Movement Between Storage and AI Compute](https://www.amd.com/en/blogs/by-author/accelerating-data-movement-between-storage-and-ai-compute-.html),
  page dated 2026-12-02, retrieved 2026-12-22) — a networking validation,
  credited as such, which does not validate Instinct GPUs against WEKA.
  This reference architecture proposes a validation programme (§11); it
  does not assert one exists.
- **WEKA is not an initial AMD Infinity Context backend.** AIC's initial
  named storage backends are VAST, Dell PowerScale, HPE, and NetApp via
  NFS-over-RDMA; WekaFS is named by AMD as "to follow," alongside
  object-over-RDMA, Lustre, and IBM GPFS *[vendor-documented]* [12]. So
  the Layer 4 mechanism this architecture builds on (§03) does not yet
  run on the worked example's data plane, in public material. WEKA as an
  AIC backend is a concrete first milestone of the validation programme
  (§11), not an existing fact. A reader who weights "AIC backend today"
  first should select one of the initially named backends, and this
  chapter's criteria say so openly.
- **No interim NFS-over-RDMA path exists in documented WEKA NFS.**
  WEKA serves NFS, and AIC's shipping backend is NFS-over-RDMA [12], but
  WEKA's documented NFS mount requires `proto=tcp`; no NFS-over-RDMA
  transport is documented in the public material reviewed
  *[vendor-documented negative, retrieved 2026-12-23]* [14]. The
  shipping AIC backend therefore cannot reach a WEKA namespace over
  RDMA before the WekaFS backend arrives, and this architecture does not
  design on an undocumented transport. WekaFS-as-AIC-backend (§11) is
  the path, not an interim NFS mount.

---

## 5. Alternatives, credited

**VAST Data** is one of the vendors AMD names as supporting AIC's initial
NFS-over-RDMA backend *[vendor-documented]* [12] — a named supporter of
the shipping path, and a genuine head start on the Layer 4 mechanism,
credited as such. (Public material reviewed does not establish the
stronger "launch partner" characterization, and this architecture does not use
it.) Dell PowerScale, HPE, and NetApp hold the same named-supporter
credit [12]; none is weighed in full here, because the criteria above,
not backend incumbency, drive this chapter — but a deployment that must
run AIC on a named backend today has four named options and WEKA is not
yet among them.

VAST's AMD KV-cache results are the strongest public numbers on that axis
and are credited here with their conditions. VAST reports a 9× speedup
in time to first token and 9.7× greater token throughput for large-scale
inference on an 800 Gbps network using NFS-over-RDMA at 120K-token
context; the testing was done in a VAST Data lab on an AMD MI355X node
with NFSv3 over RDMA and vLLM 0.22.1 with LMCache serving GPT-oss 120B,
and VAST's own post states that all performance claims are provided by
VAST and have been reviewed, but not independently verified, by AMD
*[vendor-documented]*
([VAST Data, Accelerating Inference with KV Cache, AMD Instinct, and VAST Data](https://www.vastdata.com/blog/beyond-hbm-limits-accelerating-inference-with-vast-amd),
2026-07-23, retrieved 2026-12-22). Those are lab conditions and a
baseline-relative multiplier, not a departmental sizing figure — but
they are evidence, on AMD silicon, of exactly the Layer 4 path the
worked example has yet to validate, and a reader weighting demonstrated
AMD KV offload first has a defensible selection in VAST today.

VAST also unifies these roles more completely than WEKA: DataStore
serves NFS/SMB/S3, InsightEngine provides real-time RAG, a KV-cache service
exists, and an agent runtime (AgentEngine) is on its roadmap
*[vendor-documented]* [5]. The trade-off for this architecture is that VAST
is a proprietary AI operating system whose own RAG and agent layers overlap
the commons itself. A reader who values turnkey completeness over partner
composability would reasonably select VAST; this architecture values
composability (criterion 3), and on that criterion a closed stack is a
liability, however capable. Its published cluster minimums are
conditional rather than single — §08 tabulates them beside the other
candidates'.

**DDN** divides the roles across two engines: EXAScaler, a Lustre-based
parallel filesystem with POSIX native and NFS/SMB/S3 as data services, for
training and checkpointing; Infinia, an object/KV engine with RAG and
KV-cache positioning, for inference *[vendor-documented]* [6][7]. DDN
markets the pair as united under DDN CORE, a single data fabric
*[vendor-documented]*
([DDN CORE launch](https://www.ddn.com/press-releases/ddn-launches-ddn-core-the-unified-data-engine-powering-the-ai-factory-era/),
retrieved 2026-12-22), and Infinia 2.4 adds a native POSIX client —
not a gateway — alongside S3, production-grade multi-tenancy, and
enterprise identity *[vendor-documented]* [7]. Both narrow the seam
this chapter originally charged DDN with, and are credited. The four
roles nevertheless still live across two engines with different
consistency and tenancy models, and human-facing protocols on the
parallel-filesystem side remain data-service exports rather than
first-class citizens. A commons built across that seam would feel the
friction daily, in exactly the promotion path (§03) this architecture
depends on. For AI-factory training scale — a non-goal here
(NG-01) — DDN's heritage is a strength this document does not contest,
and Infinia's published minimums (§08) are competitive at departmental
scale.

---

## 6. Conclusion, conditional

To our knowledge, WEKA is the only one of the three that is simultaneously
single-namespace multi-protocol, software-defined on open hardware, and not
competing with the layer above it — in its dedicated, multi-protocol
configuration. That conjunction — not breadth, where VAST leads, not
demonstrated AMD KV offload, where VAST also leads today, and not training
heritage, where DDN leads — is the enabling condition for a partner-built,
harness-neutral memory commons, against these criteria and subject to the
validation programme in §11. The fixed
AMD + WEKA core is unvalidated as a combination in public material —
WEKA-tested rather than AMD-validated on Instinct, WekaFS named "to
follow" as an AIC backend where VAST, Dell PowerScale, HPE, and NetApp
are named first [12], and WEKA NFS-over-RDMA an open vendor question;
this architecture
proposes that validation (§11), it does not presume its outcome, and its
completeness claims are conditional on it.
Weight the criteria differently and the selection changes; the criteria,
not the conclusion, are the transferable part.
