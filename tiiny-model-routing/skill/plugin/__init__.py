"""Tiiny routing delegation backend (``delegation.backend: tiiny-mesh-router``).

Routes each ``delegate_task`` subtask to the Tiiny model that suits its shape,
instead of sending every subtask to one pinned model.

Why a backend rather than a config value
----------------------------------------
``delegation.model`` pins ONE model for every child. That is the right default
when every subtask is the same kind of work. It is the wrong default when a
single delegation batch mixes a web-research sweep, a filesystem index, a
terminal code edit, and a browser-automation run: the cheap subtasks pay for
the expensive model's context, and the expensive subtask gets a model that is
not specialised for it.

A backend solves that at the routing layer. ``route_task`` is called once per
task with that task's goal and context, and returns the model, provider, and
request overrides for that subtask alone.

Routing is by task shape, not by keyword
-----------------------------------------
The route is chosen from the task's *shape* — what kind of work it is — because
shape is what predicts which model does well. A goal that mentions "index the
vault" is an indexing job; a goal that says "refactor these three modules" is
a coding job. Matching on keywords in the prompt is brittle in a different way:
a research task about code will match code keywords and get the coder.

The shape is read from the goal text, with the explicit ``tier`` parameter as
an override. When neither gives a confident answer, the task goes to the
generalist, which is the right default: it is the model that is good at
everything in the catalogue and mediocre at each, and being wrong about a
specialist is more expensive than being mediocre at a general task.

Thinking mode is a per-task parameter
--------------------------------------
The ``thinking`` parameter (``"auto" | "on" | "off"``) controls whether the
model reasons before it answers. Default is ``"auto"`` — the model's native
behaviour, untouched.

``"off"`` is for mechanical work: indexing, formatting, classification. A
reasoning model spends its budget on a trace before the answer, and on a small
budget that trace can eat the whole budget and return an empty response.

``"on"`` is for genuinely novel reasoning, where the model's work is worth
seeing.

What the request asks for and what the model does are not the same thing, and
the route reports the difference. Some models have a working on/off switch;
some have no switch and can only be moved between named reasoning levels;
some do not reason at all. So the router reads the gateway catalogue's capability
for the model it picked, applies the control that model actually honours, and
puts the **achieved** state in the route label — ``off`` when the switch
worked, ``off→low`` when the model could only be turned down to its cheapest
level, ``unsupported`` when the model does not reason, ``unknown`` when the
device would not say.

See ``thinking.py`` for how the capability is read and which control each
kind of model honours.

The router chooses; the lifecycle loads
---------------------------------------
**This plugin never loads, unloads, or otherwise mutates the device.** That is
not caution, it is a division of labour: the device's resident set is a
*shared, finite* resource, and a load is a swap that evicts whatever was
resident.

The loading half lives in ``scripts/tiiny_ctl.py``, which the manager agent
drives explicitly: plan the batch, take the cross-agent lock, load what the
batch needs, delegate, then release. Between those two calls the router and
the controller agree on one file — the **plan** (``~/.hermes/tiiny-plan.json``).

The plan is what makes the two halves agree. When the controller has loaded a
specialist for a batch, the plan records which model it assigned to which
goal, and this plugin routes that goal to that model. Without the plan the
router falls back to the residency-only rule below, which is safe but cannot
use a specialist that is not loaded yet.

When no plan is used, the gateway does the loading: the request goes
through Uncommon Agency, whose borrow loads a downloaded model and
refuses what will not run. This plugin never reads or starts an
appliance directly.

The catalogue is read from the gateway
---------------------------------------
Residency and the runnable tri-state come from Uncommon Agency's
``/mesh/catalogue``: ``true`` is running and proven, ``null`` is on
disk and never started (a candidate, not a capability), ``false`` is
unsupported, refused before, or not on the box. A proven model always
beats an unknown one, and a false or missing row is never picked; if
every candidate is false the route fails visibly. The label records
any substitution (``code→generalist``).
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote, urlencode

from agent.delegation_provider import DelegationProvider, DelegationRouteError

#: The shared tier table. Loaded by path — see the note in ``tiers.py`` for
#: why a relative import would break under the Hermes plugin loader.
_TIERS_PATH = Path(__file__).resolve().parent / "tiers.py"
_spec = importlib.util.spec_from_file_location("tiiny_router_tiers", _TIERS_PATH)
if _spec is None or _spec.loader is None:  # pragma: no cover - packaging error
    raise ImportError(f"could not load the tier table from {_TIERS_PATH}")
tiers = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tiers)

#: The reasoning-mode control. Also loaded by path, and deliberately free of
#: Hermes imports so the standalone checker can use it too.
_THINKING_PATH = Path(__file__).resolve().parent / "thinking.py"
_thinking_spec = importlib.util.spec_from_file_location("tiiny_router_thinking", _THINKING_PATH)
if _thinking_spec is None or _thinking_spec.loader is None:  # pragma: no cover
    raise ImportError(f"could not load the thinking control from {_THINKING_PATH}")
thinking = importlib.util.module_from_spec(_thinking_spec)
_thinking_spec.loader.exec_module(thinking)

TIER_CHOICES = tiers.TIER_CHOICES
TIER_MODEL = tiers.TIER_MODEL
VALID_TIERS = tiers.VALID_TIERS
GENERALIST = tiers.GENERALIST
SHAPE_SIGNALS = tiers.SHAPE_SIGNALS
BOXES = tiers.BOXES
detect_tier = tiers.detect_tier

#: The device's OpenAI-compatible endpoint. Local, on the LAN.
TIINY_BASE_URL = tiers.TIINY_BASE_URL

#: Provider name as configured in ``providers:`` in config.yaml.
TIINY_PROVIDER = tiers.TIINY_PROVIDER

#: The thinking modes a task may ask for.
THINKING_MODES = ("auto", "on", "off")

#: The default output floor for a task that asks a model to reason.
THINKING_MAX_TOKENS = thinking.THINKING_MAX_TOKENS

#: How long a residency lookup is reused, in seconds. The device's resident
#: set changes on a swap, not on a heartbeat, so a short cache is enough and
#: keeps the routing path cheap.
RESIDENCY_TTL = 30

#: Cached gateway catalogue, per box: (monotonic timestamp, model id -> row).
_catalogue_cache: dict[str, tuple[float, dict[str, dict]]] = {}

#: The plan the lifecycle controller writes. It lives in the BASE Hermes home
#: on purpose: every profile's manager agent must see the same plan, and the
#: base home is what they share.
PLAN_FILE = Path(
    os.environ.get("TIINY_PLAN_FILE", "~/.hermes/tiiny-plan.json")
).expanduser()

#: The controller module. Loaded by path (see ``tiers.py`` for why a
#: relative import would break under the Hermes plugin loader).
_CTL_SPEC = importlib.util.spec_from_file_location(
    "tiiny_controller",
    Path(__file__).resolve().parent.parent / "scripts" / "tiiny_ctl.py",
)
if _CTL_SPEC is None or _CTL_SPEC.loader is None:
    ctl = None
else:
    ctl = importlib.util.module_from_spec(_CTL_SPEC)
    try:
        _CTL_SPEC.loader.exec_module(ctl)
    except Exception:
        ctl = None


def catalogue_models(box: str = tiers.DEFAULT_BOX, refresh: bool = False) -> dict[str, dict] | None:
    """One box's catalogue rows from Uncommon Agency, keyed by model id.

    Every agent goes through Uncommon Agency: residency, the runnable
    tri-state and routing are the gateway's answers, and inference goes
    through the gateway too. This plugin does not read or start an
    appliance directly - the gateway's borrow loads a downloaded model
    when the request arrives, and refuses what will not run.

    ``None`` when the gateway cannot be read. That is not a licence to
    guess a model is runnable; the caller keeps the old generalist
    fallback and the gateway request then fails visibly if it is down.
    """
    now = time.monotonic()
    cached = _catalogue_cache.get(box)
    if not refresh and cached is not None and now - cached[0] < RESIDENCY_TTL:
        return cached[1]
    spec = tiers.BOXES.get(box) or tiers.BOXES[tiers.DEFAULT_BOX]
    target = spec.get("mesh_target") or box
    ok, payload = _mesh_get("/mesh/catalogue", timeout=15)
    if not ok or not isinstance(payload, Mapping):
        return None
    for entry in payload.get("targets") or []:
        if not isinstance(entry, Mapping) or entry.get("id") != target:
            continue
        rows = {row["model_id"]: dict(row) for row in entry.get("models") or []
                if isinstance(row, Mapping) and row.get("model_id")}
        _catalogue_cache[box] = (now, rows)
        return rows
    return None


def resident_models(box: str = tiers.DEFAULT_BOX, refresh: bool = False) -> frozenset[str] | None:
    """The models the gateway says are running (``runnable: true``) here."""
    rows = catalogue_models(box, refresh=refresh)
    if rows is None:
        return None
    return frozenset(mid for mid, row in rows.items() if row.get("runnable") is True)


def _normalise_goal(goal: str) -> str:
    """Collapse whitespace so a goal survives a copy-paste with different spacing."""
    return " ".join((goal or "").split())


def planned_models() -> dict[str, str]:
    """Return the plan's ``goal -> model`` assignments, or an empty mapping.

    The plan is written by ``scripts/tiiny_ctl.py plan`` and lives at
    ``~/.hermes/tiiny-plan.json``. A missing, unreadable or malformed plan is
    not an error: it simply means the lifecycle did not run, and the router
    falls back to the residency-only rule. Routing must never fail because a
    sidecar file is wrong.
    """
    try:
        payload = json.loads(PLAN_FILE.read_text())
    except Exception:
        return {}
    entries = payload.get("entries")
    if not isinstance(entries, list):
        return {}
    planned: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        goal = entry.get("goal")
        model = entry.get("model")
        if isinstance(goal, str) and isinstance(model, str) and goal and model:
            planned[_normalise_goal(goal)] = model
    return planned


def _intent_for_route(tier: str, chosen_box: str, chosen_model: str):
    """The scheduling intent for this job class.

    **The intent is a SET, not a winner.** The router picks a box as a
    preference; the set says every box that can serve this class with a
    model that box can PROVE it can run. The mesh places the work on
    whichever of them is free, and refuses rather than substituting a
    model outside the set.

    **A candidate is a box and a model that box can run.** The
    catalogue's runnable tri-state decides: `true` is proven, `null` is
    on disk and never started (the mesh loads it for the request, and
    the cache floor decides whether it fits), and **`false` is never a
    candidate** - the box cannot run it at all, and the set is a
    statement about where the work MAY run.

    The router's own choice is first. The mesh may reorder it - a
    resident model beats a load - and says so in the route when it does.
    """
    if not tier or not chosen_box:
        return None
    try:
        tier_models = [c[0] for c in tiers.TIER_CHOICES.get(tier, ())]
    except Exception:
        tier_models = []
    if chosen_model and chosen_model not in tier_models:
        tier_models = [chosen_model] + tier_models

    candidates = []
    seen = set()
    order = [chosen_box] + [b for b in BOXES if b != chosen_box]
    for box in order:
        mesh_target = (BOXES.get(box) or {}).get("mesh_target")
        if not mesh_target:
            continue
        rows = catalogue_models(box) or {}
        for model in tier_models:
            key = (mesh_target, model)
            if key in seen:
                continue
            row = rows.get(model)
            if row is None:
                continue
            if row.get("runnable") is False:
                continue
            seen.add(key)
            candidates.append({"target": mesh_target, "model": model})
    if not candidates:
        return None
    return {"v": 1, "class": tier, "candidates": candidates}


def _pick_box(tier: str) -> str:
    """Choose the box for a task that did not name one.

    An IDLE, unreserved box wins over a box that merely has the model
    resident. A Tiiny appliance serves one generation at a time, so a box
    already answering three requests does not get faster because it also
    happens to have the right model loaded - it gets a fourth caller queued
    behind three others, while a second, completely idle box sits unused.
    That was the actual bug: the previous version asked only "is this box
    reserved by somebody else, and does it hold the model" and never asked
    "is this box busy right now" - so every unpinned dispatch piled onto
    whichever box the mesh happens to keep warm, every single time, no
    matter how many callers were already queued there.

    The order of preference is:
      1. idle + the tier's model (or a sibling candidate) already resident
         - free to answer immediately, no load wait.
      2. idle, nothing suitable resident yet - still better than queueing
         behind a busy box; the caller pays a load, not a queue.
      3. busy but not reserved, with something resident - every box is
         doing real work, so residency is the only thing left to prefer.
      4. busy but not reserved, nothing resident - last resort among
         unreserved boxes.

    **A box with a live CLAIM is busy.** The claim is the mesh's own
    admission truth - a file, shared by every gateway process, taken
    the moment a request is admitted - while the appliance's occupant
    list is a proxy of what is running right now. The mesh reports both
    on /mesh/availability, and `busy` covers the claim, so a client
    that cannot see the claim will not pick that box.
      5. the default box, if every box is reserved by somebody else - the
         mesh will refuse with who holds it and for how long, which is an
         actionable answer instead of a silent hang.

    Two children dispatched at once will still often land on the same box
    if nothing is busy yet when the second one is picked (this function has
    no visibility into a sibling dispatch still being built in the same
    breath) - a caller running several children in one batch should keep
    naming a box per child for that reason, same as before. What this fixes
    is the case this function CAN see: it no longer ignores a box's live
    load that the mesh is already reporting.
    """
    candidates = [model for model, _npu, _ctx in TIER_CHOICES[tier]] + [GENERALIST]
    order = [tiers.DEFAULT_BOX] + [b for b in BOXES if b != tiers.DEFAULT_BOX]

    # A box another agent has reserved is not ours to use. Skipping it here
    # is what makes a reservation mean something: without it the router
    # would put a child on a box another agent is working on, and the two
    # would evict each other's models.
    me = agent_identity()
    availability = mesh_availability()
    reserved_elsewhere = set()
    busy = set()
    for device, row in availability.items():
        if not isinstance(row, Mapping):
            continue
        # The mesh names a box "tiiny-a"; the router calls it "a".
        # BOXES carries the mapping, so the comparison is by mesh target.
        box_names = [b for b, spec in BOXES.items() if spec.get("mesh_target") == device]
        if not box_names:
            box_names = [device]
        if row.get("reserved_by") and row.get("reserved_by") != me:
            reserved_elsewhere.update(box_names)
        if row.get("busy") or (row.get("active_requests") or 0) > 0:
            busy.update(box_names)

    usable = [box for box in order if box not in reserved_elsewhere]
    if not usable:
        # Every box is reserved by somebody else. The mesh will refuse the
        # request with a message that says who holds it and for how long,
        # so the caller gets an actionable answer instead of a silent hang.
        return tiers.DEFAULT_BOX

    def best_state(box: str):
        """True if a candidate is proven here, None if one is only
        unknown, False if every candidate is false or missing. A
        catalogue that cannot be read is unknown, not a refusal."""
        rows = catalogue_models(box)
        if rows is None:
            return None
        states = [rows[model].get("runnable") for model in candidates if model in rows]
        if any(state is True for state in states):
            return True
        if any(state is None for state in states):
            return None
        return False

    # A box where every candidate is false is not eligible at all, idle
    # or not: picking it can only produce a refusal the catalogue
    # already published. If no box is eligible, keep the usable order so
    # choose_model raises the visible error naming the box.
    states = {box: best_state(box) for box in usable}
    eligible = [box for box in usable if states[box] is not False] or usable
    idle = [box for box in eligible if box not in busy]
    busy_usable = [box for box in eligible if box in busy]

    for group in (idle, busy_usable):
        for box in group:
            if states[box] is True:
                return box
        if group:
            return group[0]
    return eligible[0]


def _tier_failover(tier: str, box: str) -> tuple[str | None, str]:
    """The tier's failover model, and the reason when there is none.

    **The fleet is part of the answer.** Two candidates that cannot
    share one box are still a failover if they live on different
    boxes - that is the code tier's shape, and it is the shape that
    survives a busy box. So every box's catalogue is consulted for
    where each candidate lives.

    **A model can live on more than one box.** Qwen4 is on both, and
    Qwen3.6 is on both, so "the fallback is somewhere else" needs the
    full set of boxes per model, not the first one found.

    **When the catalogue cannot be read, the honest answer is the
    local one**: no failover is claimed rather than a hopeful one. The
    gateway being down is already a visible failure; adding a
    confident "it has a failover" to that would be worse.
    """
    boxes_of: dict[str, list[str]] = {}
    resident: dict[str, set[str]] = {}
    for candidate_box in tiers.BOXES:
        rows = catalogue_models(candidate_box)
        if not rows:
            continue
        for model_id, row in rows.items():
            # A model that is only on disk (never started) is still
            # somewhere: the gateway can load it, and the capacity
            # floor is what says whether it may.
            if row.get("runnable") is not False:
                boxes_of.setdefault(model_id, []).append(candidate_box)
            # Residency is what makes a box's OTHER models available
            # as a failover: a fallback on a box where the default is
            # not running is a real second place to go.
            if row.get("status") == "running":
                resident.setdefault(candidate_box, set()).add(model_id)
    if not boxes_of:
        return tiers.tier_failover(tier)
    return tiers.failover_for_box(tier, box, boxes_of=boxes_of,
                                  resident=resident)


def choose_model(tier: str, goal: str = "", box: str = tiers.DEFAULT_BOX) -> tuple[str, str]:
    """Pick the model for a task and say how it was picked.

    The gateway catalogue's runnable tri-state decides: a proven model
    (``true``) always beats an unknown one (``null`` - on disk, never
    started), and a ``false`` or missing row is never picked. Within a
    state the order is the plan's assignment, the tier's choices in
    order, then the generalist. The gateway loads a downloaded unknown
    when the request arrives; this plugin starts nothing itself.

    If every candidate is false or missing, that is a visible routing
    error, not a silent hop to another provider.
    """
    choices = TIER_CHOICES[tier]
    default_model = choices[0][0]
    rows = catalogue_models(box)
    if rows is None:
        # The gateway could not be read, so no model is known false.
        # Keep the old safest ask; the gateway request fails visibly
        # if the gateway is really down.
        return GENERALIST, f"{tier}->generalist"
    planned = planned_models().get(_normalise_goal(goal)) if goal else None
    ordered = ([planned] if planned else []) + [m for m, _n, _c in choices] + [GENERALIST]
    ordered = list(dict.fromkeys(ordered))
    for wanted in (True, None):
        for model in ordered:
            row = rows.get(model)
            if row is None or row.get("runnable") is not wanted:
                continue
            if model == default_model:
                return model, tier
            if model == GENERALIST:
                return model, f"{tier}→generalist"
            return model, f"{tier}→{model.split('/')[-1]}"
    raise DelegationRouteError(
        f"No {tier} model can run on {box}: every candidate is "
        "runnable: false or missing from the Uncommon Agency catalogue "
        f"({', '.join(ordered)}). Name another box, or download a "
        "candidate on this one."
    )


def merge_request_overrides(
    base: Mapping[str, Any] | None,
    additions: Mapping[str, Any],
) -> dict[str, Any]:
    """Merge new request overrides over the ones the route already carries.

    ``extra_body`` is merged one level deep, the way Hermes merges the
    delegation section's own overrides over the provider's. Everything else is
    replaced wholesale, because ``reasoning_effort`` and ``max_tokens`` are
    single values and a half-applied one is worse than either.

    The base matters: the delegation section may already carry an
    ``extra_body`` of its own, and dropping it would silently change the
    request for every other key in it.
    """
    merged: dict[str, Any] = dict(base or {})
    base_extra = merged.get("extra_body")
    base_extra = dict(base_extra) if isinstance(base_extra, Mapping) else {}

    extra = additions.get("extra_body")
    extra = dict(extra) if isinstance(extra, Mapping) else {}

    if base_extra and extra:
        for key, value in extra.items():
            if isinstance(value, Mapping) and isinstance(base_extra.get(key), Mapping):
                nested = dict(base_extra[key])
                nested.update(value)
                base_extra[key] = nested
            else:
                base_extra[key] = value
        extra = base_extra
    elif base_extra:
        extra = base_extra

    for key, value in additions.items():
        if key != "extra_body":
            merged[key] = value
    merged["extra_body"] = extra
    return merged


class TiinyRouterDelegationProvider(DelegationProvider):
    """Route each subtask to the Tiiny model that fits its shape."""

    @property
    def name(self) -> str:
        return "tiiny-mesh-router"

    @property
    def display_name(self) -> str:
        return "TiinyMeshRouter"

    @property
    def summary(self) -> str:
        return ("Route each subtask to the Tiiny model that matches its shape: "
                "research, index, code, browser, draft, general.")

    def task_parameters(self, config: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
        return {
            "tier": {
                "type": "string",
                "enum": list(VALID_TIERS),
                "description": (
                    "Force a routing tier for this task instead of inferring it from the goal. "
                    "Use when the goal understates the work: a task that says 'read these logs' "
                    "but means 'summarise what went wrong' is a 'draft' task, not a 'general' one."
                ),
            },
            "box": {
                "type": "string",
                "enum": list(BOXES),
                "description": (
                    "Pin the task to one Tiiny appliance: 'a' (198.51.100.198) or 'b' "
                    "(198.51.100.192). Each box serves one generation-heavy stream at a time, "
                    "so two children on the SAME box starve each other and the failure is a "
                    "hang, not an error. Use one box per child and you get two streams in "
                    "parallel. Omit it and the task goes to the box that already holds the model."
                ),
            },
            "thinking": {
                "type": "string",
                "enum": list(THINKING_MODES),
                "description": (
                    "Reasoning mode for this task. 'auto' (default) leaves the model's native "
                    "behaviour alone. 'off' turns reasoning off for mechanical work - indexing, "
                    "formatting, classification - so the token budget is spent on the answer "
                    "rather than on a trace nobody asked for. 'on' turns reasoning on for novel "
                    "problems where the model's work is worth seeing. Where a model has no "
                    "on/off switch, 'off' means its cheapest reasoning level rather than a "
                    "refusal, and the route label reports what was actually achieved."
                ),
            },
        }

    def description(self, config: Mapping[str, Any]) -> str:
        return (
            "Set 'tier' on a task to force a model: " + ", ".join(VALID_TIERS) + ". "
            "When tier is omitted the model is inferred from the task's shape, so name the "
            "work honestly ('index every file under X') and the cheap specialist gets it. "
            "Set 'box' to pin a task to one appliance ('a' or 'b') — one child per box, "
            "or the boxes starve each other. "
            "Set 'thinking' to 'off', 'on', or 'auto' (default) to control reasoning per task: "
            "'off' for mechanical work, 'on' for novel reasoning. The route label reports the "
            "state the model actually reached, which is not always the one that was asked for."
        )

    def delegation_provider_override(self) -> tuple[str, str]:
        """The provider and model the delegation should use, if overridden.

        **Empty means the Tiiny mesh, which is the default.** the author asked
        for MiniMax M3.1 for the subagents for a few hours, so the
        choice has to live somewhere that can be undone by removing two
        lines from a file - not by editing code.

        Read through `get_env_value_prefer_dotenv`, so a value in
        `~/.hermes/.env` takes effect without restarting the gateway.

        Returns ``(provider, model)``, both empty when there is no
        override.
        """
        provider = ""
        model = ""
        try:
            from hermes_cli.config import get_env_value_prefer_dotenv

            provider = (get_env_value_prefer_dotenv("TIINY_DELEGATION_PROVIDER") or "").strip()
            model = (get_env_value_prefer_dotenv("TIINY_DELEGATION_MODEL") or "").strip()
        except Exception:
            provider = provider or (os.environ.get("TIINY_DELEGATION_PROVIDER") or "").strip()
            model = model or (os.environ.get("TIINY_DELEGATION_MODEL") or "").strip()
        return provider, model

    def route_task(self, task: Mapping[str, Any], config: Mapping[str, Any]) -> dict[str, Any]:
        # **An overridden provider short-circuits the Tiiny routing.**
        #
        # The whole router exists to place a job on a Tiiny. When the
        # delegation is pointed elsewhere - MiniMax, for a few hours -
        # there is no box to pick, no model to choose, and no intent to
        # send: the intent's candidates are Tiiny boxes and their
        # models, and a route that is not going to a Tiiny must not
        # carry them.
        _ov_provider, _ov_model = self.delegation_provider_override()
        if _ov_provider:
            route = {k: v for k, v in config.items() if k != "service_tier"}
            route["provider"] = _ov_provider
            # **Clear the base_url and the key.** A route with a
            # base_url and no key is a DIRECT endpoint, and a direct
            # endpoint with no key inherits the parent's bearer - so the
            # provider would answer 401 and the child would fall back
            # to the paid provider, invisibly. An empty base_url puts
            # the route on the runtime provider system, which resolves
            # the provider block's own key_env.
            route["base_url"] = ""
            route.pop("api_key", None)
            route["model"] = _ov_model or route.get("model") or ""
            route["label"] = "delegation override: %s" % _ov_provider
            return route

        goal = str(task.get("goal") or "")
        forced = task.get("tier")
        requested_thinking = str(task.get("thinking") or "auto").strip().lower()

        if requested_thinking not in THINKING_MODES:
            raise DelegationRouteError(
                f"Unknown thinking mode {requested_thinking!r}. "
                f"Valid modes are: {', '.join(THINKING_MODES)}."
            )

        if forced:
            tier = str(forced)
            if tier not in TIER_MODEL:
                raise DelegationRouteError(
                    f"Unknown tier {tier!r}. Valid tiers are: {', '.join(VALID_TIERS)}."
                )
        else:
            tier = detect_tier(goal)

        requested_box = str(task.get("box") or "").strip().lower()
        if requested_box and requested_box not in BOXES:
            raise DelegationRouteError(
                f"Unknown box {requested_box!r}. Valid boxes are: {', '.join(sorted(BOXES))}."
            )

        box = requested_box or _pick_box(tier)
        model, label = choose_model(tier, goal, box)

        # **Say whether this tier has a failover.**
        #
        # A tier whose candidates cannot coexist - the research tier's
        # Sage (48%) and BigBang (54%) - has ONE place to run. When
        # that place is busy the job has nowhere to go, and the failure
        # is a dead child, not a slower answer. That is a fact the
        # operator needs BEFORE the busy day, not after it.
        #
        # So the route label carries it: "research→Sage (no failover
        # model available)". The label is what the operator reads when
        # a route surprises them, and a label that only names the
        # winner cannot say "and there was nothing else".
        #
        # The fleet is checked too: a fallback on a DIFFERENT box is a
        # real failover even when the two cannot share one box.
        _failover, _why = _tier_failover(tier, box)
        if _failover is None or "note its context" in _why or "SMALLER" in _why:
            label = "%s (%s)" % (label, _why)

        # No direct start: the request goes through Uncommon Agency,
        # whose borrow loads a downloaded model and refuses what will
        # not run. The catalogue choice above already excluded false.

        # Return the delegation section's own shape and override the model and the
        # provider — the way the default backend returns ``dict(config)``.
        #
        # This is not cosmetic. Hermes resolves a route's credentials from
        # ``base_url`` / ``api_key`` / ``provider``:
        #
        #   * ``base_url`` set, ``api_key`` empty -> a direct endpoint, and
        #     ``api_key`` None means INHERIT THE PARENT'S KEY. The parent runs
        #     on the paid provider, so the device would receive the wrong
        #     bearer and answer ``401 auth_failed`` — and the child would fall
        #     back to the paid provider, invisibly.
        #   * ``base_url`` empty, ``provider`` set -> the runtime provider
        #     system, which resolves the device's ``key_env`` correctly.
        #
        # The default backend lives on the second branch. Returning the
        # section's shape puts this backend on it too, so the device key is
        # the device key. The route names the DEVICE's provider block, so the
        # key that arrives is that box's own bearer — the Ant's key answers
        # 401 on the Octo, and the reverse.
        route = {k: v for k, v in config.items() if k != "service_tier"}
        # The model is TARGET-QUALIFIED on the way out: "tiiny-a/<model>".
        # The router has already chosen the box, and naming it tells the
        # gateway which box is meant - so the request lands on the box the
        # router picked, and the gateway still records it, still checks the
        # reservation, and still knows which target served it.
        route["model"] = "%s/%s" % (BOXES[box]["mesh_target"], model)
        route["label"] = label
        # **The intent, not just a winner.**
        #
        # The model above is the router's PREFERENCE - and it is
        # target-qualified, so the gateway treats it as a hard pin, and a
        # busy box kills the child instead of moving it. The intent
        # header says the same request is a PLACEMENT: here is the
        # class, and here is every box that can serve it with a model
        # that box can prove.
        #
        # The gateway honours that header only from a credential holding
        # the `schedule` scope. Without it the header is ignored and the
        # request stays the hard pin it appears to be - so sending it
        # unconditionally is safe.
        _intent = _intent_for_route(tier, box, model)
        if _intent:
            # **The intent travels in `request_overrides`.**
            #
            # Hermes' delegation base filters a provider's route answer
            # to a fixed set of keys - `ROUTE_KEYS` - and ignores
            # everything else. `extra_headers` is not on that list, and
            # neither is `extra_body`, so both are dropped before the
            # request is built. **`request_overrides` IS on that list**,
            # and its keys become the request's `extra_body`, which the
            # SDK merges into the top level of the request body - which
            # is where the gateway reads the intent from.
            #
            # The header is set too: the delegation machinery drops it,
            # but a client that can set headers can use it, and the
            # gateway trusts both identically.
            # **Inside `extra_body`, not beside it.** The merged
            # overrides become the request's kwargs, so a top-level
            # key would be an unknown kwarg rather than a body field.
            # `extra_body` is the one key that means "merge this into
            # the request body", and it is deep-merged so it survives.
            _overrides = dict(route.get("request_overrides") or {})
            _extra = dict(_overrides.get("extra_body") or {})
            _extra["ua_intent"] = _intent
            _overrides["extra_body"] = _extra
            route["request_overrides"] = _overrides
            _headers = dict(route.get("extra_headers") or {})
            _headers["X-UA-Intent"] = json.dumps(_intent, separators=(",", ":"))
            route["extra_headers"] = _headers
        # The GATEWAY, not the box. A child that talks straight to an
        # appliance is invisible: no ledger row, no reservation check, no
        # auto-load, and nothing to recover when the box reboots empty.
        # **The delegation path's provider, not the ordinary one.**
        # The gateway honours an X-UA-Intent header only from a
        # credential holding the `schedule` scope, and that scope lives
        # on this provider's key. The ordinary provider keeps the
        # ordinary key, so an ordinary client cannot soften a pin.
        route["provider"] = "custom:tiinymesh-schedule"

        # No fallback chain on the route.  An inherited chain would answer a
        # cold-box 404 from the paid provider — invisibly, and with a bill.
        # An explicit empty list on the route disables the inherited chain, so
        # a device that cannot serve produces a visible failure instead.
        route["fallback_providers"] = []

        # Reasoning mode. The capability is read from the device at route
        # time, so a model that gained or lost reasoning support since the
        # tier table was written is still handled correctly.
        try:
            overrides, achieved = thinking.resolve_thinking(
                model, requested_thinking, max_tokens_floor=self._thinking_floor(config)
            )
        except Exception:
            # A capability read must never take a routing decision down with
            # it. Fall back to the model's native behaviour.
            overrides, achieved = None, "unknown"

        if overrides:
            route["request_overrides"] = merge_request_overrides(
                route.get("request_overrides"), overrides
            )

        # The label carries the achieved state, not the requested one. A route
        # that asked for 'off' and got 'off→low' did not turn reasoning off,
        # and saying otherwise is how a token bill becomes a surprise.
        route["label"] = f"{label} [think:{achieved}]"

        return route

    def _thinking_floor(self, config: Mapping[str, Any]) -> int:
        """Return the output floor for a task that asks a model to reason.

        A reasoning model spends its budget on the trace first. With a small
        budget the request comes back HTTP 200 with an empty answer and the
        budget gone — a silent failure that looks like the model produced
        nothing. So the floor is applied whenever a model's reasoning is in
        play.

        The floor defaults to the budget children already run with. An
        operator who raises their own budget should raise this with it, or a
        reasoning child is quietly clamped back down. That is what
        ``delegation.backends.tiiny-mesh-router.thinking_max_tokens`` is for.
        """
        floor = THINKING_MAX_TOKENS
        try:
            settings = self.settings(config)
        except Exception:
            settings = {}
        if isinstance(settings, Mapping):
            configured = settings.get("thinking_max_tokens")
            if isinstance(configured, int) and not isinstance(configured, bool) and configured > 0:
                floor = configured
        return floor


# ---------------------------------------------------------------------------
# tiiny_find: the agent-facing half of the router.
#
# The delegation provider above routes a subtask automatically, with no
# model in the loop. This tool is the other half: when an agent needs a
# model the mesh does not already have - a specialty model for a job the
# tier table does not cover - it asks the mesh what exists and what it
# would take to get it running.
#
# The mesh decides; this asks. It is a thin client over the mesh's HTTP
# API, so the mesh stays the single place that knows what is resident,
# what is downloaded, and how much NPU and disk is left. A tool that
# answered from its own snapshot would be a second opinion nobody
# maintains.
# ---------------------------------------------------------------------------

MESH_URL_DEFAULT = "http://127.0.0.1:8767"

TIINY_FIND_SCHEMA = {
    "name": "tiiny_find",
    "description":     ("Find a model in the Tiiny appliance stores that can do a "
                         "described job, and say what it would take to run it."),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "What the model has to do, in plain words: 'create a drawing "
                    "of a child', 'read text from a scanned receipt', 'transcribe "
                    "this podcast episode'. The words are matched against the "
                    "appliance's own model descriptions and capabilities."
                ),
            },
            "type": {
                "type": "string",
                "description": (
                    "Optional filter on the appliance's type string, e.g. "
                    "'Text-to-Image', 'Image-to-Text', 'ASR', 'Music Generation'."
                ),
            },
            "limit": {
                "type": "integer",
                "description": "How many candidates to return. Default 6.",
            },
        },
        "required": ["query"],
    },
}


def mesh_url() -> str:
    """The mesh gateway's ROOT url.

    ``TIINY_MESH_URL`` is the OpenAI-compatible base - it ends in ``/v1``
    because that is where a chat client posts. The mesh's own routes
    hang off the root, so the ``/v1`` is stripped here. Reading the
    variable the way Hermes reads its secrets - through its own
    accessor - with the environment as a fallback.
    """
    value = ""
    try:
        from hermes_cli.config import get_env_value_prefer_dotenv

        value = get_env_value_prefer_dotenv("TIINY_MESH_URL") or ""
    except Exception:
        value = ""
    url = (value or os.environ.get("TIINY_MESH_URL") or MESH_URL_DEFAULT).strip().rstrip("/")
    for suffix in ("/chat/completions", "/v1"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
            break
    return url.rstrip("/")


def mesh_key() -> str:
    """The mesh gateway's key, if one has been issued."""
    value = ""
    try:
        from hermes_cli.config import get_env_value_prefer_dotenv

        value = get_env_value_prefer_dotenv("TIINY_MESH_KEY") or ""
    except Exception:
        value = ""
    return (value or os.environ.get("TIINY_MESH_KEY") or "").strip()


