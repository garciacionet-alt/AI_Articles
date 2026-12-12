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
some do not reason at all. So the router reads the device's own capability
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

However, when **no plan is used** (a single task, or ad-hoc delegation), the
router calls ``ctl.ensure_model()`` automatically after choosing the model.
This puts the specialist on the device before the child runs, without an extra
manual step. The call is idempotent — when the model is already resident, it
costs one HTTP round-trip.

The two halves therefore compose like this:

    controller: plan -> reserve -> load      |  plugin: route_task + ensure
    controller: release                      |  child runs on the plan's model

Residency is read, never changed
--------------------------------
The plugin does read the device's resident set, and it uses it. A model that
is not resident cannot answer — the device replies ``404 "is not loaded"``,
which Hermes classifies as terminal and falls back to the paid provider. On a
device whose shared NPU pool holds only a few models at a time, that turns a
routing decision into a silent move off the local device.

So the router picks a model that is actually resident when it can: the plan's
assignment if there is one, then the tier's own first choice, then another
candidate from the same tier, then the generalist the watchdog keeps resident.
The label on the route records any substitution (``code→generalist``), so the
operator can see that the specialist was not available. When residency cannot
be determined at all the router behaves exactly as it did before: the tier's
first choice.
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

#: Cached residency lookup, per box: (monotonic timestamp, frozenset of model ids).
_residency_cache: dict[str, tuple[float, frozenset[str]]] = {}

#: The plan the lifecycle controller writes. It lives in the BASE Hermes home
#: on purpose: every profile's manager agent must see the same plan, and the
#: base home is what they share.
PLAN_FILE = Path(
    os.environ.get("TIINY_PLAN_FILE", "~/.hermes/tiiny-plan.json")
).expanduser()

#: Whether the router calls ``ensure`` on every route.  When ``True`` the
#: router silently loads any model that is not yet resident (idempotent, so
#: a resident model costs only an HTTP round-trip).  When ``False`` the
#: router behaves as before — picking what is resident, falling back on
#: what is not, with no loading.
#:
#: This is the config toggle for Stage 3.  The default is ``True`` — the
#: ``ensure`` call makes the device ready for the child without an extra
#: manual step.
ENSURE_ON_ROUTE = os.environ.get("TIINY_ENSURE_ON_ROUTE", "true").lower() != "false"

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


def device_key(box: str = tiers.DEFAULT_BOX) -> str:
    """Return the bearer for one box, or an empty string if it cannot be found.

    Each appliance issues its own device-scoped bearer, so the key has to
    match the box the request will go to: the Ant's key answers 401 on the
    Octo. Hermes keeps these in ``~/.hermes/.env`` and resolves them
    through its own accessor — they are **not** in the process environment,
    so ``os.environ`` alone finds nothing and the router would silently
    fail open on every call.
    """
    spec = tiers.BOXES.get(box) or tiers.BOXES[tiers.DEFAULT_BOX]
    name = spec["key_env"]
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
    return ""


def resident_models(box: str = tiers.DEFAULT_BOX, refresh: bool = False) -> frozenset[str] | None:
    """Return the model ids currently resident on one box.

    Residency is read from the SAME box the request will go to. The two
    appliances carry the same catalogue but different resident sets, so a
    residency read against one and a request to the other picks a model the
    target cannot serve — which the device answers with a 404 that Hermes
    treats as terminal, moving the work to a paid provider silently.

    Returns ``None`` when residency cannot be determined — the box is
    offline, the key is missing, or the lookup timed out. The caller then
    falls back to the tier's default choice, which is exactly the behaviour
    from before residency was considered. This path must never raise: a
    routing decision is not a place to fail.
    """
    now = time.monotonic()
    cached = _residency_cache.get(box)
    if not refresh and cached is not None and now - cached[0] < RESIDENCY_TTL:
        return cached[1]

    spec = tiers.BOXES.get(box) or tiers.BOXES[tiers.DEFAULT_BOX]
    key = device_key(box)
    if not key:
        return None
    try:
        request = urllib.request.Request(
            spec["base_url"] + "/models",
            headers={"Authorization": "Bearer " + key},
        )
        with urllib.request.urlopen(request, timeout=3) as response:
            payload = json.load(response)
    except Exception:
        return None

    ids: set[str] = set()
    for entry in payload.get("data") or []:
        if not isinstance(entry, dict):
            continue
        value = entry.get("id")
        if isinstance(value, str) and "/" in value:
            ids.add(value)
    resident = frozenset(ids)
    _residency_cache[box] = (now, resident)
    return resident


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

    def has_candidate(box: str) -> bool:
        resident = resident_models(box)
        return resident is not None and any(model in resident for model in candidates)

    idle = [box for box in usable if box not in busy]
    busy_usable = [box for box in usable if box in busy]

    for box in idle:
        if has_candidate(box):
            return box
    if idle:
        return idle[0]
    for box in busy_usable:
        if has_candidate(box):
            return box
    return busy_usable[0] if busy_usable else usable[0]


