# Vision: three use cases, and the router has to understand all three

**From the author, 2026-12-12.** This is the product's vision policy. It
supersedes any earlier idea of "vision" as one capability with one
preferred model.

> "The router needs to understand three use cases for Vision.
>
> **First** is vision integrated with chat — where a user may drop a
> screenshot or a PDF into a chat. In that case, **good enough is good
> enough**.
>
> **Second** are specialty use cases, like **OCR or Object identification**.
>
> **Third** is **language support**.
>
> The second and third use cases are best served by **discrete models that
> get loaded for that purpose**.
>
> **Vision integrated into Qwen 4 is mostly used for context in a chat.**"

---

## The three cases

| | capability | what it is | served by | load? |
|---|---|---|---|---|
| **1** | `vision_context` | a screenshot or a PDF dropped into a chat | the **chat model** — the one already resident | **no** |
| **2** | `vision_specialty` | OCR, object identification, document layout | a **discrete** image→text model | **yes, for the job** |
| **3** | `vision_language` | vision in a particular language or script | a **discrete** model chosen for that language | **yes, for the job** |

**Case 1 is not a separate model.** It is the chat model doing what a chat
model does, with an image attached. "Good enough is good enough" is the
requirement, and the requirement is met by the model already sitting on the
box — so the cost is **nothing**, and there is no swap.

**Cases 2 and 3 are specialists.** They are discrete models, loaded for the
purpose and released afterwards. That is what Uncommon Agency's
load-on-demand and lease machinery is for: the model is resident while the
job runs and gone when it is done, so the specialist never sits in the pool
holding memory it is not using.

## Why this is the right shape for the estate

The residency rule already says a Tiiny's NPU memory holds the **weights**
*and* the **prompt cache** *and* the **KV session cache** for everything
resident. Two large models sharing a box fight over that memory; a
specialist and a chat model do not have to, because **the specialist is
only resident while it is working.**

So the three cases are not three ways of spelling "vision". They are
**two different residency strategies**:

- **case 1 rides along** — the chat model is resident anyway, so its vision
  is free;
- **cases 2 and 3 take turns** — the specialist is loaded for the job,
  which is exactly the contention the load-on-demand machinery exists to
  manage.

## What is in the store today (read from tiiny-a, 2026-12-12)

**Case 1 — chat models with vision** (`Image-Text-to-Text`). Qwen4-35B-A3B
is **running** at 48% NPU. Also downloaded and resident-ready: Qwen3.6-35B
(47%), Inkling-2-Mini (41%), gemma-4-26B-A4B-it (37%), Qwen3.8-27B (52%),
Sage-A1.5-Turbo (48%), Ornith-1.5-35B-A3B-Turbo (49%), BigBang-v1-Turbo
(54%).

**Case 2 — discrete image→text models** (`Image-to-Text`):

| model | NPU | on disk |
|---|---|---|
| **PP-OCRv6-Small** | **0%** | **downloaded** |
| PP-OCRv6-Medium | 1% | — |
| MiniCPM-OCR-1.0 | 4% | — |
| GLM-OCR | 4% | — |
| Unlimited-Ocr | 7% | — |
| Pp-Doc-Layout | 20% | — (document layout: tables, columns, figures) |

**PP-OCRv6-Small is already on disk and reports 0% of the NPU.** A
specialist that costs nothing to keep resident is the easy case: it can
co-reside with the chat model without the contention the residency rule is
about.

**Case 3 — language specialists.** These are named in the config, not
guessed: the appliance's catalogue says what a model *is*, not what
language it is good at, and inferring a language from a model id is a
guess. The store has candidates — `Qwen3.8-27B-heretic-ara-Turbo` (Arabic),
`gemma-4-26B-A4B-it` (Italian), the Qwen and MiniCPM families (Chinese) —
and the config says which one is the answer for which language.

## The routing rules

1. **A chat request with an image** → the chat route. The resident chat
   model answers. No load, no swap, no second model.
2. **A request that wants OCR, object identification, or document layout** →
   the `vision_specialty` capability → a discrete image→text model, loaded
   for the job.
3. **A request that needs a particular language or script** → the
   `vision_language` capability → that language's model, loaded for the
   job.

**What this means for the evidence.** The model-comparison suite measured
vision on *synthetic* cases and **tied 16/16 twice** across Qwen4, Qwen3.6
and Inkling. That is consistent with this policy and does not contradict
it:

- for **case 1** the requirement is "good enough", and a tie between three
  models that are all good enough is a tie that does not matter;
- for **cases 2 and 3** the suite **did not measure them at all** — it
  compared chat models on synthetic images, not OCR models on documents and
  not language models on their scripts.

So the honest position is: **no vision-superiority claim**, and the reason
is no longer "untested" for case 1 — it is that the requirement for case 1
does not ask for superiority. Cases 2 and 3 are untested and are served by
models the suite never touched.

## Where this lives in the code

| | |
|---|---|
| the three cases, stated once | `mesh.py` → `VISION_USE_CASES` |
| case 1 and 2, derived from the device's own `type` | `mesh.py` → `_classify` |
| case 3, declared | the mesh config → `vision_language_models` |
| the specialists and when to reach for them | the router skill → `tiers.py` → `VISION_SPECIALISTS` |
