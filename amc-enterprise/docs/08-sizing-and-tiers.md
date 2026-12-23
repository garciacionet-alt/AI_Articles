# 08 — Sizing and deployment tiers

## 1. Size by workload, not headcount

**"Departmental" invites sizing by seats, and seats are the wrong unit.**
Twenty people with a fleet of agents each, long contexts, and a shared
corpus can generate more inference and memory traffic than two hundred
people using a chatbot occasionally. The sizing variables are
(REQ-SIZ-01):

- **Concurrent agent sessions** and their duty cycle.
- **Context length and KV-cache working set** — how much computed context
  must stay resident or near-resident to avoid redundant prefill
  (REQ-INF-02).
- **Corpus size and churn** — memory tree, workspace, and semantic-memory
  volume, and the rate at which they change.
- **Human file-share load** — SMB/NFS traffic from the department's people,
  including protocol-services overhead (§05 caveat).

A sizing exercise that starts from these variables can be re-run by an
integrator under local constraints; one that starts from headcount cannot.

Vendor minimums, tabulated below, are floors below which a configuration
is not offered at all. They are not sizing guidance: a cluster at its
minimum is a cluster whose every server is a large share of its
resources, with degraded-mode performance during rebuilds and rolling
upgrades following the resources in service *[vendor-documented]*
([WEKA prerequisites and compatibility](https://docs.weka.io/planning-and-installation/prerequisites-and-compatibility),
page dated 2026-12-22, retrieved 2026-12-22). The workload variables
above decide how far above the floor a deployment sits; §11 decides what
performance it may claim there.

---

## 2. Published minimums, in their own units

**The candidates' floors are stated in incommensurable units** — servers,
storage boxes, cloud instances, compute nodes — and a table that ranks
them by count alone would mislead. What can be compared is the shape of
each floor: what must exist before the first departmental workload runs.

> **Worth knowing before comparing counts:** a minimum is a floor, not a
> recommendation — and the units differ (servers, storage boxes, cloud
> instances, compute nodes). Compare the shape of each floor, not the
> number.

| Candidate / form | Published minimum | Conditions |
|---|---|---|
| WEKA NeuralMesh, dedicated, on-premises | 8 servers | New-cluster installation minimum *[vendor-documented]* |
| WEKA NeuralMesh, dedicated, cloud | 6 servers | Plus dedicated protocol gateway instances for NFS/SMB/S3; protocol services may not run on cloud backend instances *[vendor-documented]* |
| WEKA NeuralMesh Axon, converged | 32 servers | POSIX-only; fixed 16+4 protection with 2 hot spares *[vendor-documented]* |
| VAST, DBox-HA | 8 DBoxes | Classic (non-HA) clusters are stated to run on a single DBox *[vendor-documented]* |
| VAST, EBox | 11 units | Platform-introduction minimum *[vendor-documented]* |
| VAST on Cloud (VoC) | 8 instances | *[vendor-documented]* |
| VAST compute cluster | 3 CNodes | Per compute cluster, for HA *[vendor-documented]* |
| DDN Infinia, cloud | 7 instances | Production minimum on OCI and on GCP *[vendor-documented]* |
| DDN EXAScaler, on-premises | No rigid published minimum | Multiple instances (metadata + object storage servers) required *[vendor-documented]* |

Sources, all retrieved 2026-12-22: WEKA dedicated and cloud minimums and
the small-cluster caveat, [WEKA prerequisites and compatibility](https://docs.weka.io/planning-and-installation/prerequisites-and-compatibility)
(page dated 2026-12-22); WEKA cloud protocol gateways,
[WEKA additional protocol containers](https://docs.weka.io/additional-protocols/additional-protocols-overview)
(page dated 2026-11-10); Axon,
[WEKA NeuralMesh Axon overview](https://docs.weka.io/neuralmesh-axon/neuralmesh-axon-overview)
(page dated 2026-10-05); VAST DBox-HA, classic, and VoC,
[VAST AI Operating System white paper](https://www.vastdata.com/whitepaper)
(undated on page, site-stamped modified 2026-08-24 — a weaker source
class, §00); VAST EBox,
[VAST, Introducing the EBox](https://www.vastdata.com/blog/introducing-the-ebox)
(2024-12-16); VAST CNodes,
[VAST Cluster 5.5.1-SP2 release notes](https://docs.vastdata.com/docs-5-5/docs/vast-cluster-5-5-1-sp2-release-notes)
(page dated 2026-11-26); DDN Infinia,
[DDN Infinia OCI deployment guide](https://internal-docs.ddn.io/infinia/platforms/oracle-cloud-infrastructure)
and [DDN Infinia GCP deployment guide](https://internal-docs.ddn.io/infinia/platforms/google-cloud-platform)
(both v2.5.1, current as of December 2026); DDN EXAScaler,
[EXAScaler Cloud](https://wiki.whamcloud.com/display/PUB/EXAScaler+Cloud).

Three readings of the table matter for tier design:

1. **There is no small converged WEKA tier.** Axon's 32-server minimum,
   POSIX-only posture, and fixed protection scheme are fleet-scale
   properties; WEKA describes Axon as optimized for extremely
   large-scale GPU deployments *[vendor-documented]* (Axon overview,
   above). Any sizing story in which a workgroup converges storage onto
   its few inference hosts with Axon is contradicted by the vendor's own
   minimum, and this architecture does not propose it.
2. **VAST publishes conditional minimums, not one canonical minimum.**
   DBox-HA, EBox, VoC, and per-compute-cluster CNode floors answer
   different configuration questions, and the sources do not fully agree
   with each other: the white paper equates the eight-instance VoC
   minimum with the EBox minimum, while VAST's EBox introduction states
   an 11-unit minimum. This architecture reports both, uses 11 for EBox, and
   treats the discrepancy as unresolved vendor documentation rather
   than silently picking the smaller number.
3. **DDN's seven is a cloud floor.** The Infinia 7-instance production
   minimum is documented for OCI and GCP deployments; no equivalent
   rigid on-premises EXAScaler minimum is published. Quoting "DDN
   starts at seven" without the cloud condition would overstate what
   the sources support, in DDN's favour or against it depending on the
   reader's agenda — either way, inaccurately.

---

## 3. Deployment tiers

The same commons software and data model deploy at three footprints
(REQ-SIZ-02). Deployment tiers differ in where the data plane runs and how tenancy is
carved, not in governance semantics. The tiers below are re-cut around
the published minimums: the workgroup tier absorbs the Axon floor
instead of assuming it away.

### Workgroup deployment tier — dedicated minimum, or fleet-scale converged

The smallest footprint that runs the complete solution — all four data
plane roles on one multi-protocol namespace (§05) — is a dedicated
NeuralMesh cluster at its published floor: 8 servers on-premises, or 6
in cloud plus dedicated protocol gateway instances *[vendor-documented]*
(prerequisites and additional protocol containers, above). That is a
real floor, not a laptop: a workgroup commons is a small storage
cluster with protocol overhead carried explicitly — a 100 GB
`.config_fs` configuration filesystem without tiering or thin
provisioning, 14.9 GiB of RAM per server allocated to additional
protocols, and dedicated CPU cores for the protocol containers
*[vendor-documented]*
([WEKA additional protocol containers](https://docs.weka.io/additional-protocols/additional-protocols-overview),
page dated 2026-11-10, retrieved 2026-12-22;
[WEKA plan hardware requirements](https://docs.weka.io/planning-and-installation/system-installation-on-bare-metal-servers/plan-hardware-requirements),
page dated 2026-11-10, retrieved 2026-12-22).

The converged alternative exists only at fleet scale. Where an
organisation already operates 32 or more GPU servers, Axon pools their
NVMe with no separate storage cluster *[vendor-documented]* [3] (Axon
overview, above) — but Axon is POSIX-only, so it serves the inference
role and not, by itself, the human SMB/NFS/S3 doors the complete
solution requires. A workgroup that lands on Axon alone has bought a
KV-cache and corpus tier, not a commons; pairing it with protocol
services on the same namespace is a topology for §11 to validate, not a
tier this architecture asserts. Below 32 inference hosts, "converged" is
not an available answer in the worked example, and integrators should
not offer one.

### Departmental deployment tier — dedicated, tenanted, independently scaled

A dedicated multi-protocol NeuralMesh cluster, sized above its floor by
the workload variables, serves several workgroups. Tenancy is carved
with virtual multi-tenancy over VRDF — network-space isolation with
overlapping IP ranges — per-tenant hard throughput/IOPS limits,
filesystem preferred QoS, and capacity quotas *[vendor-documented]*
([WEKA native multi-tenancy management](https://docs.weka.io/operation-guide/weka-native-multi-tenancy-management),
page dated 2026-12-10, retrieved 2026-12-22;
[WEKA manage filesystems](https://docs.weka.io/weka-filesystems-and-object-stores/managing-filesystems/managing-filesystems-1),
page dated 2026-10-05, retrieved 2026-12-22). Tenant counts are planned
against the documented maximum of 256 tenants per cluster including the
root tenant, not the press release's claim of more than 1,000 logical
tenants; the contradiction is stated in §05 and stands. Two open items
condition this tier's bill of materials: network spaces require an
NVIDIA Mellanox NIC on every backend server — the documented design
assumption, with Pensando the open exception (§05), and WEKA's documented EPYC support
runs from 2nd-generation Rome through 5th-generation Turin, with
6th-generation "Venice" — the CPU in AMD's current rack designs — not
listed *[vendor-documented]* (prerequisites, above).
*[vendor-question: WEKA support for EPYC 6th-generation "Venice"
hosts, pending GA]* The AMD inference rack and the data plane
scale independently from here, which is the point of the tier: corpus
growth, KV working set, and file-share load no longer contend for the
inference hosts' cores and NVMe.

On the inference side, the closest thing AMD publishes to a
departmental-scale GPU rack is the enterprise configuration of the
Helion agentic AI rack: an open rackscale reference design whose
enterprise configuration mixes CPU and GPU blades in one air-cooled
rack, at up to 16 Instinct MI350P GPUs *[vendor-documented]*
([AMD Helion](https://www.amd.com/en/products/rackscale-solutions/helion.html),
undated, page updated 2026-11-10, retrieved 2026-12-22). AMD announced
Helion configurations as planned to be available in November 2026, with
first systems shipping in the fourth quarter of 2026
*[vendor-documented]*
([AMD Helion announcement](https://newsroom.amd.com/news/open-rack-blueprint-scale-agentic-ai/),
2026-10-12, retrieved 2026-12-22). Helion is a blueprint, not a bill of
materials: no published power envelope, cooling specification, or
departmental BOM was found in public material, and this architecture
does not invent one. AMD's Helios rack, at 72 GPUs, is a hyperscale and
sovereign design and is not a departmental tier, whatever its merits at
its own scale. The software floor for the tier is better defined than
the rack: AMD's ROCm 10.2 compatibility matrix lists validated vLLM
0.32 and SGLang 0.5.21 *[vendor-documented]*
([ROCm compatibility matrix](https://rocm.docs.amd.com/en/latest/compatibility/compatibility-matrix.html),
page dated 2026-08-27, retrieved 2026-12-22;
[ROCm 10.2 release notes](https://rocm.docs.amd.com/en/latest/about/release-notes.html),
page dated 2026-11-18, retrieved 2026-12-22). Two qualifications apply.
AMD-validated versions are AMD's claim, distinct from what the upstream
vLLM and SGLang projects ship on their own schedules; and AMD's own
SGLang support page still lists SGLang 0.5.15 against ROCm 10.0.0 as its
newest combination, lagging the matrix — an internal inconsistency the
integrator should resolve against the matrix and release notes, which
agree with each other, rather than the support page.

### Enterprise deployment tier — federated

Multiple departments, each with its own commons or subspace federation,
replication between sites, and tiering to object storage for cold corpus.
The object-tiering mechanics are partly documented: the XCL license
includes local Snap-To-Object for one local object-store repository, and
the DPO add-on license for XPS and XOS deployments includes tiering,
local and remote Snap-To-Object, and what WEKA terms "synchronous
snapshots" *[vendor-documented]*
([WEKA licensing overview](https://docs.weka.io/licensing/overview),
page dated 2026-10-05, retrieved 2026-12-22). That phrase means
incremental point-in-time snapshots, not synchronous replication: the
operational documentation describes scheduled point-in-time snapshots
uploaded by background tasks to local or remote object stores, usable to
recreate a filesystem on the same or another cluster — snapshot-based,
scheduled/background upload, not continuous replication
([WEKA Snap-To-Object](https://docs.weka.io/weka-filesystems-and-object-stores/snap-to-obj),
[WEKA snapshot policies](https://docs.weka.io/weka-filesystems-and-object-stores/snapshot-policies),
retrieved 2026-12-23). Neither is a cross-site replication guarantee for
a living namespace, and active-active WAN coherence remains undocumented,
stated as absence.
*[vendor-question: WEKA cross-site replication semantics for a
multi-protocol namespace — licensing documentation establishes
entitlements, not replication semantics]* Federation semantics — which claims replicate,
under whose authority — are an open problem (§12), not a solved feature of
this architecture.

---

## 4. Growth path

Land at the deployment tier the workload justifies; expand by adding nodes, hosts, or
departments without changing the data model or governance invariants
*[proposed]*. Within the dedicated form this is scale-out from the
8-server floor. The converged form is not a rung on the same ladder: a
deployment does not grow into Axon by adding a few hosts, it crosses a
32-server, POSIX-only threshold into a different topology, and whether
a namespace migrates between dedicated and Axon forms without a copy is
a §11 validation question, not an assumed property. Because the periphery is swappable (§03), growth can also mean substituting
a semantic database or memory tree that fits the larger scale, under the
conformance profile (§11) — a designed migration, not a re-platforming.

---

## 5. Limits of the sizing guidance

Beyond the published minimums and overheads above, no capacities or
performance figures are asserted here. Departmental sizing numbers must come from the
validation programme (§11) measured against the workload variables above, not
from extrapolating vendor headline figures — including the credited
VAST lab multipliers in §05, which are evidence about a Layer 4 path,
not a sizing table. No validated WEKA-plus-AMD departmental reference
configuration was found in the public material reviewed: Helion is the
closest AMD rack design and is a blueprint without a BOM, WEKA on
Instinct is WEKA-tested rather than AMD-validated (§05), and the
Venice-host and Pensando network-space questions above are open.
*[open by design: no public WEKA/AMD departmental-scale reference
configuration suitable for citation; §11 milestone]* Until §11 produces measured numbers, the honest sizing
statement for the complete solution is the floor table, the protocol
overheads, and the workload variables — stated conditionally, as the
completeness claim itself is (§00, §11).
