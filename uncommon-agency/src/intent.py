"""The versioned scheduling intent.

**What a pin is, and what a guess is.** A caller that names
`tiiny-a/Qwen/Qwen4-35B-A3B` means that box and that model: if it
cannot be served, the honest answer is a refusal. A router that picks a
box for a job class has made a *guess*, and the right answer when that
box is busy is the other box.

**Both arrive as the same string**, so the mesh cannot tell them apart
by the model id. The intent header is how a request says which it is:

```
X-UA-Intent: {"v":1, "class":"code",
               "candidates":[{"target":"tiiny-a","model":"Qwen/Qwen4-35B-A3B"},
                             {"target":"tiiny-b","model":"Qwen/Qwen3.6-35B-A3B"}],
               "min_context":32768}
```

**The rules the header carries:**

- `v` — the contract's version. An unknown version is **ignored**, so a
  newer caller cannot change the meaning of an older mesh.
- `class` — the JOB CLASS. The role, not the model. Two boxes serving
  the same class are interchangeable; the class is what says so.
- `candidates` — **the equivalence set**, in preference order. The mesh
  **never substitutes outside it**. The candidate list is the whole
  permission: the mesh does not add a target the caller did not name,
  and does not reach for one that is not there.
- `min_context` — a hard eligibility filter. A candidate whose model
  cannot hold this many tokens is not eligible, so a child that has
  outgrown one model is placed where it fits **or refused before it
  starts**, rather than dying mid-compression.

**A candidate may name a cloud target.** The set says where the work
may run, and the caller is the one who knows whether they have paid
for a cloud model. So `{"target": "openrouter", "model": "..."}` is a
legal candidate, and it may be the primary or the fallback — the
order in the list is the preference order, and the mesh walks it.

What the mesh will NOT do is *invent* a cloud candidate: an intent
request never falls back to the configured `policy.chat.secondary` on
its own, because the caller's set is the permission. A caller that
wants a cloud fallback says so by naming one, and then the consent is
the caller's act of naming it.

**Trust is not in this module.** The header is a claim; the mesh only
honours it from a credential whose verified identity holds the
`schedule` scope. An unauthorised header is ignored and the request is
treated as the hard pin it appears to be.
"""

import json

#: The header a scheduling intent arrives in.
INTENT_HEADER = "X-UA-Intent"

#: The body field a scheduling intent travels in when the client cannot
#: set a header. Hermes' custom-provider fields are a whitelist, and
#: `extra_headers` is not on it - `extra_body` is.
INTENT_BODY_FIELD = "ua_intent"

#: The contract version this build understands. An intent with any
#: other version is ignored rather than guessed at.
INTENT_VERSION = 1

#: The scope an identity must hold for its intent to be honoured.
#: Distinct from `reserve`, which is about HOLDING a box: this is
#: about PLACING a job.
INTENT_SCOPE = "schedule"


def parse_intent(raw):
    """Parse an `X-UA-Intent` header.

    Returns ``(intent, reason)``. On success `intent` is the parsed
    contract and `reason` is "". On failure `intent` is None and
    `reason` says why, in words fit for a log line.

    **A malformed header is not an error to report to the caller.**
    The caller did not ask for an intent; it sent a header the mesh
    cannot use. The request proceeds as the hard pin it appears to be.
    """
    if raw is None:
        return None, "no intent header"
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None, "the intent header is not valid UTF-8"
    if not isinstance(raw, str) or not raw.strip():
        return None, "the intent header is empty"

    try:
        doc = json.loads(raw)
    except (ValueError, TypeError):
        return None, "the intent header is not valid JSON"
    if not isinstance(doc, dict):
        return None, "the intent header is not a JSON object"

    version = doc.get("v")
    if version != INTENT_VERSION:
        return None, ("the intent version %r is not this build's version %r"
                      % (version, INTENT_VERSION))

    job_class = doc.get("class")
    if not isinstance(job_class, str) or not job_class.strip():
        return None, "the intent names no job class"

    raw_candidates = doc.get("candidates")
    if not isinstance(raw_candidates, list) or not raw_candidates:
        return None, "the intent carries no candidates"

    candidates = []
    for entry in raw_candidates:
        if not isinstance(entry, dict):
            return None, "a candidate is not an object"
        target = entry.get("target")
        model = entry.get("model")
        if not isinstance(target, str) or not target.strip():
            return None, "a candidate names no target"
        if not isinstance(model, str) or not model.strip():
            return None, "a candidate names no model"
        candidates.append({"target": target.strip(), "model": model.strip()})

    min_context = doc.get("min_context")
    if min_context is not None:
        if isinstance(min_context, bool) or not isinstance(min_context, int):
            return None, "min_context is not a whole number of tokens"
        if min_context < 0:
            return None, "min_context is negative"

    intent = {
        "v": INTENT_VERSION,
        "class": job_class.strip(),
        "candidates": candidates,
        "min_context": min_context,
    }
    return intent, ""


def order_candidates(candidates, resident):
    """The order to try the equivalence set in.

    **A resident model beats a load.** A candidate whose model is
    already running on its box answers without a load — and on this
    estate a load is a swap, which costs somebody else's cache.

    `resident` is a set of ``(target, model)`` pairs. The caller's
    order is kept within each group, so the preference is a tiebreak
    rather than an override.
    """
    resident = resident or set()

    def _key(entry):
        return 0 if (entry["target"], entry["model"]) in resident else 1

    return sorted(candidates, key=_key)


def candidate_pairs(intent):
    """The equivalence set as ``(target, model)`` pairs."""
    if not intent:
        return []
    return [(c["target"], c["model"]) for c in intent.get("candidates") or []]


def describes_intent(model, known_targets=()):
    """Is this model id target-qualified?

    **A pin is a box AND a model.** ``tiiny-a/Qwen/Qwen4-35B-A3B`` is
    a pin. ``Qwen/Qwen4-35B-A3B`` is not - it names a model, and the
    mesh chooses where it runs.

    **The separator is not the test.** A model id contains a slash of
    its own - ``Qwen/Qwen4-35B-A3B`` is one model, not a target and a
    model. What makes a request a pin is that its FIRST SEGMENT names
    a target the mesh knows, and something follows it.

    `known_targets` is the set of target ids. **An empty set means
    "nothing can be a pin"**, which is the safe answer: without the
    mesh's target list, a model id that happens to start with a
    target's name is not evidence of a pin.
    """
    if not model or not isinstance(model, str):
        return False
    head, sep, rest = model.partition("/")
    if not sep or not rest.strip():
        return False
    return bool(known_targets) and head.strip() in known_targets