def agent_identity() -> str:
    """Who this router is, for the mesh's reservation system.

    The mesh asks "is this box reserved, and by whom?" so that a box one
    agent has claimed is not handed to another. The answer has to name the
    agent, so this reads it from the environment.

    ``TIINY_AGENT`` is the explicit form. The Hermes profile name is the
    useful default, because a router running under the ``pax`` profile is
    a different agent from one running under ``friendly`` and the two must
    not collide on a box.
    """
    for var in ("TIINY_AGENT", "HERMES_PROFILE", "HERMES_AGENT"):
        value = (os.environ.get(var) or "").strip()
        if value:
            return value
    return "hermes"


def mesh_availability(timeout: int = 10) -> dict:
    """What the mesh says about the boxes. Empty on any failure.

    The mesh is the authority on reservations. If it cannot be reached the
    router proceeds as it always did: a missing answer is not a reason to
    refuse work, it is a reason to work without the extra information.
    """
    ok, payload = _mesh_get("/mesh/availability", timeout=timeout)
    if not ok or not isinstance(payload, Mapping):
        return {}
    rows = payload.get("targets")
    if not isinstance(rows, list):
        return {}
    return {str(r.get("device")): r for r in rows if isinstance(r, Mapping)}


def _mesh_get(path: str, timeout: int = 45):
    """GET a mesh route. Returns (ok, payload_or_error_text)."""
    headers = {"Accept": "application/json"}
    key = mesh_key()
    if key:
        headers["X-Mesh-Key"] = key
    # Name ourselves. The mesh uses this to decide whether a reserved
    # Tiiny may be used for this caller's request.
    headers["X-Tiiny-Agent"] = agent_identity()
    try:
        request = urllib.request.Request(mesh_url() + path, headers=headers)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return True, json.load(response)
    except Exception as exc:
        return False, str(exc)