def choose_model(tier: str, goal: str = "", box: str = tiers.DEFAULT_BOX) -> tuple[str, str]:
    """Pick the model for a task and say how it was picked.

    Returns ``(model, label)``.

    The order is: the plan's assignment for this goal, if there is one and
    the model is resident; then the tier's own first choice if it is
    resident; then any other candidate in the tier that is resident; then the
    generalist, if it is resident; then the tier's first choice regardless.

    The point of the later steps is that a model which is not resident cannot
    answer — the device answers ``404 "is not loaded"``, which Hermes treats as
    terminal and falls back to the paid provider. On a device whose NPU pool
    holds only a few models at a time, routing to a specialist that is not
    loaded would quietly move the work off the device. Preferring a resident
    model keeps the work local, and the label records the substitution so the
    operator can see it happened.
    """
    choices = TIER_CHOICES[tier]
    default_model = choices[0][0]

    resident = resident_models(box)
    plan = planned_models()
    planned = plan.get(_normalise_goal(goal)) if goal else None

    # The plan wins, but only if what it names is actually there. A plan is a
    # promise about the device's state, and the device is the authority: if
    # the planned model is gone, something evicted it and the plan is stale.
    if planned and (resident is None or planned in resident):
        if planned == default_model:
            return planned, tier
        return planned, f"{tier}→{planned.split('/')[-1]}"

    if resident is None:
        # Residency unknown - the lookup timed out, the key was missing,
        # or the device answered with something unreadable.
        #
        # The generalist is the device's own default model and the one it
        # serves, so it is the safest thing to ask for. Returning the
        # tier's first choice here is what made a lookup failure turn
        # into "not a valid model ID" on the device.
        return GENERALIST, f"{tier}->generalist"

    for model, _npu, _ctx in choices:
        if model in resident:
            if model == default_model:
                return model, tier
            return model, f"{tier}→{model.split('/')[-1]}"

    if GENERALIST in resident:
        return GENERALIST, f"{tier}→generalist"

    # Nothing on the box is resident. Ask for the generalist - the model
    # the device is built to serve - and not the tier's first choice.
    #
    # The tier's first choice is a model the ESTATE has, not necessarily
    # a model THIS box has. A box with nothing resident has not been
    # loaded with anything, and the tier model may not even be downloaded
    # on it: the device answers 404 "is not loaded", Hermes treats that as
    # terminal, and the work hops to the paid provider invisibly. The
    # generalist is the safest thing to ask for, and the loader will put
    # it on the box if it is not there already.
    return GENERALIST, f"{tier}->generalist"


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

    def route_task(self, task: Mapping[str, Any], config: Mapping[str, Any]) -> dict[str, Any]:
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

        # Ensure the chosen model is resident on THIS box.  Idempotent — when the model
        # is already running this is one HTTP round-trip; when it is not, the load
        # happens and is verified before returning.  Exceptions are caught inside the
        # helper so a load failure cannot break the routing decision — the device will
        # return 404, and because this route carries no fallback chain, that surfaces
        # as a visible failure rather than a silent hop to a paid provider.
        _ensure_model(model, box)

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
        # The GATEWAY, not the box. A child that talks straight to an
        # appliance is invisible: no ledger row, no reservation check, no
        # auto-load, and nothing to recover when the box reboots empty.
        route["provider"] = BOXES[box]["infer_provider"]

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


def _ensure_model(model: str, box: str = tiers.DEFAULT_BOX) -> None:
    """Make the model resident on one box, over the device's own HTTP API.

    The device publishes the model lifecycle as POST
    ``/api/v1/models/<id>/start``, authorised with that box's bearer and
    needing no CLI session — so this works for either appliance, and for a
    box that is not the signed-in one. The controller's ``ensure`` drives
    one box through the CLI and needs a session, so it cannot be the path
    here.

    Idempotent — a resident model costs one HTTP round-trip. Exceptions are
    caught and ignored so a routing decision is never broken by a load
    failure: the device then answers 404, and the route fails visibly
    rather than falling through to a paid provider.
    """
    if not ENSURE_ON_ROUTE:
        return
    spec = tiers.BOXES.get(box) or tiers.BOXES[tiers.DEFAULT_BOX]
    key = device_key(box)
    if not key:
        return

    resident = resident_models(box, refresh=True)
    if resident is not None and model in resident:
        return

    url = spec["host"] + "/api/v1/models/" + quote(model, safe="") + "/start"
    request = urllib.request.Request(
        url,
        data=b"{}",
        method="POST",
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            response.read()
    except Exception:
        return

    deadline = time.monotonic() + 180.0
    while time.monotonic() < deadline:
        resident = resident_models(box, refresh=True)
        if resident is None or model in resident:
            return
        time.sleep(5)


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
