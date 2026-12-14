"""Uncommon Agency — one catalogue and one router across every inference target.

The panel we forked is built around a single Tiiny: `device.resolve()` returns
one address and one key, and everything downstream assumes one NPU pool, one
model store and one device's worth of admin routes. A fleet is not that:
several appliances, a Mac-side gateway (OGAD or LM Studio) and cloud providers.

This module is the seam. Every target becomes the same three things:

  * a catalogue  — what models it can serve, and what it says about them
  * an inference path — where a request goes
  * an optional lifecycle — only Tiiny has one (download / load / unload)

Everything else in the system then talks to a target id instead of an address.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

# The sibling modules - capabilities.py in particular - are imported by
# bare name. Put this file's own directory on the path so the import
# works no matter where the interpreter was started from.
#: One lock per (config, appliance), shared by every Mesh in this process.
#: It lives at module level because the gateway builds a fresh Mesh per
#: request, and a lock on the instance would be a new lock every time.
_TARGET_LOCKS: dict = {}
_LOCK_REGISTRY_GUARD = threading.Lock()

#: The refusal ledger, keyed by (config, appliance, model), and shared by
#: every Mesh in this process for the same reason the lock is: the gateway
#: builds a fresh Mesh per request, so a ledger on the instance is a new
#: ledger every time — and the refusal would be forgotten the instant it
#: was recorded, which is the opposite of what a refusal is for.
_FAILED_STARTS: dict = {}
_FAILED_STARTS_GUARD = threading.Lock()

# **The requests in flight, per (appliance, model).** Module-level for
# the same reason the lock registry is: the gateway builds a fresh Mesh
# for every request, so a counter on the instance would count nothing.
#
# This is the guard against two agents sharing one box's KV cache. The
# NPU holds the weights, the prompt cache and the KV session cache for
# every request in flight - and the 20% headroom is sized for ONE
# session's cache. Two concurrent requests need two, the box evicts
# one, and the evicted agent re-prefills its whole context on its next
# turn. tiiny-a latched (pcie_hdma_timeout) with ONE 35B resident
# and two agents on it: that is the measured cost of getting it wrong.
#
# **This is process-local**, like the lock registry. The loopback and the
# LAN gateway are separate processes, so they do not see each other's
# in-flight requests. The shared store (Pax's scheduler.db) is what
# closes that.
_INFLIGHT: dict = {}
_INFLIGHT_GUARD = threading.Lock()

# **The claim file this PROCESS took, per slot.** The file is the
# authority across processes; this map says which file is OURS, so a
# release never removes another process's claim.
_MY_CLAIMS: dict = {}

#: A claim older than this belongs to a process that died. The request
#: timeout is 300s, so a claim that is still here after ten minutes is
#: not a live request.
_CLAIM_STALE_S = 600.0

#: How often a held claim is touched. Well inside the stale window, so
#: a live request never loses its claim.
_HEARTBEAT_S = 60.0


def _claims_dir() -> Path:
    """Where the claim files live.

    **Beside the mesh's own config**, so every gateway process that
    reads that config shares them - the loopback gateway and the LAN
    gateway are separate processes, and a claim only means anything if
    both of them look at the same place.
    """
    try:
        from . import config_paths
        cfg = Path(config_paths.env(
            "TIINY_MESH_CONFIG", str(config_paths.config_file())))
    except Exception:
        cfg = Path.home() / ".hermes" / "mesh" / "config.json"
    return cfg.parent / "claims"


def _safe_slot(key: str) -> str:
    """A slot key as a filename."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(key))



#: The heartbeat threads, by slot. A claim's mtime is its pulse, and a
#: claim whose pulse has stopped belongs to a request that is over.
_HEARTBEATS: dict = {}
_HEARTBEAT_GUARD = threading.Lock()


def _start_heartbeat(key: str, path: Path) -> None:
    """Keep a claim's mtime fresh while the request is in flight.

    **A claim that leaks must not block a box for ever.** The file's
    mtime is the pulse: a daemon thread touches it while the request
    runs, and a claim whose pulse has gone quiet for longer than the
    stale window belongs to a process that died.

    This is the same shape as the scheduler's lease-with-heartbeat, at a
    smaller scale: a file, a pulse, and a TTL.
    """
    def _beat():
        while True:
            with _HEARTBEAT_GUARD:
                if _HEARTBEATS.get(key) is not _beat:
                    return          # released, or replaced
            try:
                # **Only touch a claim that is still there.** A touch
                # after the release unlinked the file would RECREATE
                # it, and a resurrected claim would block the box until
                # the stale window expired.
                if path.exists():
                    path.touch()
            except OSError:
                return
            time.sleep(_HEARTBEAT_S)
    with _HEARTBEAT_GUARD:
        _HEARTBEATS[key] = _beat
    thread = threading.Thread(target=_beat, daemon=True)
    thread.start()


def _stop_heartbeat(key: str) -> None:
    """Let the heartbeat thread notice it is done."""
    with _HEARTBEAT_GUARD:
        _HEARTBEATS.pop(key, None)



def claims_state() -> list:
    """The live claims, read from the claim files.

    **The claim is the mesh's admission truth.** It is a file beside the
    mesh's config, so every gateway process shares it, and it is
    created with O_EXCL, so it is atomic across processes.

    The availability route uses this so a client can see which box has
    a request in flight BEFORE it picks one - the appliance's occupant
    list is a proxy, because a claim is taken a moment before the work
    starts.

    A claim whose pulse has stopped belongs to a process that died, so
    it is not reported: it will be reclaimed by the next acquirer.
    """
    out = []
    try:
        paths = sorted(_claims_dir().glob("*.claim"))
    except OSError:
        return out
    for path in paths:
        try:
            parts = path.read_text(errors="replace").split()
            stat = path.stat()
        except OSError:
            continue
        if not parts:
            continue
        try:
            pid = int(parts[0])
        except ValueError:
            continue
        if _claim_is_stale(path):
            continue
        out.append({
            "pid": pid,
            "target": parts[2] if len(parts) > 2 else "",
            "model": parts[3] if len(parts) > 3 else "",
            "file": path.name,
            "age_s": round(time.time() - stat.st_mtime, 1),
        })
    return out


def _order_by_residency(pairs, resident):
    """Order the equivalence set so a resident model comes first.

    The caller's order is kept within each group, so this is a
    tiebreak and not an override of what the caller asked for.

    **The tiebreak only reorders the LOCAL candidates.** Its whole
    purpose is to avoid a LOAD - and a load on an appliance evicts
    another workload's cache. A cloud candidate never loads anything
    locally, so there is no churn to save by displacing it, and
    displacing it would override the caller's explicit choice.

    So a cloud candidate keeps the slot the caller gave it, and the
    local candidates are sorted by residency among the slots they
    occupy. The caller who put the cloud model FIRST as the primary
    gets it as the primary; the caller who put it LAST gets it as the
    fallback. Either way it is the caller's choice, which is the point:
    **a candidate that names a cloud target is the caller's consent,
    and consent that gets silently reordered is not consent.**
    """
    if not pairs:
        return list(pairs)

    local_slots = [i for i, pair in enumerate(pairs)
                   if getattr(pair[0], "kind", "") == "tiiny"]
    if not local_slots:
        return list(pairs)

    local_pairs = [pairs[i] for i in local_slots]
    ordered = sorted(local_pairs,
                     key=lambda pair: 0 if (pair[0].id, pair[1]) in resident
                     else 1)
    out = list(pairs)
    for slot, pair in zip(local_slots, ordered):
        out[slot] = pair
    return out


def _claim_is_stale(path: Path) -> bool:
    """Is this claim left over from a process that died?

    **Two signals, and either is enough.** The file's age catches a
    claim from a process that crashed long ago; the pid inside it
    catches one from a process that died a moment ago, which is the
    common case - a gateway restarted mid-request leaves its claim
    behind, and the box would be blocked until the age window expired.

    **A live process's claim is never reclaimed.** The age alone is not
    enough: a long request can legitimately hold a claim for minutes.
    """
    try:
        stat = path.stat()
    except OSError:
        return False
    if (time.time() - stat.st_mtime) > _CLAIM_STALE_S:
        return True
    try:
        pid = int(path.read_text(errors="replace").split()[0])
    except (OSError, ValueError, IndexError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)          # signal 0 asks "is it alive?"
    except ProcessLookupError:
        return True              # the process is gone
    except PermissionError:
        return False             # alive, just not ours to signal
    except OSError:
        return False
    return False

# How much of the NPU a model weighs, by (appliance, model). A model's
# footprint does not change, so this is cached for an hour rather than
# re-read on every request.
_FOOTPRINTS: dict = {}
_FOOTPRINTS_GUARD = threading.Lock()
_FOOTPRINT_TTL = 3600.0

#: How long a refusal is remembered.
#:
#: **A refusal is ONE attempt, not a verdict.** The appliance said no
#: once; an hour later the answer may be different — a transient that
#: looked permanent, an OS that was upgraded, a model that was swapped.
#: The old behaviour was "permanent", which is a verdict that never
#: expires, and a model that failed once was un-loadable for the life of
#: the process.
FAILED_START_TTL_S = 3600.0

from . import capacity  # noqa: E402
from . import config_paths  # noqa: E402

DEFAULT_CONFIG = Path(config_paths.env(
    "TIINY_MESH_CONFIG", str(config_paths.config_file())))
ENV_FILE = Path(config_paths.env(
    "TIINY_MESH_ENV", str(config_paths.home() / ".env")))
TIMEOUT = 20

#: The names the mesh may read for itself out of the env file. The env
#: file is a general-purpose secret store - a chat bot token, a calendar
#: client secret, a browser proxy, a model-lab token - and loading all of
#: it put every one of those into the mesh's environment, and from there
#: into every process that imported the mesh. The mesh loads the names it
#: uses, plus whatever the config names, and nothing else.
MESH_ENV_NAMES = (
    # Both spellings: an operator may write either, and the mesh loads
    # only the names it uses, so it must know both.
    "TIINY_MESH_KEY",
    "TIINY_MESH_KEY_FILE",
    "TIINY_MESH_URL",
    "TIINY_MESH_HOST",
    "AGENT_COMMONS_KEY",
    "AGENT_COMMONS_KEY_FILE",
    "AGENT_COMMONS_URL",
    "AGENT_COMMONS_HOST",
    "TIINY_API_KEY",
    "TIINY_BASE_URL",
    "MINIMAX_API_KEY",
    "OPENROUTER_API_KEY",
    "OPENROUTER_KEY",
    "OPENROUTER_MANAGEMENT_KEY",
)

def default_config_path() -> Path:
    """The mesh config path, read now rather than at import.

    TIINY_MESH_CONFIG is a setting, not a constant: a reader who exports
    it after the module is loaded expects it to be honoured. The
    AGENT_COMMONS_CONFIG spelling wins when both are set.
    """
    return Path(config_paths.env(
        "TIINY_MESH_CONFIG", str(config_paths.config_file())))

def default_env_path() -> Path:
    """The env file the credentials are read from, read now."""
    return Path(config_paths.env(
        "TIINY_MESH_ENV", str(config_paths.home() / ".env")))

def load_env(path: os.PathLike | str | None = None,
             names: Iterable[str] | None = None) -> None:
    """Read the named credentials from the env file into the process
    environment.

    Reads ``~/.hermes/.env`` (or ``TIINY_MESH_ENV``) first, and when no
    explicit *path* was passed also checks ``~/.config/uncommon-agency/env``
    (created by the zero-root Linux/Tiiny installer). Existing environment
    variables always win, so an explicit export overrides any file.

    Only the names asked for are loaded: the mesh's own by default, plus
    whatever the caller adds. Loading the whole file is how a gateway ends
    up holding somebody's calendar secret.
    """
    wanted = set(MESH_ENV_NAMES if names is None else names)
    candidates = [Path(path if path is not None else default_env_path()).expanduser()]
    if path is None and "HERMES_HOME" not in os.environ:
        xdg_env = config_paths.xdg_dir() / "env"
        if xdg_env not in candidates:
            candidates.append(xdg_env)
    for p in candidates:
        if not p.exists():
            continue
        try:
            for line in p.read_text().splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                name, value = line.split("=", 1)
                name = name.strip()
                if name and name in wanted and name not in os.environ:
                    os.environ[name] = value.strip().strip('"').strip("'")
        except OSError:
            pass

# --------------------------------------------------------------------------
# configuration
# --------------------------------------------------------------------------

#: The share of an appliance's NPU memory that must stay FREE for the
#: prompt cache and the KV session cache of whatever is resident.
#:
#: A Tiiny's NPU memory holds, for every model that holds residency, the
#: weights AND the prompt cache AND the KV session cache. The appliance
#: evicts the session cache first and the prompt cache second when memory
#: runs short, so a pool whose WEIGHTS alone nearly fill it is a pool with
#: nowhere to put its caches - and a box running that way is slow for
#: reasons no error message explains.
#:
#: So a load is refused when it would leave less than this free. The
#: appliance does not report its cache sizes, so this is a declared
#: number, not a measurement - but it is the shape of the truth, and the
#: number the operator gave for this fleet is 20%:
#:
#:   * two SMALL models with 40% free - allowed, they trade turns nicely
#:   * one 35B (48%) with a 4B embedding (~10%) - allowed, 42% free
#:   * one 35B (48%) with a 20-30B - refused, the caches have nowhere to go
#:   * two 35B models (95% of the weights) - refused; this is the case
#:     that latched a PCIe transfer timeout on tiiny-a on 2026-12-12
#:
#: A target may override it with ``cache_headroom_pct``.
CACHE_HEADROOM_PCT = 20.0

#: The default for `auto_restore`. A Tiiny unloads everything on reboot,
#: so without this the routes 404 until somebody loads a model. It is
#: opt-out because a delegated run may want to decide what stays resident.
AUTO_RESTORE_DEFAULT = True

#: What `auto_restore` actually does, in ONE place, so the API, the panel
#: and the doctor all say the same thing. A setting nobody can read the
#: meaning of is a setting nobody can decide about.
#: What `keep_resident` is, in ONE place, so the API, the panel and the
#: doctor all say the same thing. It is the LIST half of the same feature
#: whose SWITCH half is `auto_restore`: the switch says whether the
#: appliance is re-loaded at all, and the list says which models.
#:
#: The two halves have to be read together, and that is why they live on
#: one screen: a list with the switch off restores nothing, and an operator
#: who cannot see that will conclude the feature is broken.
KEEP_RESIDENT_DESCRIPTION = (
    "The models each appliance should keep resident. A Tiiny unloads "
    "everything on reboot, so with the restore switch on, these are "
    "re-loaded when the gateway starts - and, once the restore is wired "
    "to an appliance reboot, when the box comes back. Set a list here and "
    "the switch on, and the estate brings those models back by itself. "
    "Set the switch off and no list does anything."
)

AUTO_RESTORE_DESCRIPTION = (
    "Re-load the models each appliance is supposed to keep resident. "
    "A Tiiny unloads everything on reboot, so without this the routes 404 "
    "until a model is loaded. The restore waits for the boxes to come up, "
    "checks the pool can hold what it loads, and skips what it cannot - so a "
    "restore never leaves the NPU without room for its caches. It does not "
    "yet restore a box that reboots while the gateway stays up."
)


@dataclass
class Target:
    """One inference target: an appliance, a local server, or a cloud API."""

    id: str
    kind: str                       # "tiiny" | "openai" | "anthropic" | "openrouter"
    base_url: str = ""              # the OpenAI-compatible root, e.g. http://ip:7878/v1
    admin_url: str = ""             # the device admin root (Tiiny only), e.g. http://ip
    key_env: str = ""               # env var holding the credential (never the value)
    models: list[str] = field(default_factory=list)   # explicit list; empty = ask the target
    priority: int = 50              # lower wins when a bare model id is ambiguous
    boot: list[str] = field(default_factory=list)     # command that starts a stopped local server
    extra_body: dict = field(default_factory=dict)     # merged into every request to this target
    keep_resident: list[str] = field(default_factory=list)  # re-loaded after a device reboot
    keep_resident_mode: str = ""                            # "convenience" | "strict" | "none"
    capabilities: list[str] = field(default_factory=list)    # what this target can do at all
    unsupported_models: list[str] = field(default_factory=list)  # models that cannot run on this target (OS not compatible)
    # The share of the NPU pool that must stay free for the prompt cache
    # and the KV session cache. See CACHE_HEADROOM_PCT.
    cache_headroom_pct: float = CACHE_HEADROOM_PCT
    note: str = ""
    # Whether this target is part of the mesh right now. A target that is
    # not installed - Ollama on a machine without it, LM Studio on a
    # server - stays in the config, so turning it on later is a one-word
    # edit rather than a hunt for what it used to be. But while it is
    # off, the mesh does not probe it, route to it, or count it.
    #
    # True by default, so a config written before this field existed
    # behaves exactly as it did.
    enabled: bool = True

    @property
    def effective_keep_resident_mode(self) -> str:
        """'convenience', 'strict', or 'none'.

        Migration: an existing keep_resident list defaults to 'convenience'.
        An empty list or absent setting defaults to 'none'.
        Never silently defaults to 'strict'.
        """
        mode = (getattr(self, "keep_resident_mode", "") or "").strip().lower()
        if mode in ("convenience", "strict", "none"):
            return mode
        return "convenience" if self.keep_resident else "none"

    # -- credential ------------------------------------------------------
    def key(self) -> str:
        """The credential, from the environment. Never stored in the config."""
        if not self.key_env:
            return ""
        value = os.environ.get(self.key_env, "").strip()
        return value.strip('"').strip("'")

    # -- catalogue -------------------------------------------------------
    def models_url(self) -> str:
        base = self.base_url.rstrip("/")
        if self.kind == "anthropic" and not base.endswith("/v1"):
            # Anthropic-shaped hosts put the model list under /v1, but the
            # chat endpoint is /v1/messages, not /v1/chat/completions.
            return base + "/v1/models"
        return base + "/models"

    def admin(self, path: str) -> str:
        return self.admin_url.rstrip("/") + path

    def chat_url(self) -> str:
        return self.base_url.rstrip("/") + "/chat/completions"

    def is_local(self) -> bool:
        host = self.base_url.split("//", 1)[-1].split("/", 1)[0]
        return host.startswith(("127.", "localhost", "::1", "10.", "192.168."))

# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------

def _ssl_context():
    """An SSL context that trusts the right certificate authorities.

    Python builds vary. A python.org or Homebrew 3.13+ install ships with
    no usable CA store, and then every HTTPS call fails with
    CERTIFICATE_VERIFY_FAILED. Try, in order:

      1. certifi, if it is importable
      2. the well-known macOS and Homebrew bundle paths
      3. the system default store
      4. an unverified context, so one cloud target degrades to "down"
         rather than taking the whole gateway with it
    """
    import ssl

    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        pass

    for path in ("/etc/ssl/cert.pem",
                 "/private/etc/ssl/cert.pem",
                 "/opt/homebrew/etc/openssl@3/cert.pem",
                 "/usr/local/etc/openssl@3/cert.pem"):
        try:
            if os.path.exists(path):
                return ssl.create_default_context(cafile=path)
        except Exception:
            continue

    try:
        ctx = ssl.create_default_context()
        ctx.load_default_certs()
        return ctx
    except Exception:
        pass

    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    except Exception:
        return None

_SSL = _ssl_context()

