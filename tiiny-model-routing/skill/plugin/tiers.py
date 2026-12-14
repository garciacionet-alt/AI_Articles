"""Shared tables for the Tiiny model-routing skill.

One source of truth for the tier table, the shape signals, and the
special-model table (image generation, OCR, music). Pure data and pure
functions — no Hermes imports, no network calls, no device state — so the
delegation plugin and the standalone scripts can both use it.

**Why it is loaded by path and not by package name.** The Hermes plugin
loader executes a plugin's ``__init__.py`` through
``importlib.util.spec_from_file_location``, which does not establish package
semantics: a relative ``from .tiers import ...`` fails there. And the scripts
run outside Hermes entirely, where ``from agent...`` is not importable at all.
Loading the file by path works in both places, so the table never forks.

**The figures are the device's, read on 2026-11-01, re-verified 2026-11-03.** Every NPU share and
context window below was read from ``GET /api/v1/models/online_models`` and
checked against the live device. They go stale when TiinyOS updates the
Model Store; ``scripts/tiiny_ctl.py catalog --refresh`` says so out loud
rather than letting a stale number look authoritative.
"""

from __future__ import annotations

import os


def _env(name: str, default: str = "") -> str:
    """Read a Hermes config value: runtime accessor, environment, then .env.

    Hermes keeps these in ``~/.hermes/.env`` and resolves them through its
    own accessor — they are not in the process environment. Reading
    ``os.environ`` alone finds nothing, so every reader here falls through
    to the file.
    """
    value = ""
    try:
        from hermes_cli.config import get_env_value_prefer_dotenv

        value = get_env_value_prefer_dotenv(name) or ""
    except Exception:
        value = ""
    value = (value or os.environ.get(name, "") or "").strip()
    if value:
        return value
    try:
        with open(os.path.expanduser("~/.hermes/.env"), "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if line.startswith(name + "="):
                    return line.partition("=")[2].strip().strip('"').strip("'")
    except Exception:
        pass
    return default


#: The two appliances, each with its own address, bearer and provider block.
#:
#: Residency is read from the SAME box the request goes to. The two carry
#: the same catalogue but different resident sets, and the forwarder alias
#: ``openai.api.tiiny`` serves one box at a time — so a residency read
#: against it names a different device than the one that will answer, and
#: the router then picks a model the target cannot serve. The device
#: answers that with a 404, which Hermes treats as terminal and answers
#: from the paid provider instead. Address each box by its own IP.
BOXES: dict[str, dict[str, str]] = {
    "a": {
        "base_url": _env("TIINY_BASE_URL", "http://198.51.100.198/v1").rstrip("/"),
        "host": _env("TIINY_HOST", "http://198.51.100.198").rstrip("/"),
        "provider": "custom:tiiny",
        "key_env": "TIINY_API_KEY",
        "mesh_target": "tiiny-a",
        # INFERENCE goes through Uncommon Agency, not straight at the box.
        # A direct client is invisible to the estate: no ledger row, no
        # reservation check, no auto-load, and no recovery when the box
        # comes back from a reboot empty. The box's own address above is
        # still used for the things only the box can answer - the model
        # store catalogue, and the lifecycle calls that load and stop a
        # model.
        "infer_provider": "custom:tiinymesh",
    },
    "b": {
        "base_url": _env("TIINY_BASE_URL_2", "http://198.51.100.192/v1").rstrip("/"),
        "host": _env("TIINY_HOST_2", "http://198.51.100.192").rstrip("/"),
        "provider": "custom:tiiny2",
        "key_env": "TIINY_API_KEY_2",
        "mesh_target": "tiiny-b",
        "infer_provider": "custom:tiinymesh",
    },
}

#: The box used when the caller names none.
DEFAULT_BOX = "a"

#: The device's OpenAI-compatible endpoint. Local, on the LAN.
TIINY_BASE_URL = BOXES[DEFAULT_BOX]["base_url"]

#: The device's management host. Serves the Model Store catalogue.
TIINY_HOST = BOXES[DEFAULT_BOX]["host"]

#: Provider name as configured in ``providers:`` in config.yaml.
#: This is the INFERENCE provider, and it is Uncommon Agency - the whole
#: point of the router is that the work goes through the gateway, where it
#: is in the ledger and checked against the reservations.
TIINY_PROVIDER = BOXES[DEFAULT_BOX]["infer_provider"]

#: Task tier -> (model id, NPU share, context window).
#:
#: The NPU and context figures were read from the device's own catalogue
#: endpoint. They are not decoration: the NPU share is what decides whether a
#: model can stay resident alongside the others a batch needs, and the context
#: window is the ceiling on how much a child can hold at once.
#:
#: A tier can list more than one candidate. The first is the default; the rest
#: are the fallbacks in the order the device's own descriptions support.
TIER_CHOICES: dict[str, tuple[tuple[str, int, int], ...]] = {
    "research": (
        ("InternScience/Sage-A1.5-Turbo", 48, 262144),
        ("endless-frontier/BigBang-v1-Turbo", 54, 131072),
    ),
    "index": (
        ("openai/gpt-oss-20b", 27, 131072),
    ),
    "code": (
        # **Each box keeps its OWN best generalist, and the catalogue's
        # runnable tri-state decides which one a given box can serve.**
        #
        # tiiny-a holds Qwen4 and runs it (`runnable: true`); tiiny-b
        # holds Qwen3.6 and runs it (`runnable: true`), and its operating
        # system cannot run Qwen4 at all (`runnable: false`). So the
        # first candidate that the chosen box can actually serve is the
        # one the box already holds - no load, no eviction, no churn.
        #
        # This is why the list is not "the same model everywhere": the
        # two job classes overlap, so two agents can spread across the
        # boxes, and each box answers with the model it is holding.
        #
        # **This is not a policy about WHICH model to keep resident.**
        # That is an operator's choice, expressed per target in
        # `keep_resident` - and it belongs to the estate, not to the
        # product. The table's order is a routing order: which of the
        # models a box can already serve comes first. The table says
        # nothing about what an operator should keep loaded.
        ("Qwen/Qwen4-35B-A3B", 48, 262144),
        ("Qwen/Qwen3.6-35B-A3B", 47, 262144),
        ("deepreinforce-ai/Ornith-1.0-35B", 50, 131072),
        ("Qwen/Qwen3-Coder-30B-A3B-Instruct-Turbo", 55, 65536),
        ("Qwen/Qwen3-Coder-Next", 94, 131072),
    ),
    "browser": (
        ("Qwen/Qwen3.8-27B", 52, 262144),
    ),
    "draft": (
        ("Qwen/Qwen3.5-9B", 29, 131072),
    ),
    "general": (
        ("Qwen/Qwen4-35B-A3B", 48, 262144),
        ("Qwen/Qwen3.6-35B-A3B", 47, 262144),
    ),
}

#: Which model each tier resolves to — the first choice in its list.
TIER_MODEL: dict[str, str] = {
    tier: choices[0][0] for tier, choices in TIER_CHOICES.items()
}

#: The tier names a caller may pass explicitly.
VALID_TIERS = tuple(sorted(TIER_MODEL))

#: The generalist. Every tier falls back to it when nothing else is resident,
#: because the generalist is what the watchdog keeps resident.
GENERALIST = "Qwen/Qwen4-35B-A3B"

#: Shape signals. These are matched against the task goal, lowercased.
#:
#: Ordering matters: the first tier with a signal wins, so the specific
#: shapes are tested before the general ones.
SHAPE_SIGNALS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("research", (
        "research", "literature", "survey", "investigate", "find sources",
        "web search", "search the web", "literature review", "deep dive",
        "competitive analysis", "market analysis", "sweep the",
    )),
    ("index", (
        "index", "indexing", "inventory", "classify", "classify every",
        "categorize", "catalog", "catalogue", "list every file", "walk the",
        "enumerate", "manifest", "tag every", "bulk", "batch classify",
    )),
    ("browser", (
        "browser", "click through", "web ui", "web page", "fill in the form",
        "navigate the site", "screenshot the", "scrape the page", "automate the browser",
    )),
    ("code", (
        "code", "refactor", "implement", "write a function", "bug", "debug",
        "fix the", "compile", "unit test", "patch the", "repository", "repo",
        "module", "script that", "shell script", "migrate the schema",
    )),
    ("draft", (
        "draft", "summar", "rewrite", "rephrase", "bullet", "outline",
        "condense", "shorten", "proofread", "reword", "tl;dr", "summarise",
    )),
)