def _tiiny_find(args: Mapping[str, Any], **kwargs: Any) -> str:
    """Find a model in the Tiiny stores that can do a described job."""
    query = str((args or {}).get("query") or "").strip()
    if not query:
        return ("tiiny_find needs a 'query' describing the job - for example "
                "\"create a drawing of a child\".")
    type_filter = str((args or {}).get("type") or "").strip()
    try:
        limit = int((args or {}).get("limit") or 6)
    except (TypeError, ValueError):
        limit = 6
    params = {"q": query, "limit": limit}
    if type_filter:
        params["type"] = type_filter
    ok, payload = _mesh_get("/mesh/find?" + urlencode(params))
    if not ok:
        return f"tiiny_find could not reach the mesh at {mesh_url()}: {payload}"
    return _format_find(payload)


def _format_find(payload: Mapping[str, Any]) -> str:
    """Render the mesh's answer for a model to read.

    The placement is the point of the report: a model that fits the job
    perfectly but cannot be placed - no NPU headroom, no disk - is not
    the same answer as one that is running right now, and the agent has
    to be able to tell them apart before it commits.
    """
    candidates = payload.get("candidates") or []
    if not candidates:
        hints = payload.get("hints") or {}
        note = ""
        if hints:
            note = (" The query read as: "
                    + "; ".join(f"{k} -> {', '.join(v)}" for k, v in hints.items())
                    + ".")
        return (f"No model in the Tiiny stores matched "
                f"{payload.get('query')!r}.{note} Try naming the kind of work "
                f"- drawing, scanned page, transcribe, music, 3d.")

    lines = [f"{len(candidates)} model(s) in the Tiiny stores can do "
             f"{payload.get('query')!r}:"]
    for entry in candidates:
        npu = entry.get("npu_usage")
        npu_text = f", {npu}% NPU" if npu is not None else ""
        lines.append(f"- {entry.get('model_id')}  "
                     f"[{entry.get('type') or 'unknown type'}{npu_text}]  "
                     f"score {entry.get('score')}")
        why = entry.get("why") or []
        if why:
            lines.append(f"    matched: {'; '.join(why)}")
        for place in entry.get("placements") or []:
            bits = [f"    {place.get('target')}: {place.get('status')} -> "
                    f"{place.get('action')}"]
            if place.get("npu_free") is not None:
                bits.append(f"({place.get('npu_free')}% NPU free)")
            if place.get("est_size_gb"):
                bits.append(f"(~{place.get('est_size_gb')} GB needed, "
                            f"{place.get('disk_free_gb')} GB disk free)")
            if place.get("evict_candidates"):
                bits.append(f"(would have to stop: "
                            f"{', '.join(place['evict_candidates'])})")
            if place.get("note"):
                bits.append(f"({place.get('note')})")
            lines.append(" ".join(bits))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# tiiny_vault_*: the coding agent's reference shelf.