# A thinking model that exhausts its budget returns empty content and a
# populated reasoning channel. Measured on one appliance: gpt-oss-20b always
# reasons (chat_template_kwargs does not apply to it) and returns nothing
# at max_tokens=64, but answers normally at 512. The Qwen family accepts
# enable_thinking=false and never needs the extra room.
#: How long a caller should wait before asking again when a model is
#: still loading on an appliance. Loading a 48 GB model is measured in
#: minutes, so the answer says "come back", not "give up".
LOADING_RETRY_S = 20

THINKING_BUDGET = 512

def _thinking_starved(resp) -> bool:
    """True when the model reasoned but ran out of room to answer."""
    if not isinstance(resp, dict):
        return False
    choices = resp.get("choices")
    if not choices or not isinstance(choices[0], dict):
        return False
    msg = choices[0].get("message") or {}
    content = (msg.get("content") or "").strip()
    reasoning = (msg.get("reasoning_content") or "").strip()
    return not content and bool(reasoning)

def _request(url: str, bearer: str = "", method: str = "GET",
             body: Any = None, timeout: int = TIMEOUT):
    """Return (status, parsed_body, headers).

    A JSON response is parsed. Anything else is returned as raw bytes.
    Decoding a binary response as text corrupts it - every non-UTF-8 byte
    becomes a replacement character, which silently turns a 118 KB WAV into
    a 214 KB invalid one.
    """
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        if url.startswith("https") and _SSL is not None:
            resp_ctx = urllib.request.urlopen(req, timeout=timeout, context=_SSL)
        else:
            resp_ctx = urllib.request.urlopen(req, timeout=timeout)
        with resp_ctx as resp:
            raw = resp.read()
            status = resp.status
            ctype = (resp.headers.get("Content-Type") or "").lower()
    except urllib.error.HTTPError as e:
        raw = e.read()
        status = e.code
        ctype = (e.headers.get("Content-Type") or "").lower()
    except Exception as e:
        return None, f"{type(e).__name__}: {e}", {}

    if "json" in ctype or raw[:1] in (b"{", b"["):
        try:
            return status, json.loads(raw.decode("utf-8", "replace")), {}
        except Exception:
            pass
    if ctype.startswith("text/") or not ctype:
        return status, raw.decode("utf-8", "replace"), {}
    return status, raw, {}

# --------------------------------------------------------------------------
# catalogue
# --------------------------------------------------------------------------

def _norm_openai_models(payload) -> list[dict]:
    """An OpenAI /v1/models payload, normalized to the mesh's row shape.

    OGAD adds a `kind` field per model (chat, vision, image, speech,
    transcription, grounding_specialist) that is its own routing key.
    """
    if isinstance(payload, dict):
        items = payload.get("data") or payload.get("models") or []
    elif isinstance(payload, list):
        items = payload
    else:
        items = []
    rows = []
    for m in items:
        if isinstance(m, str):
            rows.append({"model_id": m, "status": "available"})
            continue
        if not isinstance(m, dict):
            continue
        mid = m.get("id") or m.get("model_id") or m.get("name")
        if not mid:
            continue
        rows.append({
            "model_id": mid,
            "status": "available",
            "context_window": m.get("context_length") or m.get("context_window"),
            "type": m.get("type") or m.get("task") or "",
            "kind": m.get("kind") or "",
        })
    return rows

def _type_from_modality(mod: str) -> str:
    """A provider's own words for a model's shape, translated.

    OpenRouter describes a model as "text+image+video->text". The panel
    groups models by type and the Tiiny store already uses these names,
    so a provider's vocabulary is translated into the same set rather
    than shown raw.
    """
    mod = (mod or "").strip().lower()
    if not mod:
        return ""
    src, _, dst = mod.partition("->")
    src_set = set(src.split("+"))
    dst_set = set(dst.split("+"))
    if "embeddings" in dst_set or "embeddings" in src_set:
        return "Text Embedding"
    if "image" in dst_set:
        return "Text-to-Image"
    if "audio" in dst_set:
        return "Text-to-Speech"
    if "video" in dst_set:
        return "Text-to-Video"
    if "image" in src_set:
        return "Image-Text-to-Text"
    if "text" in dst_set:
        return "Text Generation"
    return ""

def _type_from_caps(caps) -> str:
    """A type name for a model whose target does not say what it is.

    LMStudio and Ollama serve a bare OpenAI-shaped list - id, object,
    owned_by - with no type at all. The mesh knows what they can do,
    because it classified them, so the browser gets a type from that
    instead of a blank.
    """
    caps = set(caps or [])
    if "embedding" in caps:
        return "Text Embedding"
    if "rerank" in caps:
        return "Text Reranking"
    if "vision" in caps:
        return "Image-Text-to-Text"
    if "image_gen" in caps:
        return "Text-to-Image"
    if "video_gen" in caps:
        return "Text-to-Video"
    if "tts" in caps:
        return "Text-to-Speech"
    if "asr" in caps:
        return "ASR"
    if "music_gen" in caps:
        return "Music Generation"
    if "chat" in caps:
        return "Text Generation"
    return ""

def provider_catalogue(target: Target) -> dict:
    """What the target ITSELF offers, with the allow-list out of the way.

    ``catalogue()`` is the ROUTING view. When a cloud target carries an
    explicit ``models`` list, that list is authoritative and the live
    response is thrown away - right for routing, because the mesh must
    not pick a model the operator did not allow, and wrong for the
    panel, which is where you go to find out what the provider has.
    MiniMax serves ten models and the allow-list names two. OpenRouter
    serves 468 and the allow-list names one.

    The rows come back in the mesh's own shape, so the browser does not
    have to know which kind of target it is looking at.
    """
    if not target.models:
        # nothing is being filtered out, so the routing view IS the
        # provider view
        state = catalogue(target, full=True)
        state["routing"] = [m.get("model_id") for m in (state.get("models") or [])]
        return state

    status, payload, _ = _request(target.models_url(), target.key())
    if status != 200:
        return {"target": target.id, "ok": False, "source": "provider",
                "models": [], "error": f"HTTP {status}",
                "routing": list(target.models)}
    items = (payload.get("data") if isinstance(payload, dict) else payload) or []
    allowed = set(target.models)
    rows = []
    for m in items:
        if isinstance(m, str):
            mid, arch, desc, ctx, price = m, {}, "", None, None
        elif isinstance(m, dict):
            mid = m.get("id") or m.get("model_id")
            arch = m.get("architecture") or {}
            desc = m.get("description") or ""
            ctx = m.get("context_length") or m.get("context_window")
            price = (m.get("pricing") or {}).get("prompt")
        else:
            continue
        if not mid:
            continue
        row = {
            "model_id": mid,
            "status": "available",
            "type": _type_from_modality(arch.get("modality") or "") if isinstance(arch, dict) else "",
            "context_window": ctx,
            "routable": mid in allowed,
        }
        if desc:
            row["description"] = str(desc)[:300]
        if price is not None:
            try:
                row["price"] = "$%.2f/Mtok" % (float(price) * 1e6)
            except Exception:
                pass
        rows.append(row)
    return {"target": target.id, "ok": True, "source": "provider",
            "models": rows, "routing": list(target.models)}

def _norm_tiiny_store(payload, full: bool = False) -> list[dict]:
    """A Tiiny /api/v1/models/online_models payload, normalized.

    The store catalogue is the only place that knows the truth about a Tiiny
    model: whether it is downloaded, how much NPU it wants, how long it takes
    to load, and what it can do. The OpenAI-compatible /v1/models on the same
    box lists only RESIDENT models, which is why the two endpoints disagree.

    ``full`` adds the descriptive fields - the description, the tags, the
    device's own recommendation rank - that a search needs and that the
    catalogue listing does not. They are large, so they are opt-in.
    """
    if isinstance(payload, dict):
        items = payload.get("data") or payload.get("models") or []
    elif isinstance(payload, list):
        items = payload
    else:
        items = []
    rows = []
    for m in items:
        if not isinstance(m, dict):
            continue
        mid = m.get("model_id") or m.get("id")
        if not mid:
            continue
        row = {
            "model_id": mid,
            "status": m.get("status") or "not_downloaded",
            "progress": m.get("progress"),
            "npu_usage": m.get("npu_usage"),
            "context_window": m.get("context_window"),
            "type": m.get("type") or "",
            "params": m.get("params"),
            "capabilities": m.get("capabilities") or [],
            "load_time": m.get("load_time"),
            # The reasoning block, carried through so a client can ask
            # the GATEWAY what a model honours instead of reading the
            # appliance directly.
            "thinking": m.get("thinking") if isinstance(m.get("thinking"), dict) else {},
        }
        if full:
            row.update({
                "name": m.get("name") or "",
                "desc": m.get("desc") or "",
                "tags": m.get("tags") or [],
                "supported": m.get("supported") or [],
                "input": m.get("input") or "",
                "output": m.get("output") or "",
                "is_trend": m.get("is_trend"),
                "recommend_rank": m.get("recommend_rank"),
                "trending_score": m.get("trending_score"),
                "likes": m.get("likes"),
                "downloads": m.get("downloads"),
                "need_update": m.get("need_update"),
            })
        rows.append(row)
    return rows

def catalogue(target: Target, full: bool = False) -> dict:
    """What this target can serve. Never raises."""
    if target.kind == "tiiny":
        status, payload, _ = _request(target.admin("/api/v1/models/online_models"), target.key())
        if status == 200:
            rows = _norm_tiiny_store(payload, full=full)
            return {"target": target.id, "ok": True, "models": rows, "source": "store"}
        # store unreachable: fall back to what is resident right now
        status, payload, _ = _request(target.models_url(), target.key())
        rows = _norm_openai_models(payload) if status == 200 else []
        for r in rows:
            r["status"] = "running"
        return {"target": target.id, "ok": status == 200, "models": rows, "source": "resident"}

    status, payload, _ = _request(target.models_url(), target.key())
    if status != 200:
        return {"target": target.id, "ok": False, "models": [], "error": f"HTTP {status}",
                "source": "models"}
    if target.models:
        # an explicit list is authoritative for a cloud target
        by_id = {r["model_id"]: r for r in _norm_openai_models(payload)}
        rows = []
        for mid in target.models:
            rows.append(by_id.get(mid, {"model_id": mid, "status": "available"}))
        return {"target": target.id, "ok": True, "models": rows, "source": "configured"}
    return {"target": target.id, "ok": True, "models": _norm_openai_models(payload), "source": "models"}

# --------------------------------------------------------------------------
# the mesh
# --------------------------------------------------------------------------

try:
    from . import capabilities as CAP
except ImportError:      # the module is optional; the mesh still works without it
    CAP = None

try:
    from . import find as FIND
except ImportError:      # the module is optional; only /mesh/find needs it
    FIND = None

#: How a placement is ordered, best first. A box that is running the
#: model right now costs nothing; a box that has to evict something to
#: make room costs a resident model; a box that has to download it
#: costs minutes of transfer and the disk it lands on.
_PLACEMENT_ORDER = {"ready": 0, "load": 1, "use": 1, "un-reside": 2,
                    "download": 3, "unavailable": 4}

def _placement_rank(placement: dict) -> tuple:
    """Sort key for placements: cheapest action first, then the tidier box."""
    action = placement.get("action") or "unavailable"
    return (_PLACEMENT_ORDER.get(action, 5), placement.get("target") or "")

# A fallback classification, used when the capabilities module is not
# present. These are the Tiiny catalogue's own `type` strings, measured
# from the device, and OGAD's own `kind` values. Keeping a copy here
# means the mesh never publishes a model it cannot serve just because a
# helper file is missing.
#: The three VISION use cases, and the routing rule for each.
#:
#: From the author, 2026-12-12. This is the product's vision policy, and it
#: supersedes any earlier idea of "vision" as one capability with one
#: preferred model:
#:
#:   1. vision integrated with chat - a screenshot or a PDF dropped into a
#:      chat. "Good enough is good enough." Served by the CHAT model, which
#:      is resident anyway, so the cost is nothing and there is no swap.
#:   2. specialty use cases - OCR, object identification, document layout.
#:      Served by a DISCRETE image-to-text model, loaded for the job.
#:   3. language support - vision in a particular language or script.
#:      Served by a DISCRETE model chosen for that language, loaded for
#:      the job.
#:
#: Cases 2 and 3 are "discrete models that get loaded for that purpose",
#: which is what the load-on-demand and lease machinery exists for. Case 1
#: rides along with the chat model, so it never contends for the pool.
#:
#: The names are the capabilities, so the router can be told which case a
#: job is. See docs/VISION-USE-CASES.md.
VISION_USE_CASES: dict[str, dict] = {
    "vision_context": {
        "number": 1,
        "what": "an image dropped into a chat, for context",
        "served_by": "the resident chat model",
        "loads_a_model": False,
        "requirement": "good enough is good enough",
    },
    "vision_specialty": {
        "number": 2,
        "what": "OCR, object identification, document layout",
        "served_by": "a discrete image-to-text model",
        "loads_a_model": True,
        "requirement": "the right answer, not a good-enough one",
    },
    "vision_language": {
        "number": 3,
        "what": "vision in a particular language or script",
        "served_by": "a discrete model chosen for that language",
        "loads_a_model": True,
        "requirement": "the language is the reason the model was chosen",
    },
}

_FALLBACK_TIINY_TYPES = {
    "ASR": ["asr", "audio_understand"],
    "Image-Text-to-Text": ["chat", "vision"],
    "Image-to-3D": ["three_d"],
    "Image-to-Text": ["ocr", "vision"],
    "Music Generation": ["music_gen"],
    "Text Classification": ["classification"],
    "Text Embedding": ["embedding"],
    "Text Generation": ["chat"],
    "Text Reranking": ["rerank"],
    "Text-to-Image": ["image_gen"],
    "Text-to-Speech": ["tts"],
    "Text-to-Video": ["video_gen"],
}
_FALLBACK_OGAD_KINDS = {
    "chat": ["chat"],
    "vision": ["vision", "chat"],
    "image": ["image_gen"],
    "speech": ["tts"],
    "transcription": ["asr", "audio_understand"],
    "grounding_specialist": ["grounding"],
}

def _with_vision_use_case(caps: list[str], row: dict) -> list[str]:
    """Tag a model with the vision use case it belongs to.

    Cases 1 and 2 come from the device's own `type`, which already draws
    the line the operator drew: a chat model that takes an image is case 1
    (vision in a chat, where good enough is good enough), and a discrete
    image-to-text model is case 2 (a specialist, loaded for the purpose).

    Case 3 - language support - is NOT here. The catalogue says what a
    model IS, not what language it is good at, and inferring that from a
    model id is a guess. It is declared in the config instead.
    """
    if "vision" not in caps:
        return caps
    type_str = row.get("type") or ""
    if type_str == "Image-Text-to-Text":
        tag = "vision_context"
    elif type_str == "Image-to-Text":
        tag = "vision_specialty"
    else:
        return caps
    if tag not in caps:
        caps = list(caps) + [tag]
    return caps


def _classify(row: dict, target: "Target | None" = None) -> list[str]:
    """The capability list for one catalogue row.

    Prefers the device's own metadata. OGAD says what each model is in a
    `kind` field; a Tiiny says it in `type`. Only when the target says
    nothing does the id get a look, and only conservatively.

    The three vision use cases are tagged HERE, because the device's own
    `type` already draws the line between them: a chat model that takes an
    image (`Image-Text-to-Text`) is case 1, and a discrete image-to-text
    model (`Image-to-Text`) is case 2.
    """
    if CAP is not None:
        kind = row.get("kind") or ""
        if kind:
            caps = CAP.classify_ogad(kind, row.get("model_id", ""))
            if caps:
                return _with_vision_use_case(caps, row)
        type_str = row.get("type") or ""
        if type_str:
            caps = CAP.classify_tiiny(type_str, row.get("capabilities") or [],
                                      row.get("model_id", ""))
            if caps:
                return _with_vision_use_case(caps, row)
        # The target's declared capabilities describe the TARGET, not this
        # model - using them here would give every model on the target
        # the target's whole capability list. Classify the model instead.
        return _with_vision_use_case(
            CAP.classify_generic(row.get("model_id", "")), row)

    kind = row.get("kind") or ""
    if kind in _FALLBACK_OGAD_KINDS:
        return _with_vision_use_case(list(_FALLBACK_OGAD_KINDS[kind]), row)
    type_str = row.get("type") or ""
    if type_str in _FALLBACK_TIINY_TYPES:
        return _with_vision_use_case(list(_FALLBACK_TIINY_TYPES[type_str]), row)
    # a generic OpenAI target with no metadata: only guess from an id that
    # is unambiguous. Never guess chat from a name that says otherwise.
    mid = (row.get("model_id") or "").lower()
    if "embed" in mid or mid.startswith("bge-") or "bge-" in mid:
        return ["embedding"]
    if "rerank" in mid:
        return ["rerank"]
    if "whisper" in mid:
        return ["asr"]
    if "tts" in mid or "speech" in mid:
        return ["tts"]
    # no usable metadata: assume chat, which is the safe default because
    # the chat route is the one every target implements
    return ["chat"]

def embed_dimension(model_id: str) -> int | None:
    """The measured embedding dimension for a model, if it is known.

    The dimension is part of the contract: a RAG index built against
    1024-dim vectors breaks silently if the route shifts to a 384-dim
    model. Sourced from the capabilities module, which carries the
    measured numbers.
    """
    if CAP is None:
        return None
    try:
        return CAP.embed_dimension(model_id)
    except Exception:
        return None