#: Models that do a job rather than hold a conversation. They are not
#: delegation targets — a child speaks chat completions, and these do not —
#: so they live in their own table, chosen by what the job IS rather than by
#: the shape of a goal.
#:
#: id -> (NPU share, kind, role, when to reach for it)
SPECIAL_MODELS: dict[str, tuple[int, str, str, str]] = {
    # --- image generation ---
    "Tongyi-MAI/Z-Image-Turbo": (
        26, "image", "default — photorealism and legible text",
        "One image model that handles most things well. Also the one that "
        "renders text accurately, so it is the pick for a logo, a title card "
        "or any image with words in it. ~9s at 512x512, ~55s at 1024x1024.",
    ),
    "HiDream-ai/HiDream-O1-Image-Dev": (
        30, "image", "maximum fidelity",
        "The subject IS the detail — fur, foliage, reflections, complex "
        "light. ~34s at 1024x1024, and it goes to 2048x2048. About 3x slower "
        "than the default, so it earns its keep only when detail is the point.",
    ),
    "TaoBaiBai2025/Z-Image-Turbo-Creating-Realistic": (
        26, "image", "realistic people",
        "The subject is a person and what matters is skin, hair and fabric. "
        "A LoRA on the Z-Image base, so it inherits its speed.",
    ),
    "YeiYeiArt/Z-Image-Turbo-CharacterDesignSheet": (
        26, "image", "character design sheet",
        "A character turnaround — several perspectives, facial expressions "
        "and a colour palette in ONE image. A LoRA on the Z-Image base.",
    ),
    "fal/FLUX.2-klein-4B-Background-Remove": (
        26, "image", "background removal — NOT a generator",
        "You already HAVE a photo and want the subject cut out for product "
        "photography or compositing. An adapter, so it runs in the same pass.",
    ),
    # --- documents ---
    "PaddlePaddle/PP-OCRv6-Medium": (
        1, "ocr", "text extraction from images",
        "Reading text out of a scanned page, a screenshot or a photo. 1% NPU, "
        "so it costs almost nothing to keep around.",
    ),
    "PaddlePaddle/PP-DocLayoutV3": (
        20, "ocr", "document layout analysis",
        "Where the blocks are on a page — tables, columns, figures. The "
        "companion to the OCR model, not a replacement for it.",
    ),
    # --- audio ---
    "tencent/SongGeneration-v2-large": (
        28, "music", "music generation",
        "A song from a description: vocals, structure, instrumentation.",
    ),
    "RoyalCities/Foundation-1": (
        5, "music", "short instrumental clips",
        "A quick instrumental bed — a sting, a loop, a background cue. 5% NPU.",
    ),
}

