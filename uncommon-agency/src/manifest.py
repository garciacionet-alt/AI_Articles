"""Our curated Tiiny model manifest.

**What this is.** A dated, versioned statement of which models serve
which KIND of work, and in what order. It is the shared knowledge that
used to live only in one harness's plugin, moved here so that every
harness - Hermes, Goose, OpenClaw, OpenCode, and any agent reading the
shipped skill - gets the same set from the same place instead of
carrying its own copy.

**What this is NOT.** It is not an official Tiiny feed. It is our
curation, from the devices' own catalogues, on a stated date. It is
also not a routing decision: a manifest entry says a model is a
*candidate* for a class of work, and the live catalogue says whether
this particular appliance can serve it right now. Where they disagree,
**the live catalogue wins** - the manifest never overrides a device.

**The figures can go stale.** The NPU share and context window recorded
here were read from a device's catalogue on the source date. A device
that updates its Model Store changes them. So they are recorded as
*provenance*, not as authority: `manifest.py` marks them, the live
catalogue supplies the truth, and the doctor reports where they differ.

**Nothing estate-shaped is here.** No box names, no LAN addresses, no
device keys, no provider names, no residency policy. "Which model
should be resident" is an operator's choice, expressed per target in
`keep_resident` - it belongs to the estate, not to the product. This
module says what a model is *for*, and never what should be *loaded*.

**The categories are job classes, not tiers of quality.** A `research`
task is one that needs sources and synthesis; a `code` task is one that
needs to write and debug. Two models can serve the same class, and the
order inside a class is a preference - the first candidate that can
serve is the one that answers.

**User overrides win.** An operator can recategorise, reorder, disable
or add a model without editing package files, and those overrides beat
what ships here. The shipped manifest is the default, not the law.
"""

from __future__ import annotations

#: The manifest's own version. Bumped when the curation changes, so a
#: reader can tell whether the set they were given is the set they
#: expect.
MANIFEST_VERSION = "2026.12.13-2"

#: The date the curation was made, and where it was read from. This is
#: the provenance: our reading of device catalogues on that date.
MANIFEST_SOURCE_DATE = "2026-12-13"

#: The label a reader must see. This is OUR curation, not a vendor
#: feed, and the difference matters when a model behaves differently
#: than the vendor's page says.
MANIFEST_PROVENANCE = (
    "Uncommon Agency's curated Tiiny model manifest, read from device "
    "catalogues on %s. Not an official Tiiny feed. NPU and context "
    "figures are a snapshot and can go stale; live catalogue values "
    "win." % MANIFEST_SOURCE_DATE
)

#: Chat job classes -> ordered candidate model ids.
#:
#: The order is a PREFERENCE, not a ranking of quality. The live
#: catalogue decides which of them a given appliance can serve, and the
#: mesh walks the set in order.
#:
#: Model ids only. No target, no address, no residency.
CHAT_CATEGORIES: dict[str, tuple[str, ...]] = {
    "research": (
        "InternScience/Sage-A1.5-Turbo",
        "endless-frontier/BigBang-v1-Turbo",
    ),
    "index": (
        "openai/gpt-oss-20b",
        "Qwen/Qwen3.5-9B-Turbo",
    ),
    "code": (
        "Qwen/Qwen4-35B-A3B",
        "thinkingmachines/Inkling-2-Mini",
        "Qwen/Qwen3.6-35B-A3B",
        "ornith-ai/Ornith-1.5-35B-A3B-Turbo",
        "deepreinforce-ai/Ornith-1.0-35B",
        "Qwen/Qwen3-Coder-30B-A3B-Instruct-Turbo",
        "Qwen/Qwen3-Coder-30B-A3B-Instruct",
    ),
    "browser": (
        "Qwen/Qwen3.8-27B",
    ),
    "draft": (
        "Qwen/Qwen3.5-9B-Turbo",
        "Qwen/Qwen3.5-9B",
        "Qwen/Qwen3-8B",
        "Qwen/Qwen3-4B-Instruct-2507",
    ),
    "general": (
        "Qwen/Qwen4-35B-A3B",
        "thinkingmachines/Inkling-2-Mini",
        "Qwen/Qwen3.6-35B-A3B",
        "google/gemma-4-26B-A4B-it",
        "Qwen/Qwen3.8-27B",
    ),
    "vision": (
        "thinkingmachines/Inkling-2-Mini",
        "Qwen/Qwen4-35B-A3B",
        "Qwen/Qwen3.6-35B-A3B",
        "google/gemma-4-26B-A4B-it",
    ),
}