class Mesh:
    """Every target, one catalogue, and the routing rules over them."""

    def __init__(self, targets: Iterable[Target], defaults: dict | None = None,
                 policy: dict | None = None, config_path: str = ""):
        self.targets = list(targets)
        self.by_id = {t.id: t for t in self.targets}
        # capability -> the mesh_id that serves it when the caller does
        # not name a model. e.g. {"embedding": "ollama/bge-m3:latest"}
        self.defaults = dict(defaults or {})
        # capability -> {"primary": ..., "secondary": ...}. This is the
        # STATIC, USER-DECLARED policy: what the user chose, not what a
        # priority order worked out to be.
        self.policy = dict(policy or {})
        self.config_path = config_path or str(DEFAULT_CONFIG)
        self.raw: dict = {}
        # Caches for the two slow reads. The store catalogue and the disk
        # figures both change slowly and both cost a round trip to every
        # appliance, so they are held briefly rather than re-read on
        # every question.
        self._storage_cache: tuple | None = None
        self._find_cache: tuple | None = None
        # The model catalogue is the third slow read. It is the most
        # expensive one: every appliance's full store, and the answer is
        # the same for the whole of a snapshot. So it is held briefly,
        # and one snapshot pays for one fetch instead of one per
        # question asked of it.
        self._catalogue_cache: tuple | None = None
        # The provider view has its own cache: OpenRouter's list is 468
        # models and the panel polls.
        self._provider_cache: dict = {}
        # The identity of the caller on whose behalf this mesh is routing.
        # Set by the gateway from the request's agent header. It decides
        # whether a reserved Tiiny may be used: the holder may, and nobody
        # else may.
        self.agent: str = ""
        # The lease store: (target, model, caller) -> { "borrowed": true/false,
        # "resident_set": [...], "expiry": timestamp }. When a caller borrows
        # a model for a multi-turn job, the lease keeps it resident for a
        # configurable TTL (default 300 s) instead of unloading it on every
        # request. A lease is per (target, model, caller) so two agents do
        # not share one.
        self._leases: dict[tuple, dict] = {}
        # Lease TTL in seconds; configurable via a _DEFAULT_LEASE attribute
        # on Mesh instances (default 300).
        self._default_lease: int = 300
        # The set of (target, model) pairs the mesh has seen fail to start.
        # A refusal from the appliance (not a timeout, not a busy box) is
        # permanent: re-downloading 48 GB to learn the same thing is the
        # expensive mistake to avoid. The shape is {(target_id, model_id): {
        #   "refusal": <reason string from the appliance>,
        #   "timestamp": <time.time() when the failure was recorded>,
        # }}. This is in-process only; it survives as long as the gateway
        # is up, which is the same window as the catalogue cache.
        # The targets the config lists but has switched off. Kept so the
        # panel and the doctor can say "you have Ollama configured but it
        # is off" rather than making the user remember what they wrote.
        self.disabled_targets: list[str] = []

    # -- construction ----------------------------------------------------
    @classmethod
    def load(cls, path: os.PathLike | str | None = None) -> "Mesh":
        p = Path(path if path is not None else default_config_path()).expanduser()
        if not p.exists():
            raise FileNotFoundError(f"no mesh config at {p}")
        try:
            raw = json.loads(p.read_text())
        except json.JSONDecodeError as e:
            raise ValueError(
                f"the mesh config at {p} is not valid JSON: {e}") from None
        # Load the credentials this config names, plus the mesh's own. Not
        # the whole env file - see load_env.
        wanted = set(MESH_ENV_NAMES)
        for spec in (raw.get("targets") or {}).values():
            if isinstance(spec, dict) and spec.get("key_env"):
                wanted.add(str(spec["key_env"]))
        load_env(names=wanted)
        targets = []
        disabled: list[str] = []
        for tid, spec in (raw.get("targets") or {}).items():
            if not isinstance(spec, dict):
                raise ValueError(
                    f"target {tid!r} in {p} must be an object, not "
                    f"{type(spec).__name__}")
            spec = dict(spec)
            spec["id"] = tid
            try:
                target = Target(**spec)
            except TypeError as e:
                raise ValueError(
                    f"target {tid!r} in {p} has a bad field: {e}") from None
            if not target.enabled:
                # A target the user has switched off is not part of the
                # mesh. It stays in the config, so turning it back on is
                # one word of edit, but nothing here will probe it, route
                # to it, or count it.
                disabled.append(tid)
                continue
            targets.append(target)
        mesh = cls(targets, raw.get("defaults"), raw.get("policy"), str(p))
        mesh.raw = raw
        mesh.disabled_targets = disabled
        return mesh

    # -- capability routing ----------------------------------------------
    def resolve_capability(self, capability: str, model: str = "") -> tuple:
        """(target, upstream_model_id, how) for a capability request.

        The POLICY is static and user-declared: the config says which
        target is primary for each capability and which is the fallback.
        That is what the user edits; nothing here is computed from
        priorities at request time.

        Order of preference:
          1. a model the caller named
          2. the policy's primary for this capability
          3. the policy's secondary
          4. the legacy `defaults` map
          5. the best-ranked target that can serve it
        """
        if model:
            t, up, how = self.resolve(model)
            if t is not None:
                return t, up, how

        for slot in ("primary", "secondary"):
            entry = (self.policy.get(capability) or {}).get(slot)
            if not entry:
                continue
            target, upstream = self._resolve_entry(entry, capability)
            if target is not None:
                return target, upstream, f"policy:{slot}"

        default = self.defaults.get(capability)
        if default:
            target, upstream = self._resolve_entry(default, capability)
            if target is not None:
                return target, upstream, "default"

        candidates = [r for r in self.by_capability(capability)
                      if self.by_id[r["target"]].kind != "tiiny"
                      or r.get("status") in ("running", "downloaded")]
        if candidates:
            best = candidates[0]
            return (self.by_id[best["target"]], best["target_model_id"], "capability")
        return None, model or capability, "unavailable"

    def _resolve_entry(self, entry: str, capability: str = "") -> tuple:
        """Turn a policy entry into (target, upstream_model_id).

        An entry is either a mesh_id ("target/model"), a bare target id
        ("ogad"), or a bare model id that only one target serves.

        A bare target id needs the capability to pick the right model on
        it: "ogad" for image_gen means the image model, not the chat one
        that happens to be listed first.
        """
        if "/" in entry:
            tid, _, upstream = entry.partition("/")
            if tid in self.by_id:
                return self.by_id[tid], upstream
        if entry in self.by_id:
            target = self.by_id[entry]
            rows = [r for r in self.catalogue() if r["target"] == entry
                    and r.get("status") in ("running", "downloaded", "available")]
            if capability:
                serving = [r for r in rows
                           if capability in (r.get("capabilities") or [])]
                if serving:
                    # prefer one that is already running
                    serving.sort(key=lambda r: 0 if r.get("status") == "running" else 1)
                    return target, serving[0]["target_model_id"]
            if rows:
                return target, rows[0]["target_model_id"]
            return target, ""
        row = self.by_mesh_id(entry)
        if row:
            return self.by_id[row["target"]], row["target_model_id"]
        return None, entry

    def keep_resident_state(self) -> dict:
        """The keep-resident feature whole: the switch AND the per-box lists.

        They are one feature, so they are read together. A list with the
        switch off restores nothing, and an operator who cannot see that
        will conclude the feature is broken.
        """
        enabled = bool(self.raw.get("auto_restore", AUTO_RESTORE_DEFAULT))
        targets: dict[str, dict] = {}
        for t in self.targets:
            if t.kind != "tiiny":
                continue
            targets[t.id] = {
                "models": list(t.keep_resident),
                "mode": t.effective_keep_resident_mode,
                "note": t.note,
            }
        if enabled:
            active_entries = [
                f"{k} [{v['mode']}]: {', '.join(v['models'])}"
                for k, v in targets.items() if v["models"] and v["mode"] != "none"
            ]
            effect = ("the gateway re-loads these models at startup: "
                      + (", ".join(active_entries)
                         or "no target has a keep_resident model configured"))
        else:
            effect = ("the restore switch is OFF, so nothing is re-loaded; "
                      "the lists below are what WOULD be re-loaded")
        return {
            "enabled": enabled,
            "switch": "auto_restore",
            "targets": targets,
            "description": KEEP_RESIDENT_DESCRIPTION,
            "effect": effect,
        }

    def _sibling_config(self) -> Path | None:
        """The other estate config on this machine, if there is one.

        Two gateways serve this estate: the loopback one on
        `config.json` and the LAN one on `config-lan.json`. They are two
        files holding the same estate, and a setting written in one
        panel and not the other means **the panel answers differently
        depending on which address you opened** - which is the worst kind
        of disagreement, because both answers look right.

        So a mesh-level variable - the switch, a keep-resident list - is
        written to BOTH, and the answer names the files it touched.
        """
        p = Path(self.config_path).expanduser()
        if p.name == "config.json":
            sib = p.with_name("config-lan.json")
        elif p.name == "config-lan.json":
            sib = p.with_name("config.json")
        else:
            return None
        return sib if sib.exists() and sib != p else None

    def _write_sibling(self, mutate) -> list[str]:
        """Apply the same change to the sibling config. Returns the files written."""
        sib = self._sibling_config()
        if sib is None:
            return []
        try:
            raw = json.loads(sib.read_text())
        except Exception:
            return []
        try:
            mutate(raw)
        except Exception:
            return []
        try:
            shutil.copy2(sib, sib.with_suffix(sib.suffix + ".bak"))
            sib.write_text(json.dumps(raw, indent=2) + "\n")
        except Exception:
            return []
        return [str(sib)]

    def _keep_resident_check(self, target: Target, wanted: list[str]) -> dict:
        """What this appliance can and cannot do with this list.

        Three questions, and they are different questions:

          * **Can the box run the model at all?** Its operating system may
            not support it. That is a fact about the appliance, and a list
            that can never restore is a broken setting - so it is refused.
          * **Did the model run when it was tried?** The catalogue says
            `runnable: false`. That is an observation, and one attempt is
            not a verdict, so it is reported rather than refused.
          * **Is the model even on the box?** It may have to be fetched,
            and a 48 GB download is a surprise worth naming.

        The capacity question is answered here too, before restore time:
        the weights plus the cache headroom have to fit, or the restore
        will skip what does not fit and the operator will only find out
        from a failed restore.
        """
        unsupported: list[str] = []
        not_runnable: list[str] = []
        not_in_store: list[str] = []
        weights = 0.0
        known = False
        # The unsupported check comes FIRST, and deliberately so: it is a
        # fact the mesh already holds, and it must not depend on the
        # appliance answering. A catalogue call that fails would
        # otherwise swallow the one refusal that is certain.
        declared = set(target.unsupported_models or [])
        unsupported = [mid for mid in wanted if mid in declared]
        checkable = [mid for mid in wanted if mid not in declared]
        try:
            store = catalogue(target)
            rows = store.get("models") or []
            by_id = {r.get("model_id"): r for r in rows}
            for mid in checkable:
                row = by_id.get(mid)
                if row is None:
                    # Not even in the STORE's catalogue. The restore would
                    # have to fetch it whole.
                    not_in_store.append(mid)
                    continue
                known = True
                # The catalogue lists every model the STORE carries, on
                # every box. Being listed is not being here: the row's own
                # status is the evidence of what THIS box holds. Treating
                # "listed" as "on the box" is how a 48 GB download surprise
                # gets called "confirmed".
                status = (row.get("status") or "").lower()
                if status == "not_downloaded":
                    # The store carries it; this box does not.
                    not_in_store.append(mid)
                    continue
                if status not in ("running", "downloaded", "pending",
                                  "loading", "available"):
                    # A status the mesh does not recognise. Say so; do not
                    # count it as present and do not guess.
                    not_runnable.append(mid)
                    continue
                if self._failed_start(target.id, mid):
                    not_runnable.append(mid)
                    continue
                try:
                    weights += float(row.get("npu_usage") or 0)
                except (TypeError, ValueError):
                    pass
        except Exception:
            # The appliance cannot be asked right now. Say so; do not
            # pretend the list was checked.
            not_in_store = list(checkable)
            known = False
        needed = weights + CACHE_HEADROOM_PCT
        return {
            "unsupported": unsupported,
            "not_runnable": not_runnable,
            "not_in_the_store": not_in_store,
            "capacity": {
                "weights_pct": round(weights, 1),
                "headroom_pct": CACHE_HEADROOM_PCT,
                "needed_pct": round(needed, 1),
                "fits": known and needed <= 100.0,
                "known": known,
                "detail": ("the weights are %.0f%% of the NPU and the caches "
                           "need %.0f%% more, so this list needs %.0f%% of a "
                           "pool that has 100%%"
                           % (weights, CACHE_HEADROOM_PCT, needed)),
            },
        }

    def set_keep_resident(self, target_id: str, models: list[str],
                          mode: str | None = None) -> dict:
        """Set the models one appliance keeps resident, and its eviction mode.

        A narrow write, on purpose: the panel changes ONE box's list, and a
        whole-config write for that would be a foot-gun - every other key
        would have to be sent back perfectly or it would be lost. So this
        rewrites the one target's list in the config file and leaves
        everything else exactly as it was.

        The model is checked against the appliance's own catalogue, and a
        model the box does not have is reported rather than refused: the
        restore may well be able to download it, and the restore path
        reports per model anyway. But the operator is told, because a
        keep_resident model that has to be fetched is a 48 GB surprise.
        """
        tid = str(target_id or "").strip()
        if not tid:
            return {"ok": False, "error": "target is required"}
        target = self.by_id.get(tid)
        if target is None:
            return {"ok": False, "error": f"no target named {tid!r}"}
        if target.kind != "tiiny":
            return {"ok": False,
                    "error": f"{tid} is not an appliance; only an appliance keeps models resident"}
        if not isinstance(models, list):
            return {"ok": False, "error": "models must be a list"}
        wanted: list[str] = []
        for m in models:
            if not isinstance(m, str) or not m.strip():
                return {"ok": False, "error": "each model must be a non-empty string"}
            mid = m.strip()
            if mid not in wanted:
                wanted.append(mid)

        chosen_mode = None
        if mode is not None:
            clean_mode = str(mode).strip().lower()
            if clean_mode not in ("convenience", "strict", "none"):
                return {"ok": False,
                        "error": "mode must be one of: 'convenience', 'strict', 'none'"}
            chosen_mode = clean_mode
            if chosen_mode == "none":
                wanted = []
        else:
            chosen_mode = target.effective_keep_resident_mode

        # Checked BEFORE the write, not after it. A model the appliance
        # can never run is refused outright, because a keep_resident list
        # that can never restore is a setting that only ever fails, and
        # the operator would find out from a failed restore at 3am.
        check = self._keep_resident_check(target, wanted)
        if check["unsupported"]:
            return {"ok": False,
                    "error": ("%s cannot run on %s: this appliance's operating "
                              "system does not support it"
                              % (", ".join(check["unsupported"]), tid)),
                    "unsupported": check["unsupported"],
                    "state": self.keep_resident_state()}

        p = Path(self.config_path).expanduser()
        try:
            raw = json.loads(p.read_text())
        except Exception as e:
            return {"ok": False, "error": f"cannot read {p}: {e}"}
        targets = raw.get("targets")
        if not isinstance(targets, dict) or tid not in targets:
            return {"ok": False, "error": f"no target named {tid!r} in the config"}
        spec = dict(targets[tid])
        spec["keep_resident"] = wanted
        if chosen_mode:
            spec["keep_resident_mode"] = chosen_mode
        targets[tid] = spec
        raw["targets"] = targets
        try:
            backup = p.with_suffix(p.suffix + ".bak")
            shutil.copy2(p, backup)
            p.write_text(json.dumps(raw, indent=2) + "\n")
        except Exception as e:
            return {"ok": False, "error": f"cannot write {p}: {e}"}
        self.raw = raw
        # adopt it, so the next request uses what was just saved
        rebuilt = []
        for name, sp in (raw.get("targets") or {}).items():
            sp = dict(sp); sp["id"] = name
            try:
                rebuilt.append(Target(**sp))
            except Exception:
                pass
        self.targets = rebuilt
        self.by_id = {t.id: t for t in rebuilt}

        def _mutate(doc):
            t_entry = doc.setdefault("targets", {}).setdefault(tid, {})
            t_entry["keep_resident"] = wanted
            if chosen_mode:
                t_entry["keep_resident_mode"] = chosen_mode

        written = [str(p)] + self._write_sibling(_mutate)

        # What was warned about, said plainly. The write HAPPENED - the
        # operator asked for it - but the warnings travel with the answer,
        # so the panel can show them instead of leaving the first signal
        # to a failed restore.
        warnings: list[str] = []
        if check["not_in_the_store"]:
            warnings.append(
                "not on %s yet: %s - the restore will have to download "
                "it first" % (tid, ", ".join(check["not_in_the_store"])))
        if check["not_runnable"]:
            # The REASON, not a guess. "Refused when last tried" and "the
            # status was not one the mesh understands" are different
            # facts, and only one of them is the appliance saying no.
            warnings.append(
                "not proven on %s: %s - one attempt is not a verdict, so "
                "check the reason before treating it as refused"
                % (tid, ", ".join(check["not_runnable"])))
        cap = check["capacity"]
        if cap["known"] and not cap["fits"]:
            warnings.append(
                "the list does not fit: %s - the restore will skip what "
                "does not fit" % cap["detail"])
        if not cap["known"]:
            warnings.append(
                "the appliance could not be asked about capacity, so this "
                "list is saved unverified")

        confirmed = [m for m in wanted
                     if m not in check["not_in_the_store"]
                     and m not in check["not_runnable"]
                     and m not in check["unsupported"]]

        return {
            "ok": True,
            "target": tid,
            "written": written,
            "keep_resident": wanted,
            "confirmed": confirmed,
            "not_in_the_store": check["not_in_the_store"],
            "not_runnable": check["not_runnable"],
            "capacity": cap,
            "warnings": warnings,
            "state": self.keep_resident_state(),
            "note": ("the restore switch is OFF, so this list does nothing "
                     "until it is on" if not self.raw.get("auto_restore", AUTO_RESTORE_DEFAULT)
                     else ""),
        }

    def save_config(self, doc: dict) -> dict:
        """Write a whole new config, validated first.

        The config is the user's: they edit it in the dashboard and it has
        to survive a restart. A bad edit is rejected rather than written,
        because a config that cannot be parsed takes every target down.
        """
        if not isinstance(doc, dict):
            return {"ok": False, "error": "the config must be an object"}
        raw_targets = doc.get("targets")
        if not isinstance(raw_targets, dict) or not raw_targets:
            return {"ok": False, "error": "the config needs at least one target"}

        # build it in a scratch mesh first: Target() validates each field
        # and reports the offending target by name
        try:
            built = []
            for tid, spec in raw_targets.items():
                if not isinstance(spec, dict):
                    return {"ok": False, "error": f"target {tid!r} must be an object"}
                spec = dict(spec)
                spec["id"] = tid
                built.append(Target(**spec))
        except TypeError as e:
            return {"ok": False, "error": str(e)}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}"}

        policy = doc.get("policy")
        if policy is not None and not isinstance(policy, dict):
            return {"ok": False, "error": "policy must be an object"}
        defaults = doc.get("defaults")
        if defaults is not None and not isinstance(defaults, dict):
            return {"ok": False, "error": "defaults must be an object"}

        path = Path(self.config_path).expanduser()
        try:
            existing = json.loads(path.read_text()) if path.exists() else {}
        except Exception:
            existing = {}
        if not isinstance(existing, dict):
            existing = {}
        existing["targets"] = raw_targets
        if policy is not None:
            existing["policy"] = policy
        if defaults is not None:
            existing["defaults"] = defaults
        self.raw = existing

        tmp = path.with_suffix(path.suffix + ".tmp")
        try:
            tmp.write_text(json.dumps(existing, indent=2) + "\n")
            os.replace(tmp, path)
        except Exception as e:
            try:
                tmp.unlink()
            except OSError:
                pass
            return {"ok": False, "error": f"cannot write {path}: {e}"}

        # adopt it, so the next request uses what was just saved
        self.targets = built
        self.by_id = {t.id: t for t in built}
        if policy is not None:
            self.policy = policy
        if defaults is not None:
            self.defaults = defaults
        return {"ok": True, "config": {"targets": raw_targets,
                                       "policy": self.policy,
                                       "defaults": self.defaults}}

    # -- the user's own background graphic --------------------------------
    def background_file(self) -> Path:
        return Path(os.path.expanduser(
            "~/.hermes/mesh/background")).with_suffix(".img")

    def set_background(self, data: bytes, ext: str = ".img") -> dict:
        """Store the user's background graphic."""
        p = self.background_file()
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
            os.chmod(p, 0o600)
        except Exception as e:
            return {"ok": False, "error": f"cannot write the background: {e}"}
        # remember it in the config, so the dashboard finds it after a restart
        try:
            raw = json.loads(Path(self.config_path).expanduser().read_text())
            raw["ui"] = {**(raw.get("ui") or {}), "background_image": str(p)}
            Path(self.config_path).expanduser().write_text(json.dumps(raw, indent=2) + "\n")
            self.raw = raw
        except Exception:
            pass
        return {"ok": True, "size": len(data), "path": str(p),
                "background_url": f"/ui/background"}

    def clear_background(self) -> dict:
        p = self.background_file()
        try:
            if p.exists():
                p.unlink()
        except Exception as e:
            return {"ok": False, "error": f"cannot remove the background: {e}"}
        try:
            cfg = Path(self.config_path).expanduser()
            raw = json.loads(cfg.read_text())
            if raw.get("ui"):
                raw["ui"].pop("background_image", None)
                cfg.write_text(json.dumps(raw, indent=2) + "\n")
            self.raw = raw
        except Exception:
            pass
        return {"ok": True, "background_url": None}

    def policy_for(self, capability: str) -> dict:
        """The declared policy for a capability, with both slots resolved."""
        entry = self.policy.get(capability) or {}
        out = {}
        for slot in ("primary", "secondary"):
            value = entry.get(slot)
            if not value:
                out[slot] = None
                continue
            target, upstream = self._resolve_entry(value, capability)
            out[slot] = {
                "entry": value,
                "target": target.id if target else None,
                "model": upstream or None,
            }
        return out

    def auto_restore_state(self) -> dict:
        """The auto_restore setting, as an operator sees it.

        One method so the panel, the API and the doctor cannot drift apart
        about what the switch means or what it is currently set to.
        """
        enabled = bool(self.raw.get("auto_restore", AUTO_RESTORE_DEFAULT))
        targets = [t.id for t in self.targets if getattr(t, "keep_resident", None)]
        if enabled:
            effect = ("at startup the gateway re-loads the keep_resident models on: "
                      + (", ".join(targets) if targets else "no target (none has keep_resident)"))
        else:
            effect = ("the gateway leaves the appliances alone at startup; "
                      "after a reboot their routes 404 until a model is loaded")
        return {
            "enabled": enabled,
            "default": AUTO_RESTORE_DEFAULT,
            "targets": targets,
            "description": AUTO_RESTORE_DESCRIPTION,
            "effect": effect,
        }

    def set_auto_restore(self, enabled) -> dict:
        """Write `auto_restore` back to the config file, in place.

        The config is the user's: a change made in the panel has to survive
        a restart, and every other key has to come through untouched. The
        file is backed up first, because the one thing worse than a wrong
        setting is a config that cannot be parsed.

        `enabled` must be a real boolean. `bool("false")` is True, so a
        client that sent the STRING "false" would turn the restore ON when
        it meant to turn it off - and the switch decides whether the
        estate re-loads itself after a reboot. A value that is not a
        boolean is refused rather than guessed at.
        """
        if not isinstance(enabled, bool):
            return {"ok": False,
                    "error": "auto_restore must be true or false, not %r"
                             % (enabled,)}
        p = Path(self.config_path).expanduser()
        try:
            raw = json.loads(p.read_text())
        except Exception as e:
            return {"ok": False, "error": f"cannot read {p}: {e}"}
        raw["auto_restore"] = enabled
        try:
            backup = p.with_suffix(p.suffix + ".bak")
            shutil.copy2(p, backup)
            p.write_text(json.dumps(raw, indent=2) + "\n")
        except Exception as e:
            return {"ok": False, "error": f"cannot write {p}: {e}"}
        self.raw = raw
        written = [str(p)] + self._write_sibling(
            lambda doc: doc.__setitem__("auto_restore", enabled))
        return {"ok": True, "auto_restore": self.auto_restore_state(),
                "written": written}

    def set_policy(self, capability: str, primary=None, secondary=None) -> dict:
        """Write the policy back to the config file.

        The policy is static and user-configurable, so a change made in
        the UI has to survive a restart. The config is rewritten in place,
        keeping every other key exactly as it was.

        For each slot: None means leave it alone, a string sets it, and an
        empty string CLEARS it. Without that distinction the operator
        cannot unset a route - which they need to do, because "no
        fallback" and "this box is the fallback" are different answers.
        """
        p = Path(self.config_path).expanduser()
        try:
            raw = json.loads(p.read_text())
        except Exception as e:
            return {"ok": False, "error": f"cannot read {p}: {e}"}
        policy = raw.get("policy") or {}
        entry = dict(policy.get(capability) or {})
        if primary is not None:
            entry["primary"] = primary
        if secondary is not None:
            entry["secondary"] = secondary
        entry = {k: v for k, v in entry.items() if v}
        if entry:
            policy[capability] = entry
        else:
            policy.pop(capability, None)
        raw["policy"] = policy
        self.raw = raw
        try:
            backup = p.with_suffix(p.suffix + ".bak")
            shutil.copy2(p, backup)
            p.write_text(json.dumps(raw, indent=2) + "\n")
        except Exception as e:
            return {"ok": False, "error": f"cannot write {p}: {e}"}
        self.policy = policy
        return {"ok": True, "capability": capability, "policy": policy}

    # -- catalogue -------------------------------------------------------
    def provider_catalogue(self, target_id: str, ttl: float = 300.0) -> dict:
        """The provider view for one target: every model it offers.

        Cached, because the count goes into the dashboard snapshot and
        OpenRouter's list is 468 models long. The rows themselves are
        only fetched when the Models tab asks for them.
        """
        target = next((t for t in self.targets if t.id == target_id), None)
        if target is None:
            return {"ok": False, "error": "no target %s" % target_id,
                    "target": target_id, "models": []}
        now = time.time()
        cached = self._provider_cache.get(target_id)
        if cached is not None and now - cached[0] < ttl:
            return cached[1]
        if not target.models:
            # No allow-list, so nothing is being filtered out and the
            # routing view IS the provider view. The mesh's own
            # catalogue already holds the rows, and it is cached - the
            # store catalogue is a big read and must not happen on
            # every snapshot.
            rows = [r for r in self.catalogue() if r.get("target") == target.id]
            try:
                from . import manifest as _manifest
                for row in rows:
                    if not row.get("category"):
                        row["category"] = _manifest.category_of(row.get("model_id", ""))
            except Exception:
                pass
            for row in rows:
                if not row.get("capabilities"):
                    row["capabilities"] = _classify(row, target)
                if not row.get("type"):
                    row["type"] = _type_from_caps(row.get("capabilities"))
            state = {"target": target.id, "ok": True, "source": "catalogue",
                     "models": rows,
                     "routing": [r.get("model_id") for r in rows]}
        else:
            state = provider_catalogue(target)
            for row in state.get("models") or []:
                if not row.get("capabilities"):
                    row["capabilities"] = _classify(row, target)
                if not row.get("type"):
                    row["type"] = _type_from_caps(row.get("capabilities"))
        self._provider_cache[target_id] = (now, state)
        return state

    def _capabilities_for(self, model: dict, target: Target) -> list[str]:
        """A model's capabilities, plus the DECLARED vision language case.

        Cases 1 and 2 of the vision policy come from the device's own
        `type` and are added by `_classify`. Case 3 - language support -
        cannot be: the catalogue says what a model IS, not what language it
        is good at, and inferring that from a model id is a guess.

        So it is declared, in the config:

            "vision_language_models": {
              "arabic":  "Qwen/Qwen3.8-27B-heretic-ara-Turbo",
              "italian": "gemma/gemma-4-26B-A4B-it"
            }

        A declared language model is a model that was chosen for its
        language, which is exactly the case-3 job: a specialist, loaded for
        the purpose, not a resident chat model.
        """
        caps = _classify(model, target)
        declared = self.raw.get("vision_language_models") or {}
        if not declared:
            return caps
        mid = model.get("model_id") or ""
        for language, chosen in declared.items():
            if not chosen:
                continue
            if mid == chosen or mid.endswith("/" + chosen) or mid == str(chosen):
                if "vision" in caps and "vision_language" not in caps:
                    caps = list(caps) + ["vision_language"]
                    caps.append("vision_language:" + str(language))
                break
        return caps

    def catalogue(self, full: bool = False, ttl: float = 20.0) -> list[dict]:
        """Every model every target can serve, one row each, target tagged.

        ``full`` adds the descriptive fields a search needs - the
        description, the tags, the device's own recommendation rank.

        The result is cached briefly. The dashboard's snapshot asks the
        same question several times - once for the rows, and again for
        every policy entry that names a bare target - and each of those
        used to cost a round trip to every appliance. One snapshot now
        pays for one fetch.

        The cache is a tuple of (when, rows) rather than a bare list, so
        a caller that mutates the rows it gets back cannot corrupt the
        copy the next caller reads.
        """
        now = time.time()
        if (self._catalogue_cache is not None
                and now - self._catalogue_cache[0] < ttl):
            return list(self._catalogue_cache[1])
        rows = []
        for t in self.targets:
            info = catalogue(t, full=full)
            for m in info["models"]:
                row = dict(m)
                row["target"] = t.id
                # the TARGET's kind lives in target_kind: the row's own
                # `kind` is what the device said about THIS model, and
                # overwriting it loses the only routing key OGAD gives
                row["target_kind"] = t.kind
                row["target_model_id"] = m["model_id"]
                row["mesh_id"] = f"{t.id}/{m['model_id']}"
                row["capabilities"] = self._capabilities_for(m, t)
                row["routable"] = self._routable(t, row)
                row["runnable"] = self._runnable(t, row)
                row["runnable_reason"] = self._runnable_reason(t, row)
                rows.append(row)
        self._catalogue_cache = (now, list(rows))
        return rows

    # -- disk ------------------------------------------------------------
    def storage(self, target_id: str = "", ttl: float = 60.0) -> dict:
        """Disk usage per appliance. Never raises.

        The device publishes this at /api/v1/sys/storage: total, used and
        remaining bytes, plus a per-category breakdown. Only the Tiiny
        appliances have one; the other targets have no disk of their own
        and are reported as such rather than omitted, so a caller can
        tell "no disk" from "not asked".
        """
        now = time.monotonic()
        if FIND is None:
            return {"ok": False, "error": "the find module is not available"}
        if (self._storage_cache is not None
                and now - self._storage_cache[0] < ttl):
            data = self._storage_cache[1]
        else:
            data = {}
            for t in self.targets:
                if t.kind != "tiiny":
                    data[t.id] = {"ok": False, "target": t.id,
                                  "error": f"{t.kind} target has no appliance disk"}
                    continue
                data[t.id] = FIND.storage_for(t, _request)
            self._storage_cache = (now, data)

        if target_id:
            return data.get(target_id) or {"ok": False, "target": target_id,
                                           "error": f"no target {target_id}"}
        return data

    # -- find ------------------------------------------------------------
    def find(self, query: str, type_filter: str = "", limit: int = 8,
             ttl: float = 30.0) -> dict:
        """Models that can do a described job, and what each would take.

        Two questions, kept apart on purpose. The score says how well a
        model fits the WORDS. The placement says what it would cost to
        RUN it - the NPU headroom beside what is already resident, and
        the disk left for the weights. A model that fits the words
        perfectly and cannot be placed is reported with that said
        plainly, rather than hidden.
        """
        now = time.monotonic()
        if FIND is None:
            return {"query": query, "error": "the find module is not available",
                    "terms": [], "hints": {}, "total": 0, "candidates": []}
        if (self._find_cache is not None
                and now - self._find_cache[0] < ttl
                and self._find_cache[1].get("query") == query
                and self._find_cache[1].get("type_filter") == type_filter):
            out = dict(self._find_cache[1])
            out["cached"] = True
            return out

        qterms = FIND.terms(query)
        hints = FIND.hints_for(query)
        # Vision use case 3: a declared language implies the language
        # specialist. The language NAMES come from the config, not from a
        # hardcoded list - which languages the estate covers is a decision,
        # not a constant, and it is the same declaration that tags the
        # models.
        for language in (self.raw.get("vision_language_models") or {}):
            name = str(language or "").strip()
            if name and name.lower() in (query or "").lower():
                caps = list(hints.get(name) or [])
                if "vision_language" not in caps:
                    caps.append("vision_language")
                hints[name] = caps

        rows = self.catalogue(full=True)
        storage = self.storage()

        by_target: dict[str, list[dict]] = {}
        for row in rows:
            by_target.setdefault(row["target"], []).append(row)

        incumbents = {tid: FIND.incumbent_npu(trows) for tid, trows in by_target.items()}

        # one entry per model, not per box: a model is a model, and which
        # box it would run on is a property of the placement.
        merged: dict[str, dict] = {}
        for row in rows:
            mid = row["model_id"]
            score, why = FIND.score_model(row, qterms, hints)
            entry = merged.get(mid)
            if entry is None:
                entry = {
                    "model_id": mid,
                    "name": row.get("name") or "",
                    "type": row.get("type") or "",
                    "capabilities": row.get("capabilities") or [],
                    "npu_usage": row.get("npu_usage"),
                    "context_window": row.get("context_window"),
                    "load_time": row.get("load_time"),
                    "recommend_rank": row.get("recommend_rank"),
                    "desc": (row.get("desc") or "")[:400],
                    "score": round(score, 2),
                    "why": why,
                }
                merged[mid] = entry
            elif score > entry["score"]:
                # the same model is described slightly differently on each
                # box; the best description wins
                entry["score"] = round(score, 2)
                entry["why"] = why

        for mid, entry in merged.items():
            placements = []
            for row in rows:
                if row["model_id"] != mid:
                    continue
                tid = row["target"]
                placements.append(FIND.placement(
                    self.by_id[tid], row, incumbents.get(tid, 0),
                    storage.get(tid), by_target.get(tid, [])))
            placements.sort(key=_placement_rank)
            entry["placements"] = placements
            entry["best_placement"] = placements[0] if placements else None

        candidates = [e for e in merged.values() if e["score"] > 0]
        candidates.sort(key=lambda e: (-e["score"], e["model_id"]))
        if type_filter:
            wanted = type_filter.lower()
            candidates = [e for e in candidates
                          if wanted in (e["type"] or "").lower()]
        candidates = candidates[:max(1, limit)]

        out = {
            "query": query,
            "terms": qterms,
            "hints": {k: v for k, v in hints.items()},
            "total": len(candidates),
            "candidates": candidates,
            "cached": False,
        }
        self._find_cache = (now, out)
        return out

    def _routable(self, target: "Target", row: dict) -> bool:
        """Can this target actually serve this model for this capability?

        A Tiiny serves only what is resident, but the mesh can load a
        downloaded model on demand - so a downloaded chat model is
        routable, just slower. A model that is not downloaded is not.

        A non-Tiiny target serves whatever its /v1/models lists, but only
        for the capabilities that target actually implements.
        """
        caps = row.get("capabilities") or []
        # the chat catalogue is for chat. An embedding model, an ASR model
        # or a reranker goes through its own endpoint, so publishing it
        # here is a lie a client will discover as a hard error.
        if not ("chat" in caps or "vision" in caps):
            return False
        if target.kind == "tiiny":
            # resident serves now; downloaded needs a load, which the
            # mesh can do - so both are routable
            return row.get("status") in ("running", "downloaded")
        return row.get("status") == "available"

    def _runnable_reason(self, target: "Target", row: dict) -> str:
        """WHY this catalogue row is what it is.

        ``runnable`` says whether a model can run here now. It cannot
        say why not, and a tri-state alone invites the reader to guess -
        which is how "the store lists it but this box does not have it"
        gets reported as "the appliance refused it". The reason is the
        FACT; the tri-state is the consequence, and the two are kept
        together so they cannot drift.

          * ``running``        - running here. Proven.
          * ``never_started``  - on disk, never started here. A candidate,
            not a capability. (The tri-state is ``None``.)
          * ``not_downloaded`` - the store lists it; THIS box does not
            have it. (The tri-state is ``False``.)
          * ``unsupported_os`` - the appliance's operating system cannot
            run it, whatever the store says. (The tri-state is
            ``False``.)
          * ``refused_start``  - a start was refused. ONE attempt, latched
            for the life of the process, so it is an observation and not
            a verdict - and the reason carries the timestamp so a reader
            can see how old it is. (The tri-state is ``False``.)
          * ``unknown_status`` - a status the mesh does not recognise.
            (The tri-state is ``False``, because "I do not understand
            this" is not "it works".)
        """
        status = (row.get("status") or "").lower()
        if status == "running":
            return "running"
        if target.unsupported_models and row.get("model_id") in target.unsupported_models:
            return "unsupported_os"
        if self._failed_start(target.id, row.get("model_id", "")):
            return "refused_start"
        if status in ("downloaded", "pending", "loading", "available"):
            return "never_started"
        if status == "not_downloaded":
            return "not_downloaded"
        return "unknown_status"

    def _runnable(self, target: "Target", row: dict) -> bool | None:
        """The runnable tri-state for one catalogue row.

        * ``True``  - running here. Proven.
        * ``False`` - cannot run here now: unsupported, refused before, or
          not on this box. It says so rather than staying silent:
          silence reads as "nobody said no", and the rows that used to be
          silent were exactly the ones this field exists for.
        * ``None``  - on disk and never proven here. Unknown - never
          started. A candidate, not a capability.

        **The reason is separate, and it is the part that carries the
        meaning.** ``runnable_reason`` says WHY; this says what follows.
        A row that is ``False`` because the model is not on this box and
        a row that is ``False`` because the appliance refused it are
        different facts with different remedies - one needs a download,
        the other needs a decision - and a single boolean cannot say
        which is which.
        """
        reason = self._runnable_reason(target, row)
        if reason == "running":
            return True
        if reason == "never_started":
            return None
        return False

    def chat_catalogue(self) -> list[dict]:
        """The models a chat client can actually use.

        `/v1/models` is the chat catalogue. Publishing an embedding model
        or an ASR model there is a lie: a client that picks one gets a
        hard error. The full catalogue, with every capability, is served
        separately at /mesh/catalogue.

        Each row carries the same `runnable` tri-state as the full
        catalogue (see `_runnable`): true is proven, false will not run
        here, null is unknown - never started.
        """
        rows = []
        for r in self.catalogue():
            if not r.get("routable"):
                continue
            row = dict(r)
            target = self.by_id.get(row.get("target", ""))
            if target is not None:
                row["runnable"] = self._runnable(target, row)
                row["runnable_reason"] = self._runnable_reason(target, row)
            rows.append(row)
        return rows

    def by_capability(self, capability: str) -> list[dict]:
        """Every model that can serve a capability, best target first."""
        rows = [r for r in self.catalogue()
                if capability in (r.get("capabilities") or [])]
        rows.sort(key=lambda r: (self.by_id[r["target"]].priority, r["target"]))
        return rows

    def available(self) -> list[dict]:
        """Only the models that could serve a request right now."""
        return self.chat_catalogue()

    def by_mesh_id(self, mesh_id: str) -> dict | None:
        for row in self.catalogue():
            if row["mesh_id"] == mesh_id:
                return row
        return None

    # -- routing ---------------------------------------------------------
    def resolve(self, model: str) -> tuple[Target | None, str, str]:
        """(target, upstream_model_id, how) for a requested model id.

        Three forms, in order of specificity:
          "target/model"  -> exactly that target
          "model"         -> the highest-priority target that serves it
          ""              -> the default target
        """
        if "/" in model and model.split("/", 1)[0] in self.by_id:
            tid, upstream = model.split("/", 1)
            return self.by_id[tid], upstream, "explicit"

        candidates = [r for r in self.available() if r["model_id"] == model]
        if not candidates:
            # maybe it is a mesh id without a live listing
            row = self.by_mesh_id(model)
            if row:
                return self.by_id[row["target"]], row["target_model_id"], "stale"
            return None, model, "unknown"

        # Residency beats non-residency to avoid unnecessary swaps;
        # then priority; then tie-break by target id.
        candidates.sort(key=lambda r: (
            0 if r.get("status") == "running" else 1,
            self.by_id[r["target"]].priority,
            r["target"],
        ))
        best = candidates[0]
        how = "resident" if best.get("status") == "running" else "priority"
        return self.by_id[best["target"]], best["target_model_id"], how

    def candidates_for(self, model: str) -> list[tuple[Target, str]]:
        """Every target that could serve this model, best first.

        Used for fallback: if the first target is unreachable, the same
        model on the next target is a better answer than an error.

        A Tiiny box reserved by another agent is excluded. Reserving a box
        means claiming the right to use it; if the mesh still routed
        somebody else's work onto it, the reservation would be a suggestion
        rather than a reservation. The holder is always allowed through -
        the reservation is theirs.

        The exclusion is by target, so a model that only the reserved box
        can serve is refused rather than silently moved. ``self.agent`` is
        the identity of the caller; it is empty when nobody claimed one,
        and an unidentified caller is not the holder of anything.
        """
        if "/" in model and model.split("/", 1)[0] in self.by_id:
            tid, upstream = model.split("/", 1)
            target = self.by_id[tid]
            if target.kind == "tiiny" and not self._may_use(target.id):
                return []
            # Unsupported-model blocklist: refuse before any download.
            if target.unsupported_models and upstream in target.unsupported_models:
                return []
            return [(target, upstream)]

        # Group candidates by residency: resident (running) first, then
        # downloaded, then unavailable. Within each group, sort by
        # priority. A resident model answers immediately; one that must
        # be loaded costs ~13 s on a Tiiny and may evict a model.
        # Exclude targets that list the model as unsupported (e.g. an
        # appliance whose OS is not upgraded to run it).
        groups: dict[int, list[dict]] = {0: [], 1: [], 2: []}
        for r in self.available():
            if r["model_id"] != model:
                continue
            target = self.by_id[r["target"]]
            if target.kind == "tiiny" and not self._may_use(target.id):
                continue
            if target.unsupported_models and r["model_id"] in target.unsupported_models:
                continue
            groups[0 if r.get("status") == "running" else 1].append(r)
        out = []
        for group in (groups[0], groups[1], groups[2]):
            for r in sorted(group, key=lambda r: self.by_id[r["target"]].priority):
                out.append((self.by_id[r["target"]], r["model_id"]))
        return out

    def _may_use(self, target_id: str) -> bool:
        """May this caller use this Tiiny right now?

        False when the box is reserved by somebody else. True when it is
        free, when the caller holds the reservation, or when the mesh
        cannot read the reservation state - a mesh that cannot see the
        file must not refuse work, because that is a deadlock, not a
        safety measure.
        """
        try:
            from . import reservations as RESV
        except Exception:
            return True
        try:
            entry = RESV.for_device(target_id)
        except Exception:
            return True
        if entry is None:
            return True
        fn = getattr(RESV, "holds_now", None)
        if fn is not None and not fn(entry):
            return True
        owner = str(entry.get("owner") or "")
        if not owner:
            return True
        if owner == str(self.agent or ""):
            return True
        # The caller named nobody, or named somebody else.
        return False

    def _intent_candidates(self, intent):
        """The intent's equivalence set, validated and ordered.

        Returns ``(candidates, why_not)``. `candidates` is a list of
        ``(target, model)`` pairs; `why_not` says why the set is empty.

        **The set is the whole permission.** A candidate naming a
        target the mesh does not have is not quietly dropped and a
        substitute found - a candidate that cannot be honoured is a
        refusal, because the set is what says where the work may run.

        Three eligibility rules, and each of them is a fact about a
        different thing:

        * **the target exists** - the mesh knows the box.
        * **the box is not held by another's reservation** - a
          reservation protects the box from eviction, and a job placed
          on it would be a job that fights somebody else's work. The
          candidate is SKIPPED, not a refusal of the whole request:
          the point of a set is that there is somewhere else to go.
        * **the model can hold the context the job needs** -
          `min_context` is a hard filter, so a child that has outgrown
          a model is placed where it fits or refused BEFORE it starts,
          rather than dying mid-compression.

        **A resident model beats a load.** On this estate a load is a
        swap, and a swap costs somebody else's cache.
        """
        pairs = []
        why = []
        reserved = self._reserved_target_ids()

        min_context = intent.get("min_context")
        # **One catalogue read, used for both facts.** The catalogue is
        # the only place that knows what an appliance is running and
        # what a model's window is, and reading it twice would be two
        # round trips for one decision.
        rows = []
        try:
            rows = self.catalogue() or []
        except Exception:
            rows = []
        resident = set()
        context_by_model = {}
        for row in rows:
            target = row.get("target")
            model = row.get("target_model_id") or row.get("model_id")
            if not target or not model:
                continue
            if str(row.get("status") or "") == "running":
                resident.add((target, model))
            window = row.get("context_window")
            if window:
                context_by_model[(target, model)] = int(window)

        for entry in intent.get("candidates") or []:
            tid = entry.get("target")
            model = entry.get("model")
            target = self.by_id.get(tid)
            if target is None:
                why.append("%s is not a target this mesh knows" % tid)
                continue
            if tid in reserved:
                why.append("%s is held by another agent's reservation" % tid)
                continue
            if min_context:
                window = context_by_model.get((tid, model))
                if window is not None and int(window) < int(min_context):
                    why.append("%s on %s holds %s tokens, less than the %s the job needs"
                               % (model, tid, window, min_context))
                    continue
            pairs.append((target, model))

        if not pairs:
            return [], "; ".join(why) or "the intent carried no candidates"

        pairs = _order_by_residency(pairs, resident)
        # **The reasons are kept even when the set is not empty.** A
        # candidate that was skipped is a fact worth stating: the
        # caller can see that tiiny-a was passed over and why.
        return pairs, "; ".join(why)

    def _reserved_target_ids(self) -> set:
        """The boxes another agent is holding right now.

        **A reservation is about holding a box.** A job placed on a held
        box fights the holder's work, and the appliance serves one
        generation at a time, so the two evict each other.

        The holder's OWN reservation does not block it - a job may run
        on the box its own agent reserved.
        """
        try:
            from . import reservations as RESV
        except Exception:
            return set()
        try:
            entries = RESV.active()
        except Exception:
            return set()
        held = set()
        for entry in entries or []:
            fn = getattr(RESV, "holds_now", None)
            if fn is not None and not fn(entry):
                continue
            owner = str(entry.get("owner") or "")
            if owner and owner == str(self.agent or ""):
                continue
            for device in RESV.entry_devices(entry):
                if device:
                    held.add(device)
        return held

    def _context_windows(self) -> dict:
        """``(target, model)`` -> the model's context window.

        Read from the catalogue, which is the only place that knows what
        an appliance will actually serve. A model whose window cannot be
        read is not filtered on - an unknown fact is not a refusal.
        """
        out = {}
        try:
            rows = self.catalogue()
        except Exception:
            return out
        for row in rows or []:
            target = row.get("target")
            model = row.get("target_model_id") or row.get("model_id")
            window = row.get("context_window")
            if target and model and window:
                out[(target, model)] = int(window)
        return out

    def _blocked_by_reservation(self, model: str) -> dict | None:
        """Why no target serves this model, when a reservation is the reason.

        Returns None when reservations are not the cause - the caller then
        reports the ordinary "no target serves model" error, which is the
        right message when the model simply does not exist anywhere.
        """
        try:
            from . import reservations as RESV
        except Exception:
            return None
        try:
            entries = RESV.active()
        except Exception:
            return None
        if not entries:
            return None
        blocked = []
        for entry in entries:
            # A future reservation does not hold the box right now
            fn = getattr(RESV, "holds_now", None)
            if fn is not None and not fn(entry):
                continue
            for device in RESV.entry_devices(entry):
                if not device:
                    continue
                owner = str(entry.get("owner") or "")
                if owner and owner == str(self.agent or ""):
                    continue
                blocked.append(entry)
        if not blocked:
            return None
        first = blocked[0]
        who = first.get("owner") or "another agent"
        left = int(first.get("expires_in") or 0)
        where = ", ".join(
            str(e.get("device")) for e in blocked[:4])
        return {
            "error": f"the only Tiiny that can serve {model!r} is reserved by {who} for {left}s",
            "detail": (f"reserved box(es): {where}. The reservation expires in "
                       f"{left}s; retry then, or ask the holder to release it."),
            "reservations": blocked,
        }

    def reserved_targets(self) -> list[dict]:
        """The live reservations, for callers that want to explain a refusal."""
        try:
            from . import reservations as RESV

            return RESV.active()
        except Exception:
            return []

    def borrow(self, target: Target, model: str) -> dict:
        """Load a model that is downloaded but not running, and note that we did.

        A Tiiny serves only what is resident. A model that is merely
        downloaded is not servable until it is loaded, and loading it can
        evict whatever was resident before.

        The NPU is shared and finite, so the caller must be able to put
        things back the way it found them. This returns what was resident
        beforehand so the caller can restore it.

        Returns {"needed": bool, "was_resident": [...], "ok": bool, ...}
        """
        if target.kind != "tiiny":
            return {"needed": False, "was_resident": [], "ok": True}
        # Block unsupported models before any download starts.
        # This is the most expensive mistake to make (48 GB of download
        # that will never run), so we refuse here with an honest error.
        if target.unsupported_models and model in target.unsupported_models:
            return {"needed": False, "was_resident": [], "ok": False,
                    "error": f"{model} cannot run on {target.id}: the target's OS does not support it"}
        # Check for a previously-observed refusal. This prevents
        # re-downloading 48 GB to learn the same thing twice - for an
        # hour. A refusal is one attempt, not a verdict, so it expires.
        refusal = self._failed_start(target.id, model)
        if refusal:
            return {"needed": False, "was_resident": [], "ok": False,
                    "error": f"{model} was refused by {target.id}: {refusal.get('refusal', 'refusal')}"}
        # **The appliance's own verdict on its NPU, before anything else.**
        # A latched box (`pcie_hdma_timeout`) cannot serve a request -
        # resident or not - and the resident fast path below never reads
        # the facts, so a latched box with the model already loaded
        # looked perfectly healthy. The request went out and hung for the
        # full timeout instead of being refused in milliseconds.
        # tiiny-a was latched exactly this way on 2026-12-13.
        npu = self._npu_status(target)
        fault = self._npu_fault(npu)
        if fault:
            return {"needed": False, "was_resident": [], "ok": False,
                    "status": 409, "retryable": True,
                    "error": ("%s cannot serve right now: its NPU is not "
                              "healthy (%s). It needs a reboot before it will "
                              "answer anything - try the other box."
                              % (target.id, fault)),
                    "npu_fault": fault, "npu_reason": self._npu_reason(npu),
                    "model": model, "target": target.id}
        state = catalogue(target)
        # **"not in the store" and "we could not read the store" are
        # different facts.** The catalogue never raises - it returns
        # `ok: false` with no rows - and an unreadable catalogue with no
        # rows reads as an empty store, so the model looks absent when
        # it is merely unverified. Say which one it is.
        if isinstance(state, dict) and state.get("ok") is False:
            return {"needed": False, "was_resident": [], "ok": False,
                    "status": 409, "retryable": True,
                    "error": ("the catalogue of %s could not be read, so it is "
                              "not known whether %s is there (%s). Try again, "
                              "or use the other box."
                              % (target.id, model,
                                 state.get("error") or "no detail")),
                    "model": model, "target": target.id}
        row = next((r for r in state["models"] if r["model_id"] == model), None)
        if row is None:
            return {"needed": False, "was_resident": [], "ok": False,
                    "error": f"{model} is not in this device's store"}
        if row.get("status") == "running":
            return {"needed": False, "was_resident": [], "ok": True}
        if row.get("status") != "downloaded":
            return {"needed": False, "was_resident": [], "ok": False,
                    "error": f"{model} is {row.get('status')}, not downloaded"}

        was = [r["model_id"] for r in state["models"] if r.get("status") == "running"]
        with self._target_lock(target.id):
            # Re-read the facts INSIDE the lock. A plan made outside it is
            # a plan against a pool another borrow may already have used.
            facts = self._capacity_facts(target)
            plan = self.capacity_plan(target, [model], facts=facts)
            evicted: list[str] = []
            if not plan.can_proceed:
                if plan.blocked:
                    # Something has work in flight, or another agent holds
                    # it. Refuse with the arithmetic and the blocker named:
                    # a retryable refusal the caller can act on, not a
                    # silent co-load that leaves the pool at 95% with
                    # nowhere to put the caches.
                    return {"needed": False, "was_resident": was, "ok": False,
                            "status": 409, "retryable": True,
                            "error": ("%s does not fit on %s with the cache "
                                      "headroom: %s. Blocked by %s."
                                      % (model, target.id, plan.reason,
                                         "; ".join("%s (%s)" % (b["model"],
                                                               b.get("detail")
                                                               or b.get("reason", ""))
                                                   for b in plan.blocked))),
                            "capacity": plan.as_dict(),
                            "blocked": list(plan.blocked),
                            "model": model, "target": target.id}
                # Models take turns: stop what has to stop, load what was
                # asked for, and put the baseline back afterwards. The
                # unborrow restores it, because the evicted models were
                # resident before and the restore is "everything that was
                # resident and is not running now".
            # Whatever the plan says has to stop, stops - whether or not
            # the plan ends up fitting. A plan that needs one model to
            # move is a plan that fits AFTER that model moves, so the
            # eviction is not conditional on the refusal case.
            for mid in plan.evict:
                self.lifecycle(target.id, mid, "stop")
                evicted.append(mid)

            # **VERIFY THE EVICTION BEFORE LOADING.** The plan's
            # arithmetic assumed those models would be gone. A stop that
            # races a model that is still loading does not take effect -
            # and if we load anyway, the box ends up with the borrowed
            # model AND the one we meant to evict: two 35B models at 95%
            # of the pool with nowhere to put the caches. That is the
            # exact state the floor exists to prevent, and it is not
            # hypothetical: tiiny-b was found at 95% (Qwen3.6 47% +
            # Sage 48%) with no error and no ledger entry, which is what
            # an unverified eviction looks like from the outside.
            #
            # So the stop is read back, and if the model is still there
            # the load does NOT happen: the pool is exactly what the
            # floor forbids, and the honest answer is a refusal.
            still = self._still_resident(target, plan.evict)
            if still is None:
                # The catalogue could not be read, so the eviction cannot
                # be verified, and the plan's arithmetic assumed it. **An
                # unverifiable eviction is not an eviction** - the load
                # does not happen.
                return {"needed": False, "was_resident": was, "ok": False,
                        "status": 409, "retryable": True,
                        "error": ("the catalogue of %s could not be read, so "
                                  "the eviction of %s cannot be verified and "
                                  "nothing was loaded."
                                  % (target.id, ", ".join(plan.evict) or "the plan")),
                        "capacity": plan.as_dict(),
                        "evicted": evicted,
                        "model": model, "target": target.id}
            if still:
                return {"needed": False, "was_resident": was, "ok": False,
                        "status": 409, "retryable": True,
                        "error": ("%s could not be released on %s (%s), so "
                                  "the pool still cannot hold %s with the "
                                  "cache headroom. Nothing was loaded."
                                  % (", ".join(still), target.id,
                                     "it may still be loading",
                                     model)),
                        "capacity": plan.as_dict(),
                        "evicted": evicted,
                        "still_resident": still,
                        "model": model, "target": target.id}

            r = self.lifecycle(target.id, model, "start")
            ok = bool(r.get("ok"))
        if ok:
            status = self.wait_resident(target.id, model, wait_s=180)
            ok = status == "running"
            if not ok:
                # The appliance ACCEPTED the start and the model has not
                # become resident yet. That is not a failure and it is not
                # a refusal - it is a model that is still loading. The
                # difference matters: a refusal means "this will never
                # work here", and a load in progress means "ask again in
                # a minute". Collapsing the two into one error is what
                # turns a two-minute wait into a lost job.
                return {"needed": True, "was_resident": was, "ok": False,
                        "loading": True, "status": "loading",
                        "model": model, "target": target.id,
                        "retry_after_s": LOADING_RETRY_S,
                        "evicted": evicted, "capacity": plan.as_dict(),
                        "error": f"{model} is still loading on {target.id}"}
        return {"needed": True, "was_resident": was, "ok": ok,
                "status": r.get("status"), "model": model, "target": target.id,
                "evicted": evicted, "capacity": plan.as_dict()}

    def unborrow(self, target: Target, model: str, was_resident: list[str],
                 evicted: list[str] | None = None) -> list[dict]:
        """Put the device back the way the borrow found it.

        Unloads the borrowed model, then re-loads anything that was
        resident before and did not survive the borrow - **including the
        models the borrow itself evicted to make room**.

        **Every step is verified, not assumed.** A stop that races a
        model which is still loading does not take effect, and a start
        that races the same load does not either - so the appliance ends
        up holding BOTH the model that was borrowed and the model that
        was evicted. That is 95% of the pool with nowhere to put the
        caches, and it is not a theoretical state: it is what the mesh
        produced on 2026-12-13 when a client hung up mid-request and
        the restore silently did not happen. So each step is read back
        from the appliance, a step that did not take is retried once, and
        a step that still did not take is REPORTED rather than assumed.
        """
        if target.kind != "tiiny":
            return []
        out = []

        def running_now() -> set:
            try:
                state = catalogue(target)
                return {x["model_id"] for x in state["models"]
                        if x.get("status") == "running"}
            except Exception:
                return set()

        r = self.lifecycle(target.id, model, "stop")
        out.append({"target": target.id, "model": model, "action": "stop",
                    "ok": r.get("ok"), "http": r.get("status")})
        running = running_now()
        if model in running:
            # The stop raced a load. Try once more, then SAY so.
            r = self.lifecycle(target.id, model, "stop")
            running = running_now()
            out.append({"target": target.id, "model": model, "action": "stop",
                        "ok": r.get("ok"), "http": r.get("status"),
                        "retry": True, "verified": model not in running})
            if model in running:
                out.append({"target": target.id, "model": model,
                            "action": "stop", "ok": False, "verified": False,
                            "error": "the model is still resident after two "
                                     "stops - it is probably still loading"})
        else:
            out[-1]["verified"] = True

        # The baseline: what was resident before, plus what the borrow
        # evicted to make room.
        for lost in list(was_resident or []) + list(evicted or []):
            if lost in running or lost == model:
                continue
            r2 = self.lifecycle(target.id, lost, "start")
            running = running_now()
            took = lost in running
            out.append({"target": target.id, "model": lost, "action": "restore",
                        "ok": r2.get("ok"), "http": r2.get("status"),
                        "verified": took,
                        **({} if took else
                           {"error": "the restore did not take - the model is "
                                     "not resident, and the pool is not what "
                                     "the borrow found"})})
        return out

    def _failed_start(self, target_id: str, model: str) -> dict | None:
        """The recorded refusal for a model on an appliance, if it is
        still remembered.

        **The ledger is shared across Mesh instances**, because the
        gateway builds a fresh Mesh per request: a ledger on the instance
        is a new ledger every time, and the refusal is forgotten the
        instant it is recorded.

        **A refusal expires.** One attempt is not a verdict — the
        appliance said no once, and an hour later the answer may be
        different. An expired entry is dropped on read, so nothing has to
        sweep it.
        """
        key = (str(getattr(self, "config_path", "") or ""), target_id, model)
        with _FAILED_STARTS_GUARD:
            entry = _FAILED_STARTS.get(key)
            if not entry:
                return None
            try:
                age = time.time() - float(entry.get("timestamp") or 0)
            except (TypeError, ValueError):
                age = 0.0
            if age > FAILED_START_TTL_S:
                _FAILED_STARTS.pop(key, None)
                return None
            return entry

    def _record_failed_start(self, target_id: str, model: str, refusal: str) -> None:
        """Remember that the appliance refused this model."""
        key = (str(getattr(self, "config_path", "") or ""), target_id, model)
        with _FAILED_STARTS_GUARD:
            _FAILED_STARTS[key] = {"refusal": refusal, "timestamp": time.time()}

    def clear_failed_start(self, target_id: str, model: str = "") -> list[str]:
        """Forget a recorded refusal. The operator's way back.

        The expiry handles the ordinary case — a refusal that was a
        transient ages out on its own. This handles the case where the
        operator KNOWS the answer changed: the appliance was upgraded, the
        model was swapped, the OS was fixed.

        :param target_id: the appliance, or "" for every appliance.
        :param model: the model, or "" for every model on the appliance.
        :returns: the keys that were cleared.
        """
        prefix = str(getattr(self, "config_path", "") or "")
        cleared: list[str] = []
        with _FAILED_STARTS_GUARD:
            for key in list(_FAILED_STARTS.keys()):
                if len(key) != 3:
                    continue
                cfg, tid, mid = key
                if cfg != prefix:
                    continue
                if target_id and tid != target_id:
                    continue
                if model and mid != model:
                    continue
                _FAILED_STARTS.pop(key, None)
                cleared.append("%s/%s" % (tid, mid))
        return cleared

    def failed_starts_view(self) -> list[dict]:
        """The remembered refusals, for the doctor and the panel."""
        prefix = str(getattr(self, "config_path", "") or "")
        out: list[dict] = []
        now = time.time()
        with _FAILED_STARTS_GUARD:
            for key, entry in list(_FAILED_STARTS.items()):
                if len(key) != 3 or key[0] != prefix:
                    continue
                try:
                    age = now - float(entry.get("timestamp") or 0)
                except (TypeError, ValueError):
                    age = 0.0
                if age > FAILED_START_TTL_S:
                    _FAILED_STARTS.pop(key, None)
                    continue
                out.append({"target": key[1], "model": key[2],
                            "refusal": entry.get("refusal", ""),
                            "seconds_ago": round(age, 1),
                            "expires_in_s": round(FAILED_START_TTL_S - age, 1)})
        return out

    def _still_resident(self, target: Target, models) -> list[str] | None:
        """Which of these models are STILL resident, read back from the box.

        **A stop is a request, not a fact.** It races a model that is
        still loading, and it does not always take. So the eviction is
        read back before the load that depends on it — because the
        arithmetic the plan made assumed those models would be gone, and
        if they are not, the pool is exactly what the floor forbids.

        **None means UNKNOWN, and the caller must refuse.** This used to
        return an empty list when the catalogue could not be read, and
        an empty list reads as "nothing is still there" — so a catalogue
        that failed between the plan and the verification let the
        dependent load proceed on a pool nobody could confirm. **A
        failure to read is not evidence that a model is gone.**

        **A model that is LOADING counts as resident.** It is loading its
        weights into the pool — it occupies the NPU right now — and
        counting only `running` made the verification blind to exactly
        the race it was written to catch.
        """
        wanted = [m for m in (models or []) if m]
        if not wanted:
            return []
        try:
            store = catalogue(target)
            rows = store.get("models") or []
        except Exception:
            return None
        # **The catalogue says whether it could read the box.** It never
        # raises - it returns `ok: false` with no models - and an
        # unreadable catalogue with no rows is indistinguishable from an
        # empty box unless you read the flag. **An unreadable catalogue
        # is UNKNOWN, not empty.**
        if isinstance(store, dict) and store.get("ok") is False:
            return None
        resident = {x.get("model_id") for x in rows
                    if str(x.get("status") or "").strip().lower() in
                    ("running", "loading", "pending", "starting", "stopping")}
        return [m for m in wanted if m in resident]

    def _target_lock(self, target_id: str):
        """One lock per appliance, SHARED across Mesh instances.

        Two simultaneous borrows must not each plan against the same
        free pool, so plan -> evict -> start -> serve has to be one
        critical section per target.

        **The lock cannot live on the instance.** The gateway builds a
        fresh `Mesh` per request (`Mesh.load` reads the config and
        constructs a new object), so a per-instance dict is a new dict
        every request and the lock serialises NOTHING - two requests each
        plan against the same free pool and both decide they fit. The
        registry is therefore module-level, keyed by the config path and
        the target, so every Mesh in this process shares it.

        **This is still process-local.** The loopback and LAN gateways are
        two processes, so a request through one and a request through the
        other do not serialise against each other. Closing that needs a
        lock that lives in the filesystem - or in the scheduler's shared
        store - which is the next step, and it belongs with the admission
        work rather than here.
        """
        key = (str(self.config_path), target_id)
        with _LOCK_REGISTRY_GUARD:
            lock = _TARGET_LOCKS.get(key)
            if lock is None:
                lock = threading.RLock()
                _TARGET_LOCKS[key] = lock
            return lock

    def _active_models(self, target: Target) -> set[str] | None:
        """The models with work in flight on the appliance.

        The appliance names its own occupants, and a model with an active
        task is **not evictable**: it is somebody's work in progress, and
        an appliance-internal task (a vault summary) is nobody's child
        and does not belong to us at all. Evicting one is how a box ends
        up serving somebody else's half-finished answer.

        **None means the list could not be read**, which is NOT the same
        as "nothing is running". An empty set is a fact; None is the
        absence of one, and the plan has to fail closed on it — reading a
        failed read as "no active work" is how a model with somebody's
        answer half-finished gets evicted.
        """
        try:
            status, payload, _ = _request(
                target.admin("/api/v1/npu/status"), target.key())
        except Exception:
            return None
        if not (status and 200 <= status < 300 and isinstance(payload, dict)):
            return None
        out: set[str] = set()
        for occ in payload.get("occupants") or []:
            if not isinstance(occ, dict):
                continue
            for inst in occ.get("activate_model") or []:
                if not isinstance(inst, dict):
                    continue
                name = str(inst.get("model_name") or "")
                if not name:
                    continue
                try:
                    count = int(inst.get("active_request_count") or 0)
                except (TypeError, ValueError):
                    count = 0
                if count or inst.get("active_tasks"):
                    out.add(name)
        return out

    def _npu_status(self, target: Target) -> dict | None:
        """The appliance's own NPU report, or None if it could not be read.

        One read, used for two facts: the free percent and the REASON.
        The reason matters more than it looks - `pcie_hdma_timeout` is
        the appliance saying its PCIe DMA has timed out and the NPU will
        not serve anything. **The mesh was reading this endpoint and
        throwing the reason away**, so a latched box looked like a box
        with room, and the request went out to hang for the full
        timeout instead of being refused in milliseconds.
        """
        try:
            status, payload, _ = _request(
                target.admin("/api/v1/npu/status"), target.key())
        except Exception:
            return None
        if not (status and 200 <= status < 300 and isinstance(payload, dict)):
            return None
        npu = payload.get("npu")
        if not isinstance(npu, dict):
            npu = payload
        return npu

    def _npu_reason(self, npu: dict | None) -> str:
        """The NPU's own verdict on its health, as a short code.

        Empty means "it did not say", which is not the same as "ok" -
        so an appliance that reports no reason is given the benefit of
        the doubt, and one that reports a bad state is believed.
        """
        if not isinstance(npu, dict):
            return ""
        reason = npu.get("reason")
        if isinstance(reason, dict):
            reason = reason.get("code") or reason.get("state") or ""
        return str(reason or "").strip()

    def _npu_fault(self, npu: dict | None) -> str:
        """The NPU's CURRENT fault, as a short code - or "" if healthy.

        **The `reason` field is a HISTORY, not a verdict.** On tiiny-a
        the reason still read `pcie_hdma_timeout` from 2026-12-12 while
        the very same response said `status: "ready"`,
        `status_message: "The NPU is ready."` and `failure: null` - the
        box had recovered and kept the code. tiiny-b, which had never
        faulted, reported `reason: null`.

        **Refusing on `reason` would have taken a healthy box offline for
        ever because of a fault from last week.** So the current fault
        is `failure`, and the current health is `status`. The history is
        still worth reporting - it says a box has a history - but it is
        not a reason to refuse work.
        """
        if not isinstance(npu, dict):
            return ""
        failure = npu.get("failure")
        if failure:
            if isinstance(failure, dict):
                return str(failure.get("code") or failure.get("message")
                           or "failure")
            return str(failure)
        status = npu.get("status")
        if status and str(status).strip().lower() not in (
                "ready", "ok", "normal", "idle", "active"):
            return str(status)
        return ""

    def _npu_free_pct(self, npu: dict | None) -> float | None:
        """The MEASURED free percent of the NPU pool, or None.

        A different fact from the planner's arithmetic `free_pct`: this is
        what the appliance says is free, and it includes the caches that
        live outside the weights - which is the whole reason the floor
        exists. It is a REPORTED number, not a decision input (the
        decision is the weights plus the headroom), so a failure to read
        it is not fatal.
        """
        if not isinstance(npu, dict):
            return None
        for key in ("free_pct", "free_percent", "free"):
            if npu.get(key) is not None:
                try:
                    return float(npu[key])
                except (TypeError, ValueError):
                    pass
        used = npu.get("used_pct", npu.get("used", npu.get("used_percent")))
        if used is not None:
            try:
                return 100.0 - float(used)
            except (TypeError, ValueError):
                return None
        used_mb = npu.get("used_mb")
        total_mb = npu.get("total_mb")
        try:
            if used_mb is not None and total_mb:
                return 100.0 * (1.0 - float(used_mb) / float(total_mb))
        except (TypeError, ValueError, ZeroDivisionError):
            return None
        return None

    def _physical_free_pct(self, target: Target) -> float | None:
        """The MEASURED free percent of the NPU pool, or None."""
        return self._npu_free_pct(self._npu_status(target))

    def _reserved_models(self, target: Target) -> set[str] | None:
        """The models on this appliance that ANOTHER agent holds.

        A reservation protects a **BOX**, not a model: it says "do not
        load here, I am using it". So when the box is held by somebody
        else, every model resident on it is theirs, and none of them may
        be evicted. Reading it the other way round - trusting a
        model-level field that may not exist - would make the check a
        no-op, and a no-op check is worse than none because it looks like
        one.

        **Our own reservation does not block us.** The hold names an
        owner, and the owner is us — so the box is ours to use, and a
        request that holds the box would otherwise refuse to evict its
        own model.

        **None means the reservation store could not be read**, which is
        not the same as "nothing is reserved". Same rule as the occupant
        list: a failed read fails the plan closed.
        """
        try:
            from . import reservations
            hold = reservations.for_device(target.id)
        except Exception:
            return None
        if not hold:
            return set()
        owner = str((hold or {}).get("owner") or "")
        if owner and owner == str(self.agent or ""):
            # Our own hold. The box is ours to use.
            return set()
        try:
            store = catalogue(target)
            return {r.get("model_id") for r in (store.get("models") or [])
                    if r.get("status") == "running"}
        except Exception:
            return None

    def _capacity_facts(self, target: Target) -> dict:
        """The facts the planner needs, read at the moment of the decision.

        Three sources, and all three are read fresh: the appliance's
        catalogue (what is resident, and what each model weighs), the
        appliance's own occupant list (what has work in flight), and the
        reservation store (what another agent holds). **A plan made
        against a stale reading is a plan against the wrong pool**, and
        the pool is what the whole feature is about.

        **A fact that could not be read is a REFUSAL, not an empty
        room.** It used to return empty facts on failure, which reads as
        "nothing is resident, nothing is active, nothing is reserved" —
        the most permissive reading there is, and the one that lets a
        plan through exactly when the mesh knows least. So a failed read
        is recorded and the planner refuses.
        """
        rows: dict = {}
        errors: list[str] = []
        npu = self._npu_status(target)
        # **The appliance's CURRENT verdict on its NPU is a fact.** A box
        # that is faulting now cannot serve anything, and reading this
        # endpoint while throwing the verdict away made a sick box look
        # like a box with room - so the request went out and hung for the
        # full timeout instead of being refused in milliseconds.
        #
        # The verdict is `failure` and `status`, NOT `reason`: `reason`
        # is the last fault the driver RECORDED, and tiiny-a carried
        # `pcie_hdma_timeout` from 2026-12-12 while reporting
        # `status: ready` and `failure: null`. The history is reported
        # (it says a box has a history); it does not refuse work.
        fault = self._npu_fault(npu)
        if fault:
            errors.append("the NPU is not healthy (%s)" % fault)
        try:
            store = catalogue(target)
            rows = {r.get("model_id"): r for r in (store.get("models") or [])}
        except Exception as exc:
            errors.append("the catalogue (%s)" % str(exc)[:60])
        active = self._active_models(target)
        if active is None:
            errors.append("the occupant list")
            active = set()
        reserved = self._reserved_models(target)
        if reserved is None:
            errors.append("the reservation store")
            reserved = set()
        return {
            "rows": rows,
            "active": active,
            "reserved": reserved,
            "error": "; ".join(errors),
            "physical_free_pct": self._npu_free_pct(npu),
        }

    def _strict_keep_models(self, target: Target) -> set[str]:
        if getattr(target, "effective_keep_resident_mode", "convenience") == "strict":
            return set(getattr(target, "keep_resident", None) or [])
        return set()

    def capacity_plan(self, target: Target, wanted,
                      facts: dict | None = None) -> "capacity.CapacityPlan":
        """What loading ``wanted`` would do to this appliance's resident set.

        The one place the arithmetic happens. Every path that loads a
        model asks it, so they cannot disagree - and the disagreement is
        invisible until a box quietly times out.
        """
        facts = facts if facts is not None else self._capacity_facts(target)
        mode = getattr(target, "effective_keep_resident_mode", "convenience")
        keep = getattr(target, "keep_resident", None) or [] if mode != "none" else []
        return capacity.plan(
            target.id, wanted, facts.get("rows") or {},
            keep=keep,
            strict_keep=self._strict_keep_models(target),
            active=facts.get("active") or set(),
            reserved=facts.get("reserved") or set(),
            headroom_pct=float(getattr(target, "cache_headroom_pct",
                                       capacity.DEFAULT_HEADROOM_PCT) or 0.0),
            facts_error=facts.get("error") or "",
            physical_free_pct=facts.get("physical_free_pct"))

    def _acquire_lease(self, target, model, caller):
        """Check whether an active lease already exists for (target, model, caller).

        Returns True when the caller already holds a lease and the model
        is still resident; False when the caller needs to borrow.

        If a lease exists and has expired, it is removed silently.
        If a lease exists and is still active, it is extended.
        """
        key = (target.id, model, caller)
        lease = self._leases.get(key)
        if lease is None:
            return False
        # If expired, remove and fall through to borrow
        if time.time() > lease.get("expiry", 0):
            self._leases.pop(key, None)
            return False
        # Still active: extend the expiry window
        lease["expiry"] = time.time() + self._default_lease
        return True

    def _release_lease(self, target, model, caller):
        """Remove the lease for (target, model, caller).

        If the model is not already loaded on this target, stop it
        to free resources. If it was resident before the lease,
        restore the original set; otherwise leave whatever is there.
        """
        key = (target.id, model, caller)
        lease = self._leases.pop(key, None)
        if lease is None:
            return
        was_resident = set(lease.get("was_resident", []))
        # If this caller borrowed the model (it wasn't resident before
        # the lease started), unload it now that the lease has ended.
        if not was_resident and model in (set().union(was_resident)):
            # Not needed - the model was added by the borrow, not was resident
            pass
        # We do NOT call unborrow here; unborrow is a separate concern
        # for callers that want an explicit restore. The lease's
        # responsibility is to keep the model resident during its TTL.

    def _model_footprint(self, target: Target, model: str) -> float | None:
        """How much of the NPU this model weighs, in percent.

        A model's footprint does not change, so it is cached for an
        hour rather than re-read on every request. None means the
        catalogue could not answer.
        """
        key = (target.id, model)
        now = time.time()
        with _FOOTPRINTS_GUARD:
            hit = _FOOTPRINTS.get(key)
            if hit and (now - hit[0]) < _FOOTPRINT_TTL:
                return hit[1]
        value = None
        try:
            store = catalogue(target)
            for row in (store.get("models") or []):
                if row.get("model_id") == model:
                    raw = row.get("npu_usage")
                    if raw is None:
                        raw = row.get("npu_percent") or row.get("usage")
                    try:
                        value = float(raw) if raw is not None else None
                    except (TypeError, ValueError):
                        value = None
                    break
        except Exception:
            value = None
        with _FOOTPRINTS_GUARD:
            _FOOTPRINTS[key] = (now, value)
        return value

    def _concurrency_limit(self, target: Target, model: str) -> int:
        """How many requests may serve this model on this box at once.

        **ONE, for a big model.** A 35B holds about 48% of the pool, and
        the 20% headroom is sized for ONE session's KV cache. Two
        concurrent requests need two KV caches; the box evicts one, and
        the evicted agent re-prefills its whole context on its next turn.

        **That is not theoretical.** tiiny-a latched on 2026-12-13 with
        ONE 35B resident and two agents on it - `pcie_hdma_timeout`, and
        a box that needs a reboot. The second agent did not get a slow
        answer; it got no answer, and neither did the first.

        **TWO, for a small model**, which leaves room for more than one
        session's cache.

        **Unknown footprint: ONE.** An appliance that cannot say how
        heavy a model is gets the strict answer.
        """
        pct = self._model_footprint(target, model)
        if pct is None:
            return 1
        return 1 if pct >= 40.0 else 2

    def _inflight_slot(self, target: Target, model: str) -> tuple[str, int]:
        """The slot key this request counts against, and the limit.

        **For a large model the unit is the BOX, not the (box, model).**
        Two different large models on one box contend for the same pool
        and the same caches: each holds 47-48% of the NPU, so the second
        one has nowhere to put its session cache. Pax raised this
        against the first version of this guard, which counted per
        (box, model) and would have let a 36B and a 47B model have a
        request in flight on one box at the same time.

        **For a small model the unit is the model**, because it leaves
        room for more than one session's cache.

        **An unknown footprint counts as large.** An appliance that
        cannot say how heavy a model is gets the strict answer.
        """
        pct = self._model_footprint(target, model)
        if pct is None or pct >= 40.0:
            return ("%s|*large*" % target.id, 1)
        return ("%s|%s" % (target.id, model), 2)

    def _inflight_acquire(self, target: Target, model: str) -> tuple[bool, int]:
        """Claim the right to serve one request for this model here.

        **The claim is a FILE created with O_EXCL**, so it is atomic
        across processes: the loopback gateway and the LAN gateway are
        separate processes, and each one must not admit the same
        constrained resource on its own. A counter in memory could
        never do that - it only ever knew about its own process.

        The claim files live beside the mesh's own config, so every
        gateway process that reads that config shares them.

        **A claim file older than the stale window belongs to a process
        that died**, and it is reclaimed rather than blocking the box
        for ever.
        """
        key, limit = self._inflight_slot(target, model)
        directory = _claims_dir()
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        for index in range(limit):
            path = directory / ("%s.%d.claim" % (_safe_slot(key), index))
            try:
                fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                try:
                    # **The file names the box and the model**, so a
                    # reader can report the claim without guessing from
                    # a sanitised file name. The pid stays first: the
                    # stale check reads it from the first field, so a
                    # claim written by an older build still works.
                    os.write(fd, ("%d %f %s %s" % (
                        os.getpid(), time.time(), target.id, model)).encode())
                finally:
                    os.close(fd)
            except FileExistsError:
                # Taken. Is it a claim from a process that died?
                if _claim_is_stale(path):
                    try:
                        path.unlink()
                        continue
                    except OSError:
                        continue
                continue
            except OSError:
                break
            else:
                with _INFLIGHT_GUARD:
                    _MY_CLAIMS[key] = path
                _start_heartbeat(key, path)
                return True, index + 1
        # Every slot is taken - by us or by another process.
        with _INFLIGHT_GUARD:
            count = sum(1 for _ in directory.glob("%s.*.claim" % _safe_slot(key)))
        return False, count

    def _inflight_release(self, target: Target, model: str) -> None:
        """Give the right back.

        **Only the claim this process took is released.** Another
        process's claim file is not ours to remove.
        """
        key, _limit = self._inflight_slot(target, model)
        with _INFLIGHT_GUARD:
            path = _MY_CLAIMS.pop(key, None)
        # **Every claim of OURS on this slot goes, not just the one the
        # map remembered.** The map is keyed by slot, so a process that
        # held two claims on one slot would only remember the second -
        # and the first would stay on disk, blocking the box until the
        # stale window expired. The file carries the pid, so "mine" is
        # answerable from the file itself.
        mine = []
        try:
            for candidate in _claims_dir().glob("%s.*.claim" % _safe_slot(key)):
                try:
                    pid = int(candidate.read_text(errors="replace").split()[0])
                except (OSError, ValueError, IndexError):
                    continue
                if pid == os.getpid():
                    mine.append(candidate)
        except OSError:
            pass
        if path is not None and path not in mine:
            mine.append(path)
        for candidate in mine:
            try:
                candidate.unlink()
            except OSError:
                pass
        _stop_heartbeat(key)

    def _inflight_limit(self, target: Target, model: str) -> int:
        """How many requests this box may serve at once for this model."""
        _key, limit = self._inflight_slot(target, model)
        return limit

    def _inflight_report(self, target: Target, model: str) -> dict:
        """What is in flight on this box for this model, for the doctor."""
        key, limit = self._inflight_slot(target, model)
        with _INFLIGHT_GUARD:
            count = _INFLIGHT.get(key, 0)
        return {"target": target.id, "model": model, "in_flight": count,
                "limit": limit}

    def call_with_borrow(self, target: Target, model: str, fn):
        """Call fn() against a target, borrowing the model if it needs one.

        A Tiiny serves only what is resident, so a TTS or ASR model that
        is merely downloaded has to be loaded first - and unloaded, and
        the previous resident set restored, afterwards. The endpoints that
        speak to an appliance all go through here so that rule cannot be
        forgotten in one of them.

        Returns (result, borrow_info). borrow_info is None when nothing
        was borrowed.
        """
        borrowed = None
        claimed = False
        if target.kind == "tiiny" and model:
            # **Claim the box's session cache before borrowing.** Two
            # agents on one box with one 35B resident is what latched
            # tiiny-a: the NPU holds the weights, the prompt cache and
            # a KV session cache per request in flight, the 20% headroom
            # is sized for ONE session's cache, and the second request
            # makes the appliance evict a session cache. The evicted
            # agent then re-prefills its whole context on its next turn.
            #
            # **The claim is taken BEFORE the borrow**, so a request
            # that is going to be refused never loads a model first.
            claimed_ok, count = self._inflight_acquire(target, model)
            if not claimed_ok:
                limit = self._concurrency_limit(target, model)
                return None, {
                    "error": "%s is already serving %s" % (target.id, model),
                    "detail": (
                        "%d request(s) are in flight on %s for %s, and the "
                        "limit is %d. The cache headroom is sized for ONE "
                        "session's KV cache: two concurrent requests on one "
                        "box make the appliance evict a session cache, and "
                        "the evicted agent has to re-prefill its whole "
                        "context. This is retryable - use the other box, or "
                        "wait for this one." % (count, target.id, model, limit)),
                    "target": target.id,
                    "status": 409,
                    "retryable": True,
                    "in_flight": count,
                    "limit": limit,
                }
            claimed = True
        try:
            if target.kind == "tiiny" and model:
                b = self.borrow(target, model)
                # A REFUSAL is not "nothing needed". `borrow` refuses by
                # returning `needed: False` AND `ok: False`, so gating on
                # `needed` alone drops the refusal on the floor and the call
                # goes to the appliance anyway - which answers with its own
                # generic 404 ("... is not loaded"). The mesh knew why; the
                # caller was told something else.
                if not b.get("ok", True):
                    return None, {"error": f"could not load {model} on {target.id}",
                                  "detail": b.get("error"), "target": target.id,
                                  "status": b.get("status"),
                                  "retryable": bool(b.get("retryable"))}
                if b.get("needed"):
                    borrowed = b
            return fn(), ({"target": target.id, "model": model,
                           "was_resident": borrowed.get("was_resident", [])}
                          if borrowed else None)
        finally:
            try:
                if borrowed:
                    self.unborrow(target, model, borrowed.get("was_resident", []),
                                  borrowed.get("evicted", []))
            finally:
                if claimed:
                    self._inflight_release(target, model)

    def chat(self, model: str, body: dict, timeout: int = 300,
             auto_load: bool = True, caller: str = "",
             intent: dict | None = None, local_only: bool = False) -> dict:
        """Route a chat request, with a retry and a fallback.

        Two failure modes are handled, because they are different problems:

          * a transient network error (the cloud target dropped the
            connection) - retried against the same target, because the
            request did not run
          * a target that cannot serve the request at all - fall back to
            the next target that has the same model, because the model
            exists elsewhere

        A 4xx is never retried. The caller asked for something wrong, and
        trying again would just waste the same error.

        With `auto_load`, a Tiiny target that has the model downloaded but
        not resident loads it for the request and puts the device back the
        way it found it afterwards.

        With `caller`, a borrowed model is kept resident for a lease
        (TTL, default 300 s) so that a multi-turn job does not reload
        on every turn. The caller must set `caller` to a unique
        per-job string so each agent's job gets its own lease.

        With `intent`, the request is placed against the intent's
        equivalence set rather than by resolving the model name. **The
        set is the whole permission: the mesh never substitutes outside
        it.** The intent's candidates are the places the work may run;
        the order inside the set is a preference, and a resident model
        beats a load.

        **A candidate may name a cloud target.** The caller knows
        whether they have paid for a cloud model, so the set may name
        one as the primary or as the fallback - and the mesh walks the
        list in order. What the mesh will not do is *invent* one: an
        intent request never falls back to `policy.chat.secondary` on
        its own. Naming a cloud candidate is the caller's consent, and
        it is how a caller asks for a cloud failover.

        The caller is responsible for the intent's TRUST - the mesh
        only honours an intent whose scope was checked upstream. An
        intent that arrives here unverified is a bug in the caller, and
        this method trusts what it is given.
        """
        want = model or ""
        tried: list[str] = []
        last: dict = {"ok": False, "error": "no target serves model " + repr(want)}
        borrow_info: dict = {}
        is_local_only = (
            bool(local_only)
            or bool(body.get("local_only") is True or str(body.get("local_only", "")).strip().lower() in ("true", "1"))
            or str(body.get("privacy", "")).strip().lower() in ("local", "local_only")
        )

        # A caller that NAMES a box and a model the box cannot run gets an
        # honest answer, in the mesh's own words: which model, which box,
        # why, and where it CAN run. "Qwen/Qwen4-35B-A3B is not loaded" is
        # true and useless - the model is not loaded because the appliance's
        # operating system cannot run it at all, and no amount of loading
        # will change that.
        if "/" in want:
            _tid, _up = want.split("/", 1)
            _target = self.by_id.get(_tid)
            if _target is not None and _up in (_target.unsupported_models or []):
                _elsewhere = sorted(
                    t2.id for t2 in self.by_id.values()
                    if t2.kind == "tiiny" and _up not in (t2.unsupported_models or []))
                return {"ok": False, "status": 400,
                        "error": f"{_up} cannot run on {_target.id}: "
                                 f"this appliance's operating system does not support it",
                        "detail": ("it can run on: " + ", ".join(_elsewhere))
                                  if _elsewhere else
                                  "no configured appliance can run it",
                        "target": _target.id, "model": _up}

        # A reservation can be the reason there is no target. Saying so is
        # the difference between an agent that waits and one that gives up:
        # "tiiny-a is reserved by another-agent for 240s" is actionable, and
        # "no target serves model" is not.
        blocked = None if intent else self._blocked_by_reservation(want)
        if blocked:
            last = {
                "ok": False,
                "error": blocked["error"],
                "detail": blocked["detail"],
                "reserved": blocked["reservations"],
            }

        # **An intent request is placed against its equivalence set.**
        # A pin is not - a pin is one box, and this is the whole point.
        if intent:
            _cands, _why = self._intent_candidates(intent)
            if not _cands:
                return {"ok": False, "status": 409,
                        "error": "no candidate in the intent is eligible",
                        "detail": _why,
                        "intent": {"class": intent.get("class"),
                                   "v": intent.get("v"),
                                   "candidates": intent.get("candidates")}}
        else:
            _cands = self.candidates_for(want)

        for target, upstream in _cands:
            tried.append(target.id)
            payload: dict = dict(body)
            payload.pop("local_only", None)
            payload.pop("privacy", None)
            payload["model"] = upstream
            for k, v in (target.extra_body or {}).items():
                payload.setdefault(k, v)

            # A Tiiny serves only what is resident. If the model is on the
            # box but not loaded, borrow it: load it, serve, then put the
            # device back the way it was found.
            borrowed = None
            used_lease = False
            claimed = False
            if target.kind == "tiiny":
                # **Claim the box's session cache before anything else.**
                # The NPU holds the weights, the prompt cache and a KV
                # session cache per request in flight, and the 20%
                # headroom is sized for ONE session's cache. Two
                # concurrent requests on one box make the appliance evict
                # a session cache, and the evicted agent re-prefills its
                # whole context on its next turn.
                #
                # **This is the path every agent request takes**, so it is
                # where the claim has to be: the guard that only lived in
                # call_with_borrow() never saw chat traffic, and two
                # agents landed on one box anyway.
                #
                # **The refusal moves to the next box.** A busy box is
                # not an error - it is a box with no room right now, and
                # the other box may have plenty.
                claimed_ok, count = self._inflight_acquire(target, upstream)
                if not claimed_ok:
                    limit = self._inflight_limit(target, upstream)
                    last = {"ok": False,
                            "error": "%s is already serving %s" % (target.id, upstream),
                            "detail": (
                                "%d request(s) are in flight on %s and the limit "
                                "is %d. The cache headroom is sized for ONE "
                                "session's KV cache: two concurrent requests on "
                                "one box make the appliance evict a session "
                                "cache, and the evicted agent has to re-prefill "
                                "its whole context. This is retryable - use the "
                                "other box, or wait for this one."
                                % (count, target.id, limit)),
                            "target": target.id,
                            "status": 409,
                            "retryable": True,
                            "in_flight": count,
                            "limit": limit}
                    continue
                claimed = True
            if target.kind == "tiiny" and auto_load:
                # Check for an active lease before borrowing. A lease means
                # the model is already resident; no load needed.
                if caller and self._acquire_lease(target, upstream, caller):
                    # Lease exists: the model is already resident.
                    used_lease = True
                else:
                    b = self.borrow(target, upstream)
                    # A REFUSAL is not a load. `borrow` refuses by returning
                    # needed=False AND ok=False, and the old code only
                    # looked inside `if b.get("needed")` - so the refusal was
                    # dropped on the floor and the request went to the
                    # appliance anyway, which answered with its own generic
                    # 404 ("... is not loaded"). The mesh knew why. The
                    # caller was told something else.
                    if not b.get("ok", True):
                        # The refusal's STATUS and its retryability travel
                        # with it. A refusal that arrives as a bare 502
                        # tells the caller "the gateway is broken" when the
                        # truth is "the world says no, ask again" - and a
                        # 502 is not retryable, so the caller gives up on
                        # work that would have succeeded in a minute.
                        last = {"ok": False,
                                "error": f"could not load {upstream} on {target.id}",
                                "detail": b.get("error"), "target": target.id,
                                "status": b.get("status"),
                                "retryable": bool(b.get("retryable"))}
                        if b.get("loading"):
                            # Keep the distinction all the way out. A model
                            # that is loading is a model that will be there
                            # shortly; the caller is told to come back
                            # rather than given a dead end.
                            last.update({
                                "loading": True, "status": 503,
                                "model": upstream,
                                "retry_after_s": b.get("retry_after_s", LOADING_RETRY_S),
                                "error": b.get("error"),
                            })
                        if claimed:
                            # **The slot comes back.** This target is not
                            # going to serve the request, so it must not
                            # hold the box's session cache hostage - a
                            # leaked slot is a box that serves one request
                            # for the rest of the day.
                            self._inflight_release(target, upstream)
                            claimed = False
                        continue
                    if b.get("needed"):
                        borrowed = b
                        borrow_info = {"target": target.id, "model": upstream,
                                       "was_resident": b.get("was_resident", [])}
                        # Start a lease for multi-turn reuse.
                        if caller:
                            self._leases[(target.id, upstream, caller)] = {
                "evicted": list(b.get("evicted", [])),
                                "borrowed": True,
                                "was_resident": b.get("was_resident", []),
                                "expiry": time.time() + self._default_lease,
                            }

            try:
                for attempt in range(2):
                    status, resp, _ = _request(
                        target.base_url.rstrip("/") + "/chat/completions",
                        target.key(), method="POST", body=payload, timeout=timeout)
                    if status is not None:
                        if 200 <= status < 300 and isinstance(resp, dict):
                            # A thinking model that runs out of budget returns
                            # empty content and a full reasoning channel.
                            # `chat_template_kwargs` silences the Qwen family
                            # but not gpt-oss, which always reasons - so give
                            # it room once rather than returning nothing.
                            if _thinking_starved(resp) and int(
                                    payload.get("max_tokens") or 0) < THINKING_BUDGET:
                                payload["max_tokens"] = THINKING_BUDGET
                                status, resp, _ = _request(
                                    target.base_url.rstrip("/") + "/chat/completions",
                                    target.key(), method="POST", body=payload, timeout=timeout)
                            if not isinstance(resp, dict):
                                resp = {"error": "target returned a non-JSON body",
                                        "raw": str(resp)[:400]}
                            resp.setdefault("mesh_target", target.id)
                            resp["mesh_route"] = {
                                "target": target.id, "requested": want,
                                "served": upstream,
                                "how": "explicit" if want.startswith(target.id + "/") else "priority",
                                "tried": tried,
                                "borrowed": bool(borrowed),
                                "lease": used_lease,
                            }
                            if intent:
                                # **Requested versus served, stated.**
                                # A served candidate other than the
                                # first is a fact the caller can see,
                                # never a silent move.
                                resp["mesh_route"]["intent"] = {
                                    "class": intent.get("class"),
                                    "v": intent.get("v"),
                                    "candidates": intent.get("candidates"),
                                    "min_context": intent.get("min_context"),
                                    "served_target": target.id,
                                    "served_model": upstream,
                                    "queue_wait_s": 0,
                                }
                            return {"ok": True, "status": status, "payload": resp,
                                    "target": target.id, "attempts": attempt + 1,
                                    "borrowed": borrow_info}
                        if status == 429:
                            last = {"ok": False, "status": status, "payload": resp,
                                    "target": target.id, "attempts": attempt + 1,
                                    "borrowed": borrow_info,
                                    "error": f"target {target.id} returned HTTP 429 rate limit"}
                            # **An exact pin may NOT fail over to a cloud
                            # model.**
                            #
                            # A capability or default request may still use
                            # the configured secondary - that is policy the
                            # operator chose, and it is a different model
                            # doing different work, which the caller can
                            # see in the route.
                            #
                            # A pin is the caller naming a box AND a model.
                            # Failing that over to `openrouter/...` would
                            # answer the request with a different model on
                            # a different machine, and the caller would
                            # never know: the pin would be a suggestion.
                            # **A pin that cannot be served is refused with
                            # the upstream's own 429, so the caller can
                            # retry or choose something else.**
                            # **A request is target-qualified only when
                            # it names a target AND something after it.**
                            # A bare model id is not qualified even when
                            # it happens to spell a target's name - the
                            # mesh's own test target is called
                            # "mock-primary" and a bare "mock-primary" is
                            # a model request, not a pin.
                            head, sep, _rest = want.partition("/")
                            pinned = bool(sep) and head in self.by_id
                            chat_pol = self.policy.get("chat") or {}
                            sec_entry = (chat_pol.get("secondary") or "").strip()
                            sec_valid = bool(sec_entry) and sec_entry.lower() != "none"
                            fb_enabled = chat_pol.get("fallback_enabled") is not False

                            # **An intent request does not fail over.**
                            #
                            # The set is the WHOLE permission: the mesh
                            # never substitutes outside the intent's
                            # candidates. A bare model id is the one
                            # case where a cloud fallback is allowed -
                            # and an intent request is exactly the case
                            # where it is not, because the caller named
                            # the places the work may run.
                            #
                            # So an intent that cannot be placed is
                            # REFUSED, retryably, with the reason named -
                            # not quietly answered by a provider the
                            # caller did not ask for.
                            #
                            # **A caller that WANTS a cloud fallback says
                            # so by naming it in the candidate set.** The
                            # mesh walks that list in order, so a cloud
                            # candidate last in the set is exactly the
                            # caller's chosen fallback - and naming it is
                            # the consent. What is refused here is the
                            # mesh reaching for a provider on its own.
                            if sec_valid and fb_enabled and not pinned and not intent:
                                sec_target, sec_upstream = self._resolve_entry(sec_entry, "chat")
                                if sec_target and sec_target.id not in tried:
                                    is_cloud = (sec_target.kind != "tiiny") and not sec_target.is_local()
                                    if not (is_local_only and is_cloud):
                                        sys.stderr.write(
                                            f"[mesh:failover] {target.id} returned HTTP 429 -> failing over to {sec_entry}\n")
                                        fb_res = self.chat(sec_entry, body, timeout=timeout, auto_load=auto_load,
                                                           caller=caller, local_only=is_local_only)
                                        if fb_res.get("ok"):
                                            if isinstance(fb_res.get("payload"), dict) and "mesh_route" in fb_res["payload"]:
                                                fb_res["payload"]["mesh_route"]["failover_from"] = target.id
                                                fb_res["payload"]["mesh_route"]["failover_to"] = sec_entry
                                                fb_res["payload"]["mesh_route"]["failover_reason"] = "429 rate limit"
                                            return fb_res
                            break

                        # a real answer from the target: pass it through, even
                        # if it is an error the caller needs to see
                        return {"ok": False, "status": status, "payload": resp,
                                "target": target.id, "attempts": attempt + 1,
                                "borrowed": borrow_info,
                                "error": f"target {target.id} returned HTTP {status}"}
                    # status is None: a transport failure. Retry once, then
                    # move to the next target.
                    last = {"ok": False, "error": f"target {target.id} unreachable",
                            "detail": str(resp)[:300], "target": target.id}
                    if attempt == 0:
                        time.sleep(1.5)
            finally:
                # The slot comes back whatever happened - served,
                # refused, failed, or an exception in the unborrow. A
                # slot that is never given back is a box that serves one
                # request for the rest of the day, so the release is
                # NESTED inside the unborrow rather than beside it.
                try:
                    # Only unborrow when we actually borrowed and did not
                    # create a lease. A lease means the caller will
                    # return and we should keep the model resident.
                    if borrowed and not used_lease:
                        restored = self.unborrow(target, upstream,
                                             borrowed.get("was_resident", []),
                                             borrowed.get("evicted", []))
                        borrow_info = dict(borrow_info)
                        borrow_info["restored"] = restored
                finally:
                    if claimed:
                        self._inflight_release(target, upstream)
                        claimed = False

        return last

    def default_target(self) -> Target | None:
        if not self.targets:
            return None
        return sorted(self.targets, key=lambda t: t.priority)[0]

    # -- lifecycle (Tiiny only) -----------------------------------------
    def boot_target(self, target_id: str) -> dict:
        """Start a stopped local server, using the target's `boot` command.

        A target with a `boot` command - a stopped LM Studio server, say -
        can be brought up on demand. Without one, a down target stays
        down: there is nothing to run.

        The command is whatever the config says, so it is the operator's
        call, not the mesh's.
        """
        t = self.by_id.get(target_id)
        if t is None:
            return {"ok": False, "error": f"no target {target_id}"}
        if not t.boot:
            return {"ok": False, "error": f"{target_id} has no boot command"}
        import subprocess
        try:
            r = subprocess.run(t.boot, capture_output=True, text=True, timeout=120)
        except Exception as e:
            return {"ok": False, "error": f"boot failed: {type(e).__name__}: {e}"}
        return {"ok": r.returncode == 0, "target": target_id,
                "command": t.boot, "returncode": r.returncode,
                "output": (r.stdout or r.stderr or "")[-400:]}

    def restore(self, wait_s: int = 90) -> list[dict]:
        """Re-load the models a target is supposed to keep resident.

        A Tiiny unloads everything on reboot, so after the appliances come
        back the routes 404 until a model is loaded. This is the unattended
        restore path: check what is running, load what should be, and
        report what happened.

        The restore asks ``capacity.plan()`` for its decision, exactly as
        ``borrow()`` and ``lifecycle("start")`` do.  Every fact — the
        resident set, the weights, the active models, the reservations — is
        read fresh, counted once, and handed to the planner, and the plan's
        own answer is the answer.

        **It will not load a model that leaves the pool below the headroom
        floor.** The planner computes the arithmetic; the restore executes
        it. A refusal is a refusal: the model is skipped and reported, with
        the arithmetic that caused the refusal carried in the result.

        **It will not evict a model with work in flight.**  The planner
        refuses to name such a model in ``evict``, and when the only model
        that could stop is blocked, the restore cannot proceed and reports
        the refusal with the blocker named.

        **It does not double-count footprints.**  A model's weight is
        counted once — the plan's ``weights_before_pct`` is the set as it
        stands NOW, and the plan's ``weights_pct`` is the set after any
        planned evictions. The restore never adds a model's footprint into
        a running total and then adds it again when computing what fits.
        """
        results = []
        for t in self.targets:
            if t.kind != "tiiny" or not t.keep_resident:
                continue

            # Ask the planner what the restore would do to this target.
            plan = self.capacity_plan(t, t.keep_resident)

            # Reboot detection: no models running but keep_resident is
            # non-empty, and the NPU did not report a fault.
            st_npu, npu_payload, _ = _request(
                t.admin("/api/v1/npu/status"), t.key(), timeout=10)
            npu_reason = ""
            if isinstance(npu_payload, dict) and isinstance(npu_payload.get("npu"), dict):
                # **A reason that is PRESENT and NULL is still a null.**
                # `.get("reason", {})` only substitutes the default when the
                # key is ABSENT, so an appliance that reports
                # `"reason": null` - which tiiny-b does, because it has
                # never faulted - handed None to the next `.get()` and the
                # whole restore died with "'NoneType' object has no
                # attribute 'get'". Every startup logged six failed
                # attempts and the keep-resident models were never
                # restored. The `or {}` is what makes a null reason mean
                # "no reason" rather than "crash".
                npu_reason = (npu_payload["npu"].get("reason") or {}).get("message", "")

            st_mod, mod_payload, _ = _request(
                t.admin("/api/v1/models/running"), t.key(), timeout=10)
            running: set[str] = set()
            if isinstance(mod_payload, dict):
                for m in (mod_payload.get("running") or mod_payload.get("models") or mod_payload.get("model_ids") or []):
                    if isinstance(m, str):
                        running.add(m)
            elif isinstance(mod_payload, list):
                for m in mod_payload:
                    if isinstance(m, str):
                        running.add(m)

            reboot_detected = (
                len(running) == 0
                and len(t.keep_resident) > 0
                and npu_reason == ""
            )
            if reboot_detected:
                results.append({
                    "target": t.id,
                    "model": "_status",
                    "action": "reboot detected",
                    "running_before": 0,
                })

            # The plan says what has to evict first, and whether the
            # final set can proceed.  We must stop each evicted model
            # before loading anything, because the plan's "after"
            # arithmetic assumed they were gone.
            #
            # **And the eviction is VERIFIED.** A stop is a request, not
            # a fact: it races a model that is still loading and does
            # not always take. A model that is still resident after the
            # stop means the room was not made, and the load that
            # depends on it would breach the floor.
            for evict_model in plan.evict:
                r = self.lifecycle(t.id, evict_model, "stop")
                results.append({
                    "target": t.id,
                    "model": evict_model,
                    "action": "evict",
                    "ok": r.get("ok"),
                    "http": r.get("status"),
                    "reason": "capacity plan requires eviction",
                })
            # **Which models are still there?** `None` means the
            # catalogue could not be read, so the eviction cannot be
            # verified - and an unverifiable eviction is not an
            # eviction, so nothing is loaded on this target.
            still = self._still_resident(t, plan.evict)
            if still is None:
                results.append({
                    "target": t.id,
                    "model": "_status",
                    "action": "refused",
                    "ok": False,
                    "reason": ("the catalogue could not be read, so the "
                               "eviction cannot be verified and nothing was "
                               "loaded"),
                })
                continue
            if still:
                results.append({
                    "target": t.id,
                    "model": ", ".join(still),
                    "action": "evict failed",
                    "ok": False,
                    "reason": ("still resident after the stop, so the room the "
                               "plan assumed was not made and nothing was "
                               "loaded"),
                    "still_resident": list(still),
                })
                continue

            # Now load keep_resident models.  The plan has already
            # decided what fits and what does not; we just follow its
            # lead.  A model is resident (skip) or not yet resident
            # (start).
            for model in t.keep_resident:
                # If this model is already running, skip it.
                if model in running:
                    results.append({
                        "target": t.id,
                        "model": model,
                        "action": "already resident",
                    })
                    continue

                # If this model is on the evict list, it was just
                # stopped — load it back (it IS the keep-resident set
                # after all; the evict list exists only because the
                # plan found the model resident but wanted something
                # else loaded alongside it).
                if model in plan.evict:
                    r = self.lifecycle(t.id, model, "start")
                    row = {"target": t.id, "model": model, "action": "start",
                           "ok": r.get("ok"), "http": r.get("status")}
                    # **And the start is VERIFIED.** A start is a request
                    # too: it can be refused, or still be loading when
                    # the box is read back. The restore's `wait_s`
                    # parameter existed and was never used, so the
                    # restore reported a model as started without
                    # knowing whether it came up.
                    if r.get("ok"):
                        row["resident"] = self.wait_resident(t.id, model, wait_s=wait_s)
                        row["ok"] = row["resident"] == "running"
                        if not row["ok"]:
                            row["reason"] = ("the start was accepted but %s is %s "
                                             "after %ss" % (model, row["resident"], wait_s))
                    results.append(row)
                    continue

                # If the plan says this cannot proceed (blocked or
                # oversized), skip with the planner's reason.
                if not plan.can_proceed:
                    # Find the blocker that involves this model.
                    blocker = next(
                        (b for b in plan.blocked if b["model"] == model), None)
                    if blocker:
                        results.append({
                            "target": t.id,
                            "model": model,
                            "action": "skipped",
                            "reason": blocker.get("detail", plan.reason),
                        })
                        continue

                # The plan says it can proceed; load it.
                r = self.lifecycle(t.id, model, "start")
                row = {"target": t.id, "model": model, "action": "start",
                       "ok": r.get("ok"), "http": r.get("status")}
                # **And the start is VERIFIED.** A start is a request
                # too: it can be refused, or still be loading when the
                # box is read back. The restore's `wait_s` parameter
                # existed and was never used, so the restore reported a
                # model as started without knowing whether it came up.
                if r.get("ok"):
                    row["resident"] = self.wait_resident(t.id, model, wait_s=wait_s)
                    row["ok"] = row["resident"] == "running"
                    if not row["ok"]:
                        row["reason"] = ("the start was accepted but %s is %s "
                                         "after %ss" % (model, row["resident"], wait_s))
                results.append(row)

        return results

    def wait_resident(self, target_id: str, model: str, wait_s: int = 90) -> str:
        """Poll the device until a model is resident. Returns its status."""
        t = self.by_id.get(target_id)
        if t is None:
            return "unknown target"
        deadline = time.time() + wait_s
        status = "unknown"
        while time.time() < deadline:
            state = catalogue(t)
            for r in state["models"]:
                if r["model_id"] == model:
                    status = r.get("status") or "unknown"
                    if status == "running":
                        return status
            time.sleep(4)
        return status

    def lifecycle(self, target_id: str, model: str, action: str,
                  evict: bool = False, consent: bool = False) -> dict:
        """download | start | stop on a Tiiny, over the device's own HTTP API.

        Records a failed start in the SHARED ledger (`_FAILED_STARTS`),
        which is module-level because the gateway builds a fresh Mesh
        for every request - a counter on the instance would count
        nothing, which is how a refusal was forgotten the instant it was
        recorded. When a start receives an HTTP refusal (400/403/404)
        from the appliance the failure is recorded as permanent (the box
        will not run this model) rather than transient (timeout, 503,
        dropped connection). This prevents re-downloading 48 GB to learn
        the same thing twice, and the entry EXPIRES after an hour: a
        refusal is one attempt, not a verdict.

        The shape of a failed start entry is:
            {
              "refusal": "<the appliance's error message>",
              "timestamp": <time.time() when recorded>,
            }
        """
        t = self.by_id.get(target_id)
        if t is None:
            return {"ok": False, "error": f"no target {target_id}"}
        if t.kind != "tiiny":
            return {"ok": False, "error": f"{target_id} is not an appliance; it has no model lifecycle"}
        if action == "stop":
            mode = getattr(t, "effective_keep_resident_mode", None)
            if callable(mode):
                mode = mode()
            elif mode is None:
                mode = getattr(t, "keep_resident_mode", "") or "none"
            keep = getattr(t, "keep_resident", None) or []
            if mode == "strict" and model in keep:
                if not consent:
                    return {
                        "ok": False,
                        "status": 409,
                        "error": f"cannot stop '{model}' on {target_id}: it is configured as Strict Keep Resident and cannot be stopped without explicit user consent",
                        "reason": "strict_keep_resident",
                        "target": target_id,
                        "model": model,
                        "hint": "explicit user consent (consent=true with panel or master credential) is required to stop a strict keep-resident model",
                    }
        if action == "start":
            # A DIRECT start is an operator action: there is no request
            # afterwards to clean up after it, so it refuses a headroom
            # violation and says what would have to stop. It does not
            # quietly co-load a second 35B model beside the first, which
            # is how the pool ends up at 95% with nowhere to put the
            # caches - and how the box latches a PCIe transfer timeout
            # while still reporting itself ready.
            #
            # The plan runs whether or not the operator has consented, so
            # that `evict: true` can actually DO the stopping instead of
            # merely lifting the guard.
            try:
                _plan = self.capacity_plan(t, [model])
            except Exception:
                _plan = None
            if _plan is not None and (_plan.evict or not _plan.can_proceed):
                if not _plan.can_proceed and _plan.blocked:
                    # Something has work in flight, or another agent holds
                    # it. Even an operator's consent does not reach that.
                    return {"ok": False, "status": 409,
                            "error": ("%s does not fit on %s and %s cannot "
                                      "be stopped: %s"
                                      % (model, target_id,
                                         ", ".join(b["model"] for b in _plan.blocked),
                                         "; ".join("%s (%s)" % (b["model"],
                                                               b.get("detail")
                                                               or b.get("reason", ""))
                                                   for b in _plan.blocked))),
                            "capacity": _plan.as_dict(),
                            "blocked": list(_plan.blocked),
                            "hint": "try again once the appliance is free"}
                if not evict:
                    # The arithmetic as it is NOW - 48 + 47 + 20 = 115 -
                    # because that is the sentence that refuses. The
                    # after-picture (67%) says nothing about why anything
                    # had to stop.
                    return {"ok": False, "status": 409,
                            "error": ("%s does not fit on %s with the cache "
                                      "headroom: the weights are %.0f%% of the "
                                      "NPU and the caches need %.0f%% more, so "
                                      "it does not fit. It would need %s to stop."
                                      % (model, target_id,
                                         _plan.weights_before_pct,
                                         _plan.headroom_pct,
                                         ", ".join(_plan.evict) or "nothing")),
                            "capacity": _plan.as_dict(),
                            "would_evict": list(_plan.evict),
                            "blocked": list(_plan.blocked),
                            "hint": "retry with evict=true to stop those models first"}
                # The operator said yes. **The stopping has to happen
                # here** - a flag that only lifts the guard would let the
                # co-load happen silently, which is the exact thing this
                # guard exists to prevent.
                # **And it has to be VERIFIED.** A stop is a request,
                # not a fact: it races a model that is still loading and
                # does not always take. The start below assumes the room
                # was made.
                for _mid in _plan.evict:
                    self.lifecycle(target_id, _mid, "stop")
                _still = self._still_resident(t, _plan.evict)
                if _still is None:
                    return {"ok": False, "status": 409,
                            "error": ("the catalogue of %s could not be read, so "
                                      "the eviction of %s cannot be verified and "
                                      "%s was not started."
                                      % (target_id,
                                         ", ".join(_plan.evict) or "the plan",
                                         model)),
                            "retryable": True,
                            "target": target_id, "model": model}
                if _still:
                    return {"ok": False, "status": 409,
                            "error": ("%s is still resident on %s after the stop, "
                                      "so %s was not started: the pool is "
                                      "exactly what the headroom floor forbids."
                                      % (", ".join(_still), target_id, model)),
                            "retryable": True,
                            "still_resident": list(_still),
                            "would_evict": list(_plan.evict),
                            "target": target_id, "model": model}
        status, payload, _ = _request(
            t.admin(f"/api/v1/models/{model}/{action}"), t.key(), method="POST", body={})
        ok = status is not None and 200 <= status < 300
        # Record permanent failures (refusals) but not transients.
        # A refusal is a 4xx from the appliance: "this model will not
        # run here". A transient is a timeout, 503, or dropped connection.
        if not ok and action == "start" and isinstance(status, int) and 400 <= status < 500:
            reason = ""
            if isinstance(payload, dict):
                reason = payload.get("error", {}).get("message", "") or str(payload.get("error") or payload.get("message", ""))
            if not reason:
                reason = f"HTTP {status}"
            self._record_failed_start(target_id, model, reason)
        return {"ok": ok, "status": status, "target": target_id, "model": model,
                "action": action, "detail": payload if not isinstance(payload, dict) else payload}

    # -- pools (capacity-aware) ------------------------------------------
    def pools(self) -> dict:
        """NPU capacity for every Tiiny target, never summed into one.

        Each Tiiny in the estate is its own pool: a client that knows the
        NPU footprint of a model can pick the right appliance without a
        central aggregator.  The mesh never collapses these into a single
        pool because that hides where the memory actually lives.
        """
        pools_list = []
        for target in self.targets:
            if target.kind != "tiiny":
                continue
            st_npu, npu_payload, _ = _request(
                target.admin("/api/v1/npu/status"), target.key(), timeout=10)
            st_mod, mod_payload, _ = _request(
                target.admin("/api/v1/models/running"), target.key(), timeout=10)
            mem_used_mb = 0.0
            mem_total_mb = 0.0
            if isinstance(npu_payload, dict):
                devices = npu_payload.get("devices") or []
                for dev in devices:
                    if not isinstance(dev, dict):
                        continue
                    mem_used_mb += dev.get("mem_used_mb") or 0.0
                    mem_total_mb += dev.get("mem_total_mb") or 0.0
            if not mem_total_mb:
                mem_total_mb = 49024.0
            if not mem_used_mb and isinstance(npu_payload, dict):
                for dev in npu_payload.get("devices") or []:
                    if isinstance(dev, dict):
                        mem_used_mb += dev.get("mem_used_mb") or 0.0
            mem_free_mb = max(0.0, mem_total_mb - mem_used_mb)
            util_percent = round((mem_used_mb / mem_total_mb) * 100.0, 1) if mem_total_mb else 0.0
            resident_models = []
            if isinstance(mod_payload, dict):
                resident_models = mod_payload.get("running") or mod_payload.get("models") or mod_payload.get("model_ids") or []
            elif isinstance(mod_payload, list):
                resident_models = [m for m in mod_payload if isinstance(m, str)]
            status_npu = st_npu if st_npu is not None else None
            pools_list.append({
                "target": target.id,
                "name": target.id,
                "address": target.admin_url.split("//", 1)[-1].split(":")[0] if target.admin_url else "",
                "npu_status": npu_payload.get("npu", {}).get("status", "unknown") if isinstance(npu_payload, dict) else "unknown",
                "npu_reason": (
                    ""
                    if not isinstance(npu_payload, dict)
                    or not isinstance(npu_payload.get("npu"), dict)
                    else (
                        (npu_payload["npu"].get("reason") or {}).get("message", "")
                    )
                ),
                "mem_used_mb": round(mem_used_mb, 1),
                "mem_total_mb": round(mem_total_mb, 1),
                "mem_free_mb": round(mem_free_mb, 1),
                "util_percent": util_percent,
                "resident_models": resident_models,
                "ok": status_npu == 200,
            })
        return {"ok": True, "pools": pools_list}

# --------------------------------------------------------------------------
# health
# --------------------------------------------------------------------------

def health(target: Target) -> dict:
    """Can this target answer right now, and how fast."""
    t0 = time.time()
    status, payload, _ = _request(target.models_url(), target.key(), timeout=8)
    ms = int((time.time() - t0) * 1000)
    ok = status == 200
    models = 0
    if ok:
        if isinstance(payload, dict):
            items = payload.get("data") or payload.get("models") or []
        elif isinstance(payload, list):
            items = payload
        else:
            items = []
        models = len(items)
    return {"target": target.id, "kind": target.kind, "ok": ok, "http": status,
            "ms": ms, "models": models, "url": target.base_url}