#
# The Vault is a knowledge base that runs ON a Tiiny box: OWASP cheat
# sheets, DevDocs for the language and tooling, and OSV for current
# vulnerabilities. A coding agent that consults it stops guessing at
# signatures, stops guessing at framework idioms, and stops adding a
# dependency nobody has checked for advisories.
#
# These are thin clients over the mesh's HTTP API, for the same reason
# tiiny_find is: the mesh knows what is resident, what is reserved and
# what a box holds, and a tool with its own snapshot is a second opinion
# nobody maintains.
#
# The results come back with the source they came from, because the point
# of consulting a reference is that the answer can be cited.
# ---------------------------------------------------------------------------

TIINY_VAULT_RETRIEVE_SCHEMA = {
    "name": "tiiny_vault_retrieve",
    "description":     ("Look up reference passages in the Tiiny Vault - OWASP "
                         "cheat sheets, DevDocs for language and tooling, OSV for "
                         "package vulnerabilities - before writing code that "
                         "depends on an unfamiliar API or on a dependency nobody "
                         "has checked."),
    "parameters": {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": (
                    "What to look up. One concept per query, and the exact "
                    "identifier when you want a signature: 'asyncio.gather', "
                    "'prevent SQL injection', 'PyYAML'. A sentence that asks "
                    "several questions at once retrieves badly."
                ),
            },
            "top_k": {
                "type": "integer",
                "description": "How many passages to return. Default 3.",
            },
            "corpus": {
                "type": "string",
                "description": (
                    "Optional filter: 'owasp' for security cheat sheets, "
                    "'devdocs' for language and tooling reference, 'osv' for "
                    "package vulnerabilities. Omit it to search everything."
                ),
            },
        },
        "required": ["question"],
    },
}