#: Complete downloadable-catalogue capability categories, audited
#: 2026-12-13 against the union of Tiiny catalogues (including models
#: not downloaded on any particular appliance). These account for
#: every downloadable model by the catalogue's own type. They are
#: descriptive, NOT chat intent classes: the resolver refuses to
#: turn any of them into a chat candidate set, so OCR, embedding,
#: audio, image, video, music, 3D, classification, and unmeasured
#: chat-capable models cannot leak into chat placement merely by
#: being listed. Curated job classes above remain the intent sets.
#: Apart from the previously curated image_gen leaders, capability
#: lists are alphabetical, not a quality ranking.
SPECIAL_CATEGORIES: dict[str, tuple[str, ...]] = {
    "vision_language": (
        "deepreinforce-ai/Ornith-1.0-35B",
        "endless-frontier/BigBang-v1-Turbo",
        "google/gemma-4-26B-A4B-it",
        "google/gemma-4-26B-A4B-it-Turbo",
        "google/gemma-4-31B-it",
        "huihui-ai/Huihui-Ornith-1.5-35B-A3B-abliterated-Turbo",
        "InternScience/Sage-A1.5-Turbo",
        "NousResearch/Arete-27B-Turbo",
        "orcarouter/Qwen4-35B-A3B-Uncensored",
        "ornith-ai/Ornith-1.5-35B-A3B-Turbo",
        "Qwen/Qwen-Image-2.1-PE-I2I",
        "Qwen/Qwen3.5-35B-A3B",
        "Qwen/Qwen3.5-9B",
        "Qwen/Qwen3.5-9B-Turbo",
        "Qwen/Qwen3.6-27B",
        "Qwen/Qwen3.6-27B-Turbo",
        "Qwen/Qwen3.6-35B-A3B",
        "Qwen/Qwen3.6-35B-A3B-Turbo",
        "Qwen/Qwen3.8-27B",
        "Qwen/Qwen4-35B-A3B",
        "RadixArk/DaisyRose-27B-Turbo",
        "thinkingmachines/Inkling-2-Mini",
        "trohrbaugh/Qwen3.8-27B-heretic-ara-Turbo",
    ),
    "text_generation": (
        "nvidia/Nemotron-3-Nano-30B-A3B",
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
        "Qwen/Qwen-Image-2.1-PE-T2I",
        "Qwen/Qwen3-30B-A3B-Instruct",
        "Qwen/Qwen3-30B-A3B-Thinking",
        "Qwen/Qwen3-4B-Instruct-2507",
        "Qwen/Qwen3-8B",
        "Qwen/Qwen3-Coder-30B-A3B-Instruct",
        "Qwen/Qwen3-Coder-30B-A3B-Instruct-Turbo",
        "Qwen/Qwen3-Coder-Next",
        "RecursiveSI/flint",
        "zai-org/GLM-4.7-Flash",
    ),
    "ocr": (
        "baidu/Unlimited-Ocr",
        "openbmb/MiniCPM-OCR-1.0",
        "PaddlePaddle/PP-DocLayoutV3",
        "PaddlePaddle/PP-OCRv6-Medium",
        "PaddlePaddle/PP-OCRv6-Small",
        "zai-org/GLM-OCR",
    ),
    "embedding": (
        "nvidia/Nemotron-3-Embed-1B-BF16",
        "nvidia/Nemotron-3-Embed-8b-Bf16",
        "Qwen/Qwen3-Embedding-0.6B",
        "Qwen/Qwen3-Embedding-4b",
        "Qwen/Qwen3-Embedding-8b",
        "Qwen/Qwen3-Vl-Embedding-2b",
        "Qwen/Qwen3-Vl-Embedding-8b",
        "tencent/R3-embedding-0.6b",
    ),
    "rerank": (
        "Qwen/Qwen3-Reranker-0.6B",
        "Qwen/Qwen3-Reranker-4b",
        "Qwen/Qwen3-Reranker-8b",
        "Qwen/Qwen3-Vl-Reranker-2b",
        "Qwen/Qwen3-Vl-Reranker-8b",
        "tencent/R3-rerank-0.6b",
    ),
    "classification": (
        "Cloudflare/clef",
        "Cloudflare/clef-flash",
        "PelaAI/KnowLine-35B-A3B-Gen1.5",
        "PelaAI/KnowLine-4B-Gen5.5",
        "vllm-sr/d3",
        "vllm-sr/d3-edge",
        "vllm-sr/d3-flash",
        "vllm-sr/d3-lite",
        "vllm-sr/d3-mini",
        "vllm-sr/d3-nano",
    ),
    "asr": (
        "FunAudioLLM/Fun-ASR-MLT-Nano",
        "FunAudioLLM/Fun-ASR-Nano",
        "nvidia/Parakeet-TDT-0.6B-V3",
        "openai/Whisper-large-v3-turbo",
        "OpenMOSS-Team/MOSS-Transcribe-Diarize",
        "Qwen/Qwen3-ASR-1.7B",
    ),
    "tts": (
        "FunAudioLLM/Fun-CosyVoice3-0.5B-2512",
        "hexgrad/Kokoro-82M",
        "k2-fsa/OmniVoice",
        "microsoft/VibeVoice-1.5B",
        "microsoft/VibeVoice-Realtime-0.5B",
        "openbmb/VoxCPM2",
        "OpenMOSS-Team/MOSS-TTS-Local-Transformer-v1.5",
        "OpenMOSS-Team/MOSS-TTS-Nano-100M",
        "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
        "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice",
        "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign",
        "Supertone/supertonic-3",
    ),
    "image_gen": (
        "Tongyi-MAI/Z-Image-Turbo",
        "HiDream-ai/HiDream-O1-Image-Dev",
        "TaoBaiBai2025/Z-Image-Turbo-Creating-Realistic",
        "YeiYeiArt/Z-Image-Turbo-CharacterDesignSheet",
        "abenzerps/Qwen-Image-2.1-Uncensored-Quantized",
        "baidu/ERNIE-Image-Turbo",
        "black-forest-labs/flux-3-image-klein",
        "black-forest-labs/FLUX.2-klein-4B",
        "fal/FLUX.2-klein-4B-Background-Remove",
        "fal/FLUX.2-klein-4B-Object-Remove",
        "fal/FLUX.2-klein-4B-Outpaint",
        "fal/FLUX.2-klein-4B-Zoom",
        "krea/Krea-2-Turbo",
        "OpenMOSS-Team/MOSS-Image-Base",
        "Qwen/Qwen-Image-2.1",
        "SenseTime/SenseNova-U1.5-8B-MoT",
        "Tongyi-MAI/Z-Image-Turbo-Children-Drawing",
        "Viggle/Qwen-Image-2.1-viggle-turbo",
    ),
    "video_gen": (
        "Lightricks/LTX-2.5-distilled",
        "lightx2v/MiniMax-H3-Turbo",
        "Pika-Labs/Pika-H3-Flex-Turbo",
    ),
    "music_gen": (
        "ACE-Step/AceStep-XL-Base",
        "ACE-Step/AceStep-XL-Turbo",
        "m-a-p/YuE2-3B",
        "RoyalCities/Foundation-1",
        "tencent/SongGeneration-v2-large",
    ),
    "three_d": (
        "microsoft/TRELLIS.2-4B",
        "speridlabs/idol",
        "Tencent/Hunyuan3d-2.1",
        "TencentARC/Pixal3D",
    ),
}