#: The default model per special kind, used when no cue matches.
SPECIAL_DEFAULTS: dict[str, str] = {
    "image": "Tongyi-MAI/Z-Image-Turbo",
    "ocr": "PaddlePaddle/PP-OCRv6-Medium",
    "music": "tencent/SongGeneration-v2-large",
}

#: Cue -> model. Ordered from most specific to least; the first kind whose
#: cue matches wins, so a request that says "photorealistic logo" gets the
#: text-accurate default rather than the high-fidelity model.
SPECIAL_CUES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("image", (
        "character sheet", "turnaround", "character design", "expression sheet",
    ), "YeiYeiArt/Z-Image-Turbo-CharacterDesignSheet"),
    ("image", (
        "cut out", "cutout", "remove the background", "background removal",
        "isolate the subject", "composite",
    ), "fal/FLUX.2-klein-4B-Background-Remove"),
    ("image", (
        "maximum fidelity", "highest fidelity", "ultra detailed", "fine detail",
        "complex lighting", "reflections", "foliage", "fur",
        "2048", "4k",
    ), "HiDream-ai/HiDream-O1-Image-Dev"),
    ("image", (
        "realistic person", "realistic people", "portrait of a man",
        "portrait of a woman", "realistic human", "skin texture",
    ), "TaoBaiBai2025/Z-Image-Turbo-Creating-Realistic"),
)

#: Sizes verified to work on this device. Anything else is a guess, and the
#: device's error is precise about why.
KNOWN_GOOD_SIZES: dict[str, tuple[str, ...]] = {
    "Tongyi-MAI/Z-Image-Turbo": ("1024x1024", "1280x768", "1152x768", "1024x768", "512x512"),
    "HiDream-ai/HiDream-O1-Image-Dev": ("1024x1024", "2048x2048", "1536x1024", "1024x1536"),
}


def detect_tier(goal: str) -> str:
    """Return the task tier for a goal, or ``general`` when unrecognised.

    The shape is read from the goal text because shape is what predicts which
    model does well. A goal that mentions "index the vault" is an indexing
    job; a goal that says "refactor these three modules" is a coding job.
    Matching on the *subject* is brittle in a different way: a research task
    about code matches code keywords and gets the coder.
    """
    text = (goal or "").lower()
    for tier, signals in SHAPE_SIGNALS:
        for signal in signals:
            if signal in text:
                return tier
    return "general"


def tier_cost(tier: str) -> tuple[int, int]:
    """Return the (NPU share, context window) of a tier's default model."""
    model, npu, ctx = TIER_CHOICES[tier][0]
    return npu, ctx