TIINY_VAULT_QUERY_SCHEMA = {
    "name": "tiiny_vault_query",
    "description":     ("Ask the Tiiny Vault a prose question and get a written "
                         "answer. Slower and less precise than "
                         "tiiny_vault_retrieve; use it for explanations rather "
                         "than for signatures."),
    "parameters": {
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": (
                    "A prose question. This asks the box for a written answer "
                    "rather than for passages, so it is slower and less "
                    "precise than tiiny_vault_retrieve. Use retrieve for "
                    "signatures and code; use query for explanations."
                ),
            },
        },
        "required": ["question"],
    },
}

TIINY_VAULT_STATUS_SCHEMA = {
    "name": "tiiny_vault_status",
    "description":     ("Report what the Tiiny Vault holds on each box, how many "
                         "sources are indexed, and when each corpus was last "
                         "refreshed."),
    "parameters": {
        "type": "object",
        "properties": {},
    },
}


def _mesh_post(path: str, body: dict, timeout: int = 240):
    """POST to a mesh route. Returns (ok, payload_or_error_text)."""
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    key = mesh_key()
    if key:
        headers["X-Mesh-Key"] = key
    headers["X-Tiiny-Agent"] = agent_identity()
    data = json.dumps(body).encode("utf-8")
    try:
        request = urllib.request.Request(mesh_url() + path, data=data,
                                         headers=headers, method="POST")
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return True, json.load(response)
    except urllib.error.HTTPError as exc:
        try:
            return False, json.load(exc)
        except Exception:
            return False, {"error": f"HTTP {exc.code}"}
    except Exception as exc:
        return False, str(exc)