#: The classes a caller may ask about. A class the manifest does not
#: carry is not a class the mesh knows: the catalogue's live models
#: that no class claims are reported as `uncategorized`, never quietly
#: guessed into one.
KNOWN_CATEGORIES = tuple(sorted(CHAT_CATEGORIES))


def categories() -> dict[str, tuple[str, ...]]:
    """Every class and its ordered candidates, chat and special alike."""
    out = {name: tuple(models) for name, models in CHAT_CATEGORIES.items()}
    for name, models in SPECIAL_CATEGORIES.items():
        out[name] = tuple(models)
    return out


def models_for(category: str) -> tuple[str, ...]:
    """The ordered candidates for one class, or nothing."""
    return categories().get(category, ())


def category_of(model: str) -> str | None:
    """Which class a model belongs to, or None if no class claims it.

    A live model that no class claims is `uncategorized` - it is still
    offered, because the live catalogue is the authority on what a
    device can serve, but nothing is guessed on its behalf.
    """
    for name, models in categories().items():
        if model in models:
            return name
    return None


def uncategorized(live_models) -> tuple[str, ...]:
    """The live models that no class claims, in a stable order."""
    out = []
    for model in live_models or ():
        if model and category_of(model) is None and model not in out:
            out.append(model)
    return tuple(out)
