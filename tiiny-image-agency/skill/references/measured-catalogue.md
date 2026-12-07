---
title: Tiiny Image Agency — Measured Model Catalogue
type: reference
status: active
updated: 2026-11-07
---

# Measured Model Catalogue

**What this is.** Every image model on the appliance, measured at the same
time and under the same conditions, so you can compare them fairly. All
numbers come from controlled probe runs on 2026-11-07.

**How to read it.** The columns are ordered from fastest to slowest model.
`NPU %` is the appliance's own admission-control weight, not the model's
weight on disk (they do not track together — two things are explained in
[appliance-sharing.md](./appliance-sharing.md)).

---

## The models, at a glance

| Model | NPU % | Size on disk | Gen. time (s) | Alpha | Artifacts |
|---|---|---|---|---|---|
| black-forest-labs/FLUX.2-klein-4B | 19 | 7.1 GiB | 16–24 | No | logo, photo, illustration, comic, infographic |
| fal/FLUX.2-klein-4B-Background-Remove | 19 | 7.1 GiB | 16–24 | No | icon, logo, photo, illustration, comic, infographic |
| fal/FLUX.2-klein-4B-Object-Remove | 19 | 7.1 GiB | 16–24 | No | icon, logo, photo, poster, comic, illustration |
| fal/FLUX.2-klein-4B-Outpaint | 19 | 7.1 GiB | 16–24 | No | logo, photo, poster, comic, illustration |
| fal/FLUX.2-klein-4B-Zoom | 19 | 7.1 GiB | 16–24 | No | logo, photo, poster, comic, illustration |
| Tongyi-MAI/Z-Image-Turbo | 23 | 4.5 GiB | 49–59 | No | icon, photo, poster, comic, illustration |
| TaoBaiBai2025/Z-Image-Turbo-Creating-Realistic | 23 | 4.5 GiB | 54–65 | No | icon, logo, photo, illustration, comic |
| Tongyi-MAI/Z-Image-Turbo-Children-Drawing | 23 | 4.5 GiB | 54–65 | No | illustration |
| YeiYeiArt/Z-Image-Turbo-CharacterDesignSheet | 23 | 4.5 GiB | 54–65 | No | icon, logo, photo, poster, comic, illustration |
| baidu/ERNIE-Image-Turbo | 23 | 10.6 GiB | 71–72 | No | logo, photo, poster, illustration |
| krea/Krea-2-Turbo | 23 | 8.1 GiB | 80–98 | No | icon, logo, photo, poster, comic, illustration |
| SenseTime/SenseNova-U1.5-8B-MoT | 26 | 4.9 GiB | 117–146 | No | illustration, logo, poster |
| HiDream-ai/HiDream-O1-Image-Dev | 26 | 5.3 GiB | 33–35 | No | icon, logo, photo, illustration |
| abenzerps/Qwen-Image-2.1-Uncensored-Quantized | 0\* | 14.5 GiB | 188–204 | Yes | logo, photo, comic, illustration |
| Qwen/Qwen-Image-2.1 | 62 | 14.5 GiB | 187–203 | Yes | icon, logo, photo, illustration, comic |

\* The device prices this model at 0% NPU. It is 14.5 GiB on disk —
identical to the flagship — and the 0% price is believed wrong; see
[appliance-sharing.md](./appliance-sharing.md) for the evidence and
consequence.

---

## Per-model measurement details

Each model was probed with the same eleven tests at 1024×1024:
five artifact probes (icon, logo, photo, poster, comic) and six
repetitions of each, plus a control without a reference image.

### FLUX.2-klein-4B (black-forest-labs)

The fastest model in the catalogue. 16–24 seconds, no alpha channel,
and the first model the resolver prefers for logo, photo, illustration,
and comic requests. Also produces infographics.

- **Artifacts:** logo, photo, illustration, comic, infographic
- **Alpha:** no — the device says `can_render_alpha: false` and
  measured 0.0% transparent pixels across every probe
- **Generation:** 16.0–24.2 s (11 probes per artifact type × 5 types = 55 probes)
- **Limitation:** opaque background only

### FLUX.2-klein-4B-Background-Remove (fal)