#: The NPU headroom a load must leave free. The same figure the capacity
#: floor uses: the NPU holds the weights AND the prompt and KV caches,
#: so two large models is a poor pairing.
HEADROOM = 20


def tier_failover(tier: str) -> tuple[str | None, str]:
    """The tier's failover model from the TABLE alone, and the reason.

    The table knows the candidates and their NPU shares; it does not
    know where anything lives. So this answers the question the table
    can answer: is there a candidate that could run BESIDE the default
    on one box?

    For the fleet's answer - a fallback on another box - use
    ``failover_for_box``, which needs the device's catalogue.
    """
    choices = TIER_CHOICES.get(tier)
    if not choices:
        return None, "Unknown tier '%s'." % tier
    if len(choices) == 1:
        return None, ("No failover model configured - '%s' is the only "
                      "candidate for this tier." % choices[0][0])
    default_model, default_npu, default_ctx = choices[0]
    for model, npu, ctx in choices[1:]:
        if default_npu + npu + HEADROOM <= 100:
            return model, ("'%s' can run beside '%s' (%d%% + %d%% + %d%% "
                           "headroom)."
                           % (model, default_model, default_npu, npu,
                              HEADROOM))
    other_model, other_npu = choices[1][0], choices[1][1]
    return None, ("No failover model available - '%s' (%d%%) and '%s' (%d%%) "
                  "cannot run on the same box (%d%% + %d%% = %d%%, and %d%% "
                  "headroom exceeds 100%%)."
                  % (default_model, default_npu, other_model, other_npu,
                     default_npu, other_npu, default_npu + other_npu,
                     HEADROOM))


def failover_for_box(tier: str, box: str,
                     boxes_of: dict[str, list[str]] | None = None,
                     resident: dict[str, set[str]] | None = None,
                     ) -> tuple[str | None, str]:
    """The tier's failover as the FLEET can actually provide it.

    ``boxes_of`` maps a model id to every box it is downloaded on.
    ``resident`` maps a box id to the models RUNNING on it.

    **A failover that cannot run is not a failover.** Two rules, in
    order:

    1. The fallback fits beside the default on one box - their NPU
       shares plus the headroom stay under 100.
    2. The fallback is on a box where the default is NOT resident, so
       the fleet covers the tier when the default's box is busy.

    If neither holds, the tier has one place to run, and the answer
    says so in the agreed words.

    **The context caveat is part of the answer.** A fallback whose
    context window is SMALLER than the default's does not cover the
    case where the default failed on its context limit - which is
    exactly how a delegated child died. So the reason says that too,
    rather than letting a failover name imply coverage it lacks.
    """
    choices = TIER_CHOICES.get(tier)
    if not choices:
        return None, "Unknown tier '%s'." % tier
    default_model, default_npu, default_ctx = choices[0]
    boxes_of = boxes_of or {}
    resident = resident or {}

    def _note(model: str, npu: int, ctx: int, where: str) -> str:
        """The reason, plus the context caveat when it applies."""
        text = "'%s' %s" % (model, where)
        if ctx < default_ctx:
            text += (" - note its context (%d) is SMALLER than '%s' (%d), so "
                     "it does not cover the default's limit"
                     % (ctx, default_model, default_ctx))
        return text

    for model, npu, ctx in choices[1:]:
        homes = boxes_of.get(model) or []
        if default_npu + npu + HEADROOM <= 100:
            if not boxes_of or homes:
                return model, _note(
                    model, npu, ctx,
                    "can run beside '%s' (%d%% + %d%% + %d%% headroom)."
                    % (default_model, default_npu, npu, HEADROOM))
        if homes:
            # Rule 2: a box with the fallback where the default is not
            # resident. The default may be resident on some other box;
            # that is what makes this a failover rather than a
            # duplicate.
            elsewhere = [
                b for b in homes
                if default_model not in (resident.get(b) or set())
            ]
            if elsewhere:
                return model, _note(
                    model, npu, ctx,
                    "%s, where '%s' is not resident" % (", ".join(elsewhere),
                                                        default_model))
    if len(choices) == 1:
        return None, ("No failover model configured - '%s' is the only "
                      "candidate for this tier." % default_model)
    other_model, other_npu = choices[1][0], choices[1][1]
    return None, ("No failover model available - '%s' (%d%%) and '%s' (%d%%) "
                  "cannot run on the same box (%d%% + %d%% = %d%%, and %d%% "
                  "headroom exceeds 100%%)."
                  % (default_model, default_npu, other_model, other_npu,
                     default_npu, other_npu, default_npu + other_npu,
                     HEADROOM))