def _tiiny_vault_retrieve(args: Mapping[str, Any], **kwargs: Any) -> str:
    """Look up passages in the Tiiny Vault."""
    question = str((args or {}).get("question") or "").strip()
    if not question:
        return ("tiiny_vault_retrieve needs a 'question' - for example "
                "\"asyncio.gather return_exceptions\" or "
                "\"prevent SQL injection in Python\".")
    try:
        top_k = int((args or {}).get("top_k") or 3)
    except (TypeError, ValueError):
        top_k = 3
    corpus = str((args or {}).get("corpus") or "").strip()
    body = {"question": question, "top_k": top_k}
    if corpus:
        body["corpus"] = corpus
    ok, payload = _mesh_post("/mesh/vault/retrieve", body)
    if not ok:
        return (f"tiiny_vault_retrieve could not reach the vault through "
                f"the mesh at {mesh_url()}: {payload}")
    if not isinstance(payload, Mapping):
        return f"tiiny_vault_retrieve got an unexpected answer: {payload!r}"
    error = payload.get("error")
    if error:
        return f"tiiny_vault_retrieve failed: {error}"
    return _format_vault_results(payload)


def _format_vault_results(payload: Mapping[str, Any]) -> str:
    """Render retrieved passages for a model to read and cite."""
    results = payload.get("results") or []
    box = payload.get("box")
    if not results:
        dropped = payload.get("dropped_below_floor")
        floor = payload.get("score_floor")
        base = (f"The vault on {box} has nothing relevant to that"
                if box else "The vault has nothing relevant to that")
        if dropped:
            base += (f" ({dropped} passage(s) came back below the "
                     f"{floor} relevance floor)")
        return (base + ". Say so and continue from your own knowledge - "
                "do not force a fit.")

    lines = [f"{len(results)} passage(s) from the vault on {box}:"
             if box else f"{len(results)} passage(s) from the vault:"]
    for entry in results:
        score = entry.get("semantic_score")
        score_text = f"{score:.3f}" if isinstance(score, (int, float)) else "unscored"
        source = entry.get("source") or "unknown source"
        lines.append(f"- [{source}] relevance {score_text}")
        text = str(entry.get("text") or "").strip()
        for line in text.splitlines():
            if line.strip():
                lines.append(f"    {line.strip()}")
    hold = payload.get("box_hold")
    if hold:
        lines.append("")
        lines.append(f"Note: {hold.get('owner') or 'another agent'} holds "
                     f"{box} for {hold.get('reserved_for')}s"
                     f" ({hold.get('purpose') or 'no purpose given'}).")
    lines.append("")
    lines.append("Quote the source when you use a passage: the point of "
                 "retrieval is that the answer can be checked.")
    return "\n".join(lines)