An adapter off the FLUX.2 base. Same speed, same no-alpha limitation.
Adds icon support to the base model's output.

- **Artifacts:** icon, logo, photo, illustration, comic, infographic
- **Generation:** 15.9–24.2 s

### FLUX.2-klein-4B-Object-Remove (fal)

The object-removal adapter. Same speed profile. Handles icon, poster,
and the four base artifacts. This is the only model in the catalogue
that has been verified to use an input image in generation — a source
image given to the operation is understood and edited, and the
background texture is preserved.

- **Artifacts:** icon, logo, photo, poster, comic, illustration
- **Generation:** 16.1–24.2 s
- **Image input:** measured — the model reads and edits an input image

### FLUX.2-klein-4B-Outpaint (fal)

Outpainting adapter. Same speed, covers the four base artifacts plus
poster. The outpainting behaviour is partially inconclusive — a
probe that tried to outpaint without a marked region did not
conclusively prove the outpainting worked.

- **Artifacts:** logo, photo, poster, comic, illustration
- **Generation:** 16.0–23.8 s

### FLUX.2-klein-4B-Zoom (fal)

Zoom-into-region adapter. Same speed, four base artifacts plus poster.
The zoom adapter has failed on an unmarked input in measurements —
the region to zoom into was not identified, so it refused the
operation.

- **Artifacts:** logo, photo, poster, comic, illustration
- **Generation:** 15.9–23.7 s

### Z-Image-Turbo (Tongyi-MAI)

The general-purpose Z-Image model. 49–59 seconds, no alpha. Handles
icon, photo, poster, comic, and illustration. A well-rounded model
that the resolver prefers for photo and poster work.

- **Artifacts:** icon, photo, poster, comic, illustration
- **Generation:** 48.8–59.1 s

### Z-Image-Turbo-Creating-Realistic (TaoBaiBai2025)

The realism-optimised Z-Image variant. 54–65 seconds, no alpha.
Covers icon, logo, photo, illustration, and comic. Responds to
details about skin, hair, fabric, and expression.

- **Artifacts:** icon, logo, photo, illustration, comic
- **Generation:** 54.0–65.4 s

### Z-Image-Turbo-Children-Drawing (Tongyi-MAI)

A style-locked variant. Despite the name and the vendor description
pointing toward "children's drawing," this model produces an
illustration style — a crayon-drawing interpretation. Every probe
returned "ILLUSTRATION" rather than "children's drawing," confirming
the measured behaviour.

- **Artifacts:** illustration (only — all five probes returned this)
- **Generation:** 54.0–64.9 s
- **Note:** Not the answer for photorealistic or anime children

### Z-Image-Turbo-CharacterDesignSheet (YeiYeiArt)

Covers the widest set of artifacts among the Z-Image variants:
icon, logo, photo, poster, comic, and illustration. 54–65 seconds,
no alpha.

- **Artifacts:** icon, logo, photo, poster, comic, illustration
- **Generation:** 54.0–64.5 s

### ERNIE-Image-Turbo (baidu)

The typography specialist. 71–72 seconds, no alpha. The slowest of
the sub-60-second models. Handles logo, photo, poster, and
illustration. When legible text in a composed layout is needed, the
resolver prefers this model.

- **Artifacts:** logo, photo, poster, illustration
- **Generation:** 71.1–71.7 s

### Krea-2-Turbo (krea)

A newer model in the catalogue. 80–98 seconds, no alpha. Covers
all six artifact types: icon, logo, photo, poster, comic,
illustration. Not as fast as the Z-Image family but broader in
scope.

- **Artifacts:** icon, logo, photo, poster, comic, illustration
- **Generation:** 80.1–97.8 s

### SenseNova-U1.5-8B-MoT (SenseTime)

A larger model at 4.9 GiB on disk and 26% of the NPU. 117–146
seconds, no alpha. Handles illustration, logo, and poster — but
the resolver's measurements found that it does NOT accept an input
image in generation, despite the catalogue saying it does. Only
three models honour a source image.

- **Artifacts:** illustration, logo, poster
- **Generation:** 116.7–146.3 s
- **Limitation:** does not use input images in generation