def model_npu(model: str) -> int | None:
    """Return the NPU share of a model, from whichever table has it."""
    for choices in TIER_CHOICES.values():
        for name, npu, _ctx in choices:
            if name == model:
                return npu
    entry = SPECIAL_MODELS.get(model)
    if entry:
        return entry[0]
    return None


def model_context(model: str) -> int | None:
    """Return the context window of a model, from whichever table has it."""
    for choices in TIER_CHOICES.values():
        for name, _npu, ctx in choices:
            if name == model:
                return ctx
    return None


def pick_special_model(description: str, kind: str = "image") -> tuple[str, str]:
    """Choose a special model for a job description.

    Returns ``(model id, reason)``. The reason is what makes the choice
    arguable rather than magic: it names the cue that matched, or says the
    default was used because nothing more specific did.

    A cue only wins if its model is one this device can actually run. The
    candidate list is the table's entries for that kind; the *availability*
    check happens against the device's download state, which the caller
    supplies.
    """
    text = (description or "").lower()
    for cue_kind, cues, model in SPECIAL_CUES:
        if cue_kind != kind:
            continue
        for cue in cues:
            if cue in text:
                return model, f"matched '{cue}'"
    default = SPECIAL_DEFAULTS.get(kind)
    if default is None:
        raise KeyError(f"no default special model for kind {kind!r}")
    return default, "default — nothing more specific matched"


#: VISION, in three use cases - and the third is a different KIND of model
#: from the first two.
#:
#: From the author, 2026-12-12: "The router needs to understand three use cases
#: for Vision. First is vision integrated with chat - where a user may drop
#: a screenshot or a PDF into a chat. In that case, good enough is good
#: enough. Second are specialty use cases, like OCR or Object
#: identification. Third is language support. The second and third use
#: cases are best served by discrete models that get loaded for that
#: purpose. Vision integrated into Qwen 4 is mostly used for context in a
#: chat."
#:
#: So the router has to tell these apart, because the ANSWER is different:
#:
#:   case 1  vision_context    the chat model. No load, no swap - the chat
#:                             model is resident anyway, so its vision is
#:                             free. "Good enough is good enough."
#:   case 2  vision_specialty  a discrete image-to-text model, loaded for
#:                             the job and released afterwards.
#:   case 3  vision_language   a discrete model chosen for its language,
#:                             loaded for the job and released afterwards.
#:
#: The specialists below are the discrete models. They are NOT resident by
#: default: a specialist that sits in the pool holding memory it is not
#: using is the contention the residency rule is about. Load it for the
#: job, let it go when the job is done.
#:
#: NPU shares are the device's own numbers, read from
#: `GET /api/v1/models/online_models` on tiiny-a, 2026-12-12.
VISION_SPECIALISTS: dict[str, tuple[int, str, str, str]] = {
    # --- case 2: specialty use cases ---
    "PP-OCRv6-Small": (
        0, "ocr", "the cheap one - reading text out of an image",
        "Text extraction from a scan, a screenshot or a photo. It reports "
        "0% of the NPU, so it can sit alongside the chat model without "
        "contending for the pool at all - the easy case 2.",
    ),
    "PP-OCRv6-Medium": (
        1, "ocr", "the accurate one - reading text out of an image",
        "Same job as the small model, better on hard pages: dense tables, "
        "small type, unusual layouts. 1% of the NPU.",
    ),
    "MiniCPM-OCR-1.0": (
        4, "ocr", "a strong general OCR model",
        "For pages the PP models struggle with - handwriting, mixed scripts, "
        "photographed documents.",
    ),
    "GLM-OCR": (
        4, "ocr", "document understanding, not just text",
        "Reads the text AND the structure: tables, forms, key-value pairs.",
    ),
    "Unlimited-Ocr": (
        7, "ocr", "many languages in one model",
        "When the document's language is the hard part, not the text.",
    ),
    "Pp-Doc-Layout": (
        20, "ocr", "where the blocks are - layout analysis",
        "Tables, columns, figures, reading order. The companion to the OCR "
        "models, not a replacement: OCR gives you the words, this gives you "
        "the page.",
    ),
}

#: Case 3 - language support - is DECLARED, not guessed. The appliance's
#: catalogue says what a model IS, not what language it is good at, so the
#: mapping from a language to its model lives in the mesh config, under
#: "vision_language_models". The table here is the guidance for whoever
#: fills that in.
VISION_LANGUAGE_NOTE = (
    "Case 3 is declared in the mesh config, not inferred: the catalogue "
    "says what a model IS, not what language it is good at. Put the "
    "language and its model in \"vision_language_models\" and the router "
    "will load that model when a job asks for that language."
)
