# 00 — Positioning and method

## 1. What kind of document this is

This is a **reference architecture with a worked selection example**, stating
a complete solution vision: five service layers, governance invariants,
identity and audit, an observability posture, and deployment sizing,
composed as one system. It is not a deployment report: the complete
solution described here has not been built as described, and nothing in
this document should be read as claiming otherwise. It is also not a product specification for any single
vendor's offering. Where a vendor's product appears, it appears as a worked
example chosen against stated criteria, in a layer the architecture defines
independently of that vendor.

The architecture is a fork of the Agent Memory Commons (AMC): related to and
building on that work, but separate. The AMC contributes three of the five
service layers — semantic memory, indexed memory tree, shared workspace —
and the operating experience behind them *[runs today]*. AMC-Enterprise
completes the vision around that ancestor: KV-cache sharing and inference
infrastructure inside the enterprise boundary, and the enterprise concerns
— identity, tenancy, audit, retention — that a workgroup deployment can
defer but the complete solution must specify. Departmental names a
deployment tier of the solution (§08), not the solution itself; the vision
is the whole system, deployable at workgroup, departmental, and enterprise
footprints without changing what it is.

---

## 2. Epistemic rules

**Three labels govern claims throughout:**

- *[runs today]* — the thing operates in the Agent Memory Commons. This is
  the evidence base.
- *[vendor-documented]* — the capability is claimed in a vendor's public
  material. Such claims are cited in [references.md](../references.md).
  Vendor-documented is not the same as verified.

Citation convention: each reference records the URL, the page's own date
where the page carries one, and our retrieval date. Vendor documentation
pages frequently carry no date; an undated vendor page is a weaker source
class, is flagged as such in the references, and should not be the sole
support for a claim that can move — product status, validation status, and
edition definitions are exactly the claims that move. The retrieval date
lets a later reader tell whether a claim was fresh when we made it.

> **Worth calling out:** vendor-documented is not the same as verified.
> Where public material contradicts itself, this document says so and
> plans against the conservative reading.
- *[proposed]* — the element is part of this reference architecture and is
  not known to exist as described. The conformance profile, the validation
  program, and the observability layer are proposed.

Claims that cannot be supported from public sources are not asserted.
Where public material is contradictory or silent, the text says so and
the item is recorded as an open question rather than resolved by prose.

---

## 3. Selection method

**Each layer is chosen by the same procedure:**

1. State the criteria, in priority order, before naming candidates.
2. Weigh candidates against the criteria, crediting competitors accurately —
   including where a competitor is stronger.
3. State the conclusion conditionally: against these criteria, this
   candidate fits, for these reasons. A reader who weights the criteria
   differently should reach a different selection, and the text names the
   weighting that would change the answer.

The weighting is part of the method, and it is stated once, up front, in
each selection chapter — not left for the reader to infer from how often a
candidate is named. The clearest case is Layer 1 (§06): agent attribution
is weighted first, above retrieval sophistication, and that weighting is
load-bearing. It, not any preference among products, is what selects the
worked example there; a reader who weights retrieval benchmarks or temporal
graph reasoning first should reach a different selection, and §06 says so.
Where a worked example is named frequently in this document, that frequency
is a consequence of the stated criteria and of the mechanisms the
conformance profile must specify — not advocacy. If the criteria are wrong,
the selections fall with them, which is as it should be.

This method is deliberate. A reference architecture that only argues for its
own selections teaches the reader nothing transferable. One that exposes its
criteria can be re-run by an integrator with different constraints — which is
the point, because this architecture is meant to be customized by the
integrators and resellers who deploy it. Customization is where their margin
lives; the swap points defined here are the customization surface.

---

## 4. Fixed core, swappable periphery

**In the worked example, two elements are fixed:** the AMD inference rack and
the WEKA data/memory plane. The architecture's completeness claims are made
against the criteria in §05, and subject to the validation programme in
§11 — they do not rest on the fixed core as though the combination were
already validated. It is not: the core is unvalidated as a combination in
public material, and that admission stays in the open wherever completeness
is asserted. Everything above the core is swappable by design: semantic
database, indexed memory tree, agent harness, embedding model, identity
provider.

Swappable does not mean unconstrained. The commons has governance invariants
— authenticated attribution, provenance, supersession rather than erasure,
access-control enforcement, and audit — and a substituted component must
meet a conformance profile (see
[11 — Validation plan](11-validation-plan.md)) or the substitution silently
downgrades the architecture. Defining that profile is, we believe, a
contribution in itself: swap points are commonly asserted and rarely
specified.

---

## 5. Relationship to AMD Infinity Context

AMD has announced **ROCm AMD Infinity Context (AIC)**, an open KV-cache
storage tier for distributed inference on Instinct accelerators
*[vendor-documented]* [12][13]. AIC is not a competitor to this
architecture, and this architecture is not an alternative to AIC. AIC is
the mechanism for service Layer 4 in the worked example: it moves computed
context fast and shares it across inference hosts. It does not govern
context — it has no attribution, provenance, supersession, access-control
model, memory tree, workspace, semantic memory, promotion path, or audit,
and does not claim to. Those are not gaps in AIC; they are outside its
layer. AMC-Enterprise is the more complete solution in which AIC is one
mechanism: the governed commons decides what context exists, who asserted
it, who may reuse it, when it is promoted to KV cache, and when cached KV
must be invalidated because its source claim was superseded or revoked
(REQ-GOV-08…10), while AIC moves that context at inference speed.

The positioning in one line: **AIC makes shared context fast;
AMC-Enterprise is the complete governed solution that makes shared context
trustworthy and reusable across agents, sessions, and departments.**
AMC-Enterprise is not part of an enterprise workgroup product, not an
add-on to AIC, and not an alternative to it; it is the more complete
vision, and AIC is a component that vision incorporates. Completeness here
is solution completeness — memory, workspace, governance, identity,
observability posture, sizing, and shared computed context as one system —
not a faster cache.

One status fact belongs up front, because it shapes §05 and §11: AIC's
initial named storage backends are VAST, Dell PowerScale, HPE, and NetApp
via NFS-over-RDMA; WekaFS is named as "to follow" *[vendor-documented]*
[12]. WEKA as an AIC backend is therefore a milestone of the validation
programme in §11, not an existing fact this document may presume.

---

## 6. Terminology: layers and tiers

Two axes, two words. **Service layers** are the five functions of §03 —
Layer 1 semantic memory, Layer 2 indexed memory tree, Layer 3 shared
workspace, Layer 4 KV-cache sharing, Layer 5 inference infrastructure.
**Deployment tiers** are the footprints of §08 — workgroup, departmental,
enterprise. "Tier" alone never means a service layer in this document;
"tiering" is reserved for storage and cache tiering (for example, tiering
cold corpus to object storage).

---

## 7. What this document does not do

- It does not describe the published AMC's current state beyond what is
  needed to cite it as ancestor.
- It does not survey alternatives exhaustively. One or two named alternatives
  per swappable layer, in a clause each.
- It does not solve observability. That gap is stated plainly in
  [10 — Observability](10-observability.md) and heads
  [12 — Open problems](12-open-problems.md).
- Enabling detail stays at architecture level: entities, interfaces,
  criteria, conformance. No implementation recipes.