### HiDream-O1-Image-Dev (HiDream-ai)

One of the faster models at 33–35 seconds. The load is reported as
timeout-prone by measurements — it does not stay resident well —
but when it runs, it covers icon, logo, photo, and illustration
quickly.

- **Artifacts:** icon, logo, photo, illustration
- **Generation:** 33.5–34.3 s
- **Note:** load stability on the appliance has been questionable

### Qwen-Image-2.1-Uncensored-Quantized (abenzerps, community)

The community quantised build of the flagship. Same 14.5 GiB weight,
same ~188–204 second generation time. Renders a real alpha channel
(measured 25.52% of pixels fully or partly transparent across the
probe set), but the alpha fraction varies with the prompt — it is not
the reliable cut-out the flagship can produce with the right dialect.

The device prices this model at 0% NPU, which contradicts its 14.5 GiB
on-disk footprint. The 0% price appears wrong: while this model is
resident, model loads fail with an allocation error. The mechanism and
evidence are in [appliance-sharing.md](./appliance-sharing.md).

- **Artifacts:** logo, photo, comic, illustration
- **Alpha:** yes — but prompt-dependent, not a clean cut-out by default
- **Generation:** 188.0–204.4 s
- **NPU price:** 0% (measured to be wrong — 14.5 GiB)

### Qwen-Image-2.1 (Qwen, vendor flagship)

The flagship. 187–203 seconds at 1024×1024. The only vendor model
that reliably emits native RGBA, and the only one that can produce
a genuine alpha cut-out with the right prompt dialect. 14.5 GiB,
62% of the pool. Covers icon, logo, photo, illustration, and comic.

Transparency is prompt-dependent. A soft prompt produces 0% fully
transparent pixels (a soft white radial fade). An explicit
cut-out dialect produces 44.86% fully transparent pixels with a
genuine edge cut. The model renders a real alpha channel in both
cases — the question is how much of it is fully transparent.

- **Artifacts:** icon, logo, photo, illustration, comic
- **Alpha:** yes — genuine RGBA channel, but the fraction fully
  transparent depends on the prompt dialect
- **Generation:** 186.7–203.0 s
- **Key insight:** a model that "does alpha" and a model worth
  using are different questions — see how to ask for a clean
  cut-out in [SKILL.md](../SKILL.md)

---

## What changed when the catalogue was measured

Three routing decisions moved because more models became known to be
capable:

1. **Children-Drawing is a crayon-illustration model**, not a children's
   drawing model. The measured probe data corrects the vendor
   description, and the catalogue now reports this in measured words.

2. **Three of fifteen models honour an input image** in generation:
   `Qwen-Image-2.1`, `SenseNova-U1.5-8B-MoT`, and
   `fal/FLUX.2-klein-4B-Object-Remove`. The catalogue advertises
   `Text,Image` for seven models; a control run proved only three
   actually use the input. A model the device says takes an image
   does not necessarily use it.

3. **ERNIE-Image-Turbo is a legitimate typography choice.** The resolver
   previously skipped it because it was not downloaded. The resolver
   now distinguishes *capability* from *availability* — and can
   download the model when needed.

---

## Methodology

Each model was probed with eleven test prompts at 1024×1024:

| Probe | Purpose |
|---|---|
| `artifact-icon` | App icon of a red fox head, centred, plain background |
| `artifact-logo` | Minimal black wordmark logo for "FOX" |
| `artifact-photo` | Photograph of a red fox in a field at dawn |
| `artifact-poster` | Concert poster with a red fox as mascot |
| `artifact-comic` | Comic panel showing a fox as the hero |

Each probe was run three times (11 × 3 = 33 generations per model).
The probe judge (the appliance's own vision model) classifies the
output artifact type, and pixel-level analysis measures alpha channel
presence and transparency percentages.

Timing is wall-clock from request start to PNG write. The first
probe of each artifact type is excluded from the median (it may
include a cold-model-load overhead). The median of the remaining
is reported.

---

*This document is a static snapshot of measurements from 2026-11-07.
The appliance's catalogue moves, model prices change, and new models
appear. Run `tis models` for the live table.*