def _tiiny_vault_query(args: Mapping[str, Any], **kwargs: Any) -> str:
    """Ask the Tiiny Vault for a written answer."""
    question = str((args or {}).get("question") or "").strip()
    if not question:
        return "tiiny_vault_query needs a 'question'."
    ok, payload = _mesh_post("/mesh/vault/query", {"question": question})
    if not ok:
        return (f"tiiny_vault_query could not reach the vault through the "
                f"mesh at {mesh_url()}: {payload}")
    if not isinstance(payload, Mapping):
        return f"tiiny_vault_query got an unexpected answer: {payload!r}"
    error = payload.get("error")
    if error:
        return f"tiiny_vault_query failed: {error}"
    answer = str(payload.get("answer") or "").strip()
    if not answer:
        return (f"The vault on {payload.get('box')} answered that question "
                f"with nothing usable.")
    return f"The vault on {payload.get('box')} says:\n\n{answer}"


def _tiiny_vault_status(args: Mapping[str, Any], **kwargs: Any) -> str:
    """What the vault holds, and how current it is."""
    ok, payload = _mesh_get("/mesh/vault/status", timeout=120)
    if not ok:
        return (f"tiiny_vault_status could not reach the mesh at "
                f"{mesh_url()}: {payload}")
    if not isinstance(payload, Mapping):
        return f"tiiny_vault_status got an unexpected answer: {payload!r}"
    error = payload.get("error")
    if error:
        return f"tiiny_vault_status failed: {error}"
    boxes = payload.get("boxes") or []
    if not boxes:
        return "No Tiiny box has a vault configured."
    lines = []
    for row in boxes:
        if not isinstance(row, Mapping):
            continue
        if row.get("reachable"):
            state = "reachable"
        elif row.get("busy"):
            state = "BUSY - another job is using it"
        else:
            state = "UNREACHABLE"
        problem = str(row.get("error") or "")
        lines.append(f"- {row.get('box')}: {state}"
                     + (f" ({problem})" if problem else ""))
        # Each corpus is a record, not a name: how many files sit on the
        # box, how many are indexed, how many still want in.
        for entry in row.get("corpora") or []:
            if isinstance(entry, str):
                lines.append(f"    corpus {entry}")
                continue
            if not isinstance(entry, Mapping):
                continue
            name = entry.get("corpus") or entry.get("name") or "?"
            bits = []
            disk = entry.get("files_on_disk")
            indexed = entry.get("already_indexed")
            if isinstance(disk, int):
                bits.append(f"{disk} file(s) on the box")
            if isinstance(indexed, int):
                bits.append(f"{indexed} indexed")
            pending = (entry.get("to_add") or 0) + (entry.get("to_replace") or 0)
            if pending:
                bits.append(f"{pending} pending")
            lines.append(f"    corpus {name}: "
                         + (", ".join(bits) if bits else "present"))
        registered = row.get("registered_file_sources")
        if isinstance(registered, int):
            lines.append(f"    {registered} file source(s) registered "
                         "with the service")
        for source in (row.get("sources") or [])[:8]:
            if isinstance(source, Mapping):
                lines.append(f"      {source.get('filename')} "
                             f"({source.get('chunks')} chunks)")
    manifest = (payload.get("manifest") or {}).get("corpora") or {}
    if manifest:
        lines.append("Last refresh:")
        for key, entry in manifest.items():
            if isinstance(entry, Mapping):
                lines.append(f"  {key}: {entry.get('last_refresh') or 'unknown'}")
    else:
        lines.append("No refresh recorded yet: the mesh has not refreshed "
                     "this vault.")
    return "\n".join(lines)


