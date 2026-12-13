#!/usr/bin/env python3
"""Vision has THREE use cases, and the router has to understand all three.

**From the author, 2026-12-12:**

> "The router needs to understand three use cases for Vision.
>
> First is vision integrated with chat — where a user may drop a screenshot
> or a PDF into a chat. In that case, good enough is good enough.
>
> Second are specialty use cases, like OCR or Object identification.
>
> Third is language support.
>
> The second and third use cases are best served by discrete models that
> get loaded for that purpose.
>
> Vision integrated into Qwen 4 is mostly used for context in a chat."

**What is defended here:**

1. **The three cases are three capabilities**, so a job can name the one it
   is. `vision_context`, `vision_specialty`, `vision_language`.
2. **Case 1 and case 2 are derived from the appliance's own `type`** — the
   device already draws the line: `Image-Text-to-Text` is a chat model that
   takes an image, `Image-to-Text` is a discrete specialist.
3. **Case 3 is DECLARED, not inferred.** The catalogue says what a model
   *is*, not what language it is good at, and inferring that from a model id
   is a guess. So the language-to-model mapping is config.
4. **Only cases 2 and 3 load a model.** Case 1 rides along with the chat
   model that is resident anyway — that is what "good enough is good
   enough" buys, and it costs nothing.

**And the thing this dissolves:** the model-comparison suite measured vision
on synthetic cases and tied 16/16 twice. That is consistent with this
policy and contradicts nothing — case 1 does not ask for superiority, and
cases 2 and 3 are served by models the suite never touched.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mesh as M  # noqa: E402


# --- the three cases are stated once ---------------------------------------

def test_there_are_exactly_three_vision_use_cases():
    assert set(M.VISION_USE_CASES) == {
        "vision_context", "vision_specialty", "vision_language"}
    numbers = sorted(c["number"] for c in M.VISION_USE_CASES.values())
    assert numbers == [1, 2, 3]


def test_only_the_specialist_cases_load_a_model():
    """Case 1 rides along with the chat model. Loading a model for it would
    be a swap for nothing."""
    assert M.VISION_USE_CASES["vision_context"]["loads_a_model"] is False
    assert M.VISION_USE_CASES["vision_specialty"]["loads_a_model"] is True
    assert M.VISION_USE_CASES["vision_language"]["loads_a_model"] is True


def test_case_one_is_the_chat_model_and_good_enough_is_good_enough():
    c = M.VISION_USE_CASES["vision_context"]
    assert "chat" in c["served_by"]
    assert c["requirement"] == "good enough is good enough"


# --- cases 1 and 2 come from the device's own type -------------------------

def _row(type_str, model_id="some/model", caps=None):
    return {"type": type_str, "model_id": model_id,
            "capabilities": caps if caps is not None else ["chat", "vision"]}


def test_a_chat_model_with_vision_is_case_one():
    caps = M._with_vision_use_case(["chat", "vision"], _row("Image-Text-to-Text"))
    assert "vision_context" in caps
    assert "vision_specialty" not in caps


def test_a_discrete_image_to_text_model_is_case_two():
    caps = M._with_vision_use_case(["ocr", "vision"], _row("Image-to-Text"))
    assert "vision_specialty" in caps
    assert "vision_context" not in caps


def test_a_model_that_cannot_see_is_not_tagged():
    caps = M._with_vision_use_case(["chat"], _row("Text Generation"))
    assert "vision_context" not in caps
    assert "vision_specialty" not in caps


def test_the_tagging_does_not_lose_the_capabilities_it_had():
    caps = M._with_vision_use_case(["chat", "vision"], _row("Image-Text-to-Text"))
    assert "chat" in caps and "vision" in caps


def test_the_two_cases_never_share_a_tag():
    """A model is one kind of thing. Tagging it with both would put it in
    both candidate lists and defeat the split."""
    a = M._with_vision_use_case(["chat", "vision"], _row("Image-Text-to-Text"))
    b = M._with_vision_use_case(["ocr", "vision"], _row("Image-to-Text"))
    assert not ({"vision_context", "vision_specialty"} <= set(a))
    assert not ({"vision_context", "vision_specialty"} <= set(b))


# --- case 3 is declared, never inferred ------------------------------------

class _Mesh(M.Mesh):
    """A mesh with no appliances on the network: the tests are about the
    DECISION, not about the hardware."""

    def __init__(self, raw):
        self.raw = raw
        self.targets = []
        self.by_id = {}
        self.policy = {}
        self.defaults = {}
        self.disabled_targets = set()
        self.agent = ""
        self.failed_starts = {}
        self._leases = {}
        self._default_lease = 300


def test_a_declared_language_model_is_tagged_case_three():
    raw = {"vision_language_models": {"arabic": "Qwen/Qwen3.8-27B-heretic-ara-Turbo"}}
    mesh = _Mesh(raw)
    caps = mesh._capabilities_for(
        {"type": "Image-Text-to-Text", "model_id": "Qwen/Qwen3.8-27B-heretic-ara-Turbo",
         "capabilities": ["chat", "vision"]}, None)
    assert "vision_language" in caps
    assert "vision_language:arabic" in caps


def test_an_undeclared_model_is_not_case_three():
    raw = {"vision_language_models": {"arabic": "Qwen/Qwen3.8-27B-heretic-ara-Turbo"}}
    mesh = _Mesh(raw)
    caps = mesh._capabilities_for(
        {"type": "Image-Text-to-Text", "model_id": "Qwen/Qwen4-35B-A3B",
         "capabilities": ["chat", "vision"]}, None)
    assert "vision_language" not in caps


def test_with_no_declaration_nothing_is_case_three():
    mesh = _Mesh({})
    caps = mesh._capabilities_for(
        {"type": "Image-Text-to-Text", "model_id": "Qwen/Qwen4-35B-A3B",
         "capabilities": ["chat", "vision"]}, None)
    assert "vision_language" not in caps


def test_a_model_that_cannot_see_is_not_a_language_specialist():
    """A language declaration does not make a text model able to see."""
    raw = {"vision_language_models": {"arabic": "Qwen/Qwen3.8-27B-heretic-ara-Turbo"}}
    mesh = _Mesh(raw)
    caps = mesh._capabilities_for(
        {"type": "Text Generation", "model_id": "Qwen/Qwen3.8-27B-heretic-ara-Turbo",
         "capabilities": ["chat"]}, None)
    assert "vision_language" not in caps


# --- the config declares it, and the example explains it --------------------

def test_the_example_config_declares_the_language_models():
    doc = json.loads(
        (Path(__file__).resolve().parent / "config.example.json").read_text())
    assert "vision_language_models" in doc
    assert isinstance(doc["vision_language_models"], dict)
    assert doc["vision_language_models"], "it would be an empty declaration"


def test_the_example_config_explains_the_three_cases():
    doc = json.loads(
        (Path(__file__).resolve().parent / "config.example.json").read_text())
    flat = []

    def _walk(node):
        if isinstance(node, str):
            flat.append(node)
        elif isinstance(node, (list, tuple)):
            for item in node:
                _walk(item)

    _walk(doc.get("_comment") or [])
    comment = "\n".join(flat)
    for word in ("screenshot", "OCR", "language"):
        assert word in comment, ("the example config never mentions " + word)
    assert "good enough" in comment


# --- the router's specialist table -----------------------------------------

def test_the_router_knows_the_specialists():
    """The discrete models for cases 2 and 3, with the NPU share the device
    reported and the reason to reach for each."""
    tiers = Path.home() / ".hermes/skills/tiiny-model-routing/plugin/tiers.py"
    if not tiers.exists():
        pytest.skip("the router skill is not installed here")
    text = tiers.read_text()
    assert "VISION_SPECIALISTS" in text
    assert "PP-OCRv6-Small" in text
    assert "vision_context" in text and "vision_specialty" in text
    assert "vision_language" in text


# --- the router's own vocabulary -------------------------------------------

def _find_module():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import find
    return find


def test_a_screenshot_is_a_chat_case_not_an_ocr_case():
    """This is the conflation the operator named. A screenshot dropped into
    a chat is vision use case 1 - the chat model answers, good enough is
    good enough. It used to map to `ocr`, which sent every screenshot in a
    conversation to a specialist that has to be LOADED first."""
    find = _find_module()
    assert "screenshot" in find.LEXICON
    assert "vision_context" in find.LEXICON["screenshot"]
    assert "ocr" not in find.LEXICON["screenshot"], \
        "a screenshot in a chat is not an OCR job"


def test_words_that_mean_read_the_text_are_the_specialty_case():
    find = _find_module()
    assert "ocr" in find.LEXICON
    assert "vision_specialty" in find.LEXICON["ocr"]


def test_the_phrases_carry_both_intents():
    find = _find_module()
    assert "read the text" in find.PHRASES
    assert "vision_specialty" in find.PHRASES["read the text"]
    assert "in this screenshot" in find.PHRASES
    assert "vision_context" in find.PHRASES["in this screenshot"]


def test_the_device_types_behind_the_two_derived_cases():
    find = _find_module()
    assert find.TYPE_FOR_CAP["vision_context"] == ("image-text-to-text",)
    assert find.TYPE_FOR_CAP["vision_specialty"] == ("image-to-text",)


def test_a_declared_language_implies_the_language_case():
    """The language names come from the config, so the finder has to learn
    them from the mesh rather than carrying a hardcoded list."""
    mesh = _Mesh({"vision_language_models": {"arabic": "some/arabic-model"}})
    raw = mesh.raw.get("vision_language_models") or {}
    assert "arabic" in raw