def register(ctx) -> None:
    ctx.register_delegation_provider(TiinyRouterDelegationProvider())
    # The bundled-strategy registrar (`agent/delegation_registry._BundledRegistrar`)
    # implements `register_delegation_provider` ONLY -- it exists to register a
    # delegation provider outside the plugin registry. The plugin sweep's context
    # (`hermes_cli/plugins_context`) implements `register_tool` as well.
    #
    # A bundled delegation strategy is loaded on first use by the runtime, so a
    # bare `ctx.register_tool(...)` crashed that path with
    # `AttributeError: '_BundledRegistrar' object has no attribute 'register_tool'`
    # and the delegation backend was unavailable. The tool is a convenience --
    # the backend is the part that must load -- so a context that cannot take it
    # gets the provider alone.
    register_tool = getattr(ctx, "register_tool", None)
    if register_tool is None:
        return
    register_tool(
        name="tiiny_find", toolset="tiiny",
        schema=TIINY_FIND_SCHEMA, handler=_tiiny_find,
        description=TIINY_FIND_SCHEMA["description"],
        emoji="🔎",
    )
    register_tool(
        name="tiiny_vault_retrieve", toolset="tiiny",
        schema=TIINY_VAULT_RETRIEVE_SCHEMA, handler=_tiiny_vault_retrieve,
        description=TIINY_VAULT_RETRIEVE_SCHEMA["description"],
        emoji="📚",
    )
    register_tool(
        name="tiiny_vault_query", toolset="tiiny",
        schema=TIINY_VAULT_QUERY_SCHEMA, handler=_tiiny_vault_query,
        description=TIINY_VAULT_QUERY_SCHEMA["description"],
        emoji="📖",
    )
    register_tool(
        name="tiiny_vault_status", toolset="tiiny",
        schema=TIINY_VAULT_STATUS_SCHEMA, handler=_tiiny_vault_status,
        description=TIINY_VAULT_STATUS_SCHEMA["description"],
        emoji="🗄️",
    )
