#!/usr/bin/env python3
"""Uncommon Agency gateway: one OpenAI-compatible endpoint for every target.

This is the piece that makes the whole fleet usable. The panel's own
gateway serves one device; this serves all of them:

    POST /v1/chat/completions   -> routed by model id
    GET  /v1/models              -> the merged catalogue, one row per model
    GET  /v1/models/<id>         -> one model, with its target
    GET  /mesh/targets           -> every target, its health and its models
    POST /mesh/lifecycle         -> download / start / stop, on a Tiiny

Model ids are namespaced as "target/model" so two boxes that both serve
"Qwen/Qwen4-35B-A3B" stay distinguishable. A bare model id resolves
through the mesh's priority order.

Standard library only, like the panel it sits beside.
"""

from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import unquote_plus
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import mesh as M  # noqa: E402
from . import mesh_amc  # noqa: E402
from . import openrouter  # noqa: E402
from . import minimax_quota  # noqa: E402
from . import activity  # noqa: E402
from . import reservations as RESV  # noqa: E402
from . import vault  # noqa: E402
from . import config_paths  # noqa: E402
from . import ledger  # noqa: E402
from . import lan_keys  # noqa: E402
from . import agent_registry  # noqa: E402
from . import intent as intent_mod  # noqa: E402
from . import manifest_resolver as manifest_resolver_mod  # noqa: E402
from . import manifest_overrides as manifest_overrides_mod  # noqa: E402
from . import config_engine  # noqa: E402

#: The live activity monitor. One per gateway process; the sampler
#: thread fills it and the read routes serve from it. Created below,
#: once _load_mesh exists.
ACTIVITY: "activity.ActivityMonitor"

CONFIG = config_paths.env("TIINY_MESH_CONFIG", str(M.DEFAULT_CONFIG))
PORT = int(config_paths.env("TIINY_MESH_PORT", "8767"))
# The key file is overridable so a copy of this project does not share -
# or create - the live gateway's key.
KEY_FILE = config_paths.env(
    "TIINY_MESH_KEY_FILE", str(config_paths.path("gateway_key")))
LOG_FILE = config_paths.env("TIINY_MESH_LOG", str(config_paths.path("gateway.log")))


def _bind_host() -> str:
    """Where the gateway listens. Loopback unless it is told otherwise.

    The bind is opt-in on purpose. A gateway that answers on the network
    is a gateway on the network, and the thing that makes that safe is
    the key on every read - so the two are set together or not at all.
    """
    return (config_paths.env("TIINY_MESH_BIND") or "127.0.0.1").strip() or "127.0.0.1"


#: The address the gateway listens on, and whether that is beyond
#: loopback. Beyond loopback means "on the network", and on the network
#: nothing is a public read.
BIND_HOST = _bind_host()
EXPOSED = BIND_HOST not in ("127.0.0.1", "::1", "localhost")





def _lan_address() -> str:
    """This machine's address on the LAN.

    The trick is a UDP socket that connects and never sends: the
    kernel picks the route it would take, and the local end tells us
    which address that is. No packet leaves the machine.
    """
    import socket as _socket
    try:
        probe = _socket.socket(_socket.AF_INET, _socket.SOCK_DGRAM)
        try:
            probe.connect(("192.0.2.255", 1))
            return probe.getsockname()[0]
        finally:
            probe.close()
    except OSError:
        return ""





#: The mDNS advertiser this gateway started, so it can be stopped when
#: the gateway stops.
#:
#: `dns-sd -P` runs until it is killed, and the advertiser is started
#: in its own session so it survives the gateway's own death - which is
#: right for a crash, and wrong for a restart. Every restart used to
#: leave an orphan advertising the same name, and after a few restarts
#: the name resolved to several processes that all claimed to be the
#: panel. Seven such orphans had accumulated by 2026-12-11.
#:
#: The gateway stops what it started.
_ADVERTISER: list = []


def _stop_advertiser() -> None:
    """Stop the mDNS advertiser, if this gateway started one."""
    for proc in list(_ADVERTISER):
        try:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                proc.kill()
        except Exception:  # noqa: BLE001
            pass
        finally:
            _ADVERTISER.remove(proc)


def _install_shutdown_handlers() -> None:
    """Stop the advertiser when the gateway is told to stop.

    launchd stops this gateway with SIGTERM, and a SIGTERM does not
    unwind the stack, so the `finally` in main() never runs and the
    advertiser would survive it. Without this, every `launchctl
    unload` of the LAN gateway added another process advertising the
    name.

    The handler raises SystemExit, which unwinds through
    serve_forever() into main()'s finally - so the normal cleanup path
    runs as well as this one.
    """
    import signal as _signal

    def _bye(signum, frame):  # noqa: ANN001
        _stop_advertiser()
        raise SystemExit(0)

    for sig in (_signal.SIGTERM, _signal.SIGINT):
        try:
            _signal.signal(sig, _bye)
        except (OSError, ValueError):
            # Not the main thread, or the platform does not allow it.
            pass


def _advertise_mdns(tls: bool = False) -> None:
    """Advertise the panel on the LAN under a name a person can type.

    mDNS is DISCOVERY only. It says where the service is; the key still
    decides who may use it, and nothing changes about that. The name is
    unregistered and the address is this machine's own, so the URL works
    from any machine on the LAN with no setup, and it survives the
    machine's address changing - which a hardcoded DNS record does not.

    The port stays in the URL: dropping it needs a privileged bind, and
    on macOS that needs root.

    The service type follows the scheme. It used to be hardcoded
    `_http._tcp`, which was right while the LAN bind served plaintext
    and wrong the moment a certificate was configured: the advertised
    URL said `http://` while the server answered `https://`, and a
    browser that trusted the advertisement was then talking to the
    wrong scheme. A client that resolves the name from this record gets
    the scheme it expects.
    """
    import subprocess as _subprocess
    if sys.platform != "darwin":
        return
    address = _lan_address()
    if not address:
        return
    service = "_https._tcp" if tls else "_http._tcp"
    scheme = "https" if tls else "http"
    try:
        proc = _subprocess.Popen(
            ["dns-sd", "-P", "Uncommon Agency", service, "local",
             str(PORT), "uncommonagency.local", address],
            stdout=_subprocess.DEVNULL, stderr=_subprocess.DEVNULL,
            start_new_session=True)
        _ADVERTISER.append(proc)
        sys.stderr.write(
            "  advertised on the LAN as %s://uncommonagency.local:%d/\n"
            % (scheme, PORT))
    except (OSError, ValueError) as exc:
        sys.stderr.write("  mDNS advertisement failed: %s\n" % exc)






def _agent_label(handler) -> str:
    """The human-readable label from X-Tiiny-Agent, or empty string.

    This header survives as a label for operator convenience.  It is
    NOT the thing that identifies an agent — identity comes from a
    registered agent's key, verified by the agent registry.
    """
    name = handler.headers.get("X-Tiiny-Agent") or ""
    if not name:
        q = handler.path.split("?", 1)[1] if "?" in handler.path else ""
        for part in q.split("&"):
            if part.startswith("agent="):
                name = unquote_plus(part[len("agent="):])
                break
    return name.strip()





def _resolve_agent_id(presented_key: str) -> str:
    """Resolve a presented key to a registered agent id, or \"unattributed\".

    On loopback an unregistered agent is allowed and its traffic is
    bucketed as unattributed, exactly as it was before: a local install
    with no registry is an ordinary thing to be.

    On a LAN bind an agent MUST be registered AND present a key.  A
    revoked agent's key stops working on its next request.

    Returns the registered agent id string, or the constant
    ``ledger.UNATTRIBUTED`` when the key cannot be attributed to any
    registered agent.
    """
    if not presented_key:
        return ledger.UNATTRIBUTED
    info = agent_registry.resolve_agent(presented_key)
    return info["agent"]




def _log_ignored_intent(agent, reason):
    """Say that an intent was ignored, and why.

    **An ignored intent is a reinterpretation of the request**, so it
    has to be legible. Without this line, an operator reading the log
    sees a request that was served and cannot tell that the caller
    asked for something the mesh did not do.
    """
    try:
        sys.stderr.write(
            "[mesh:intent] ignored an intent from %r: %s\n" % (agent, reason))
    except Exception:
        pass


def _intent_for(handler, agent, mesh, body=None):
    """The scheduling intent on this request, if it is allowed to have one.

    **Trust is the whole question here.** The intent is a claim. It is
    honoured only when the VERIFIED identity holds the `schedule`
    scope - which is a different thing from `reserve`, which is about
    holding a box.

    **An unauthorised intent is ignored**, and the request is treated as
    the hard pin it appears to be: one box, one model, and a refusal if
    that box cannot serve it.

    **Two ways in, one trust rule.** The header is the shape Pax named,
    and a client that can set headers uses it. But Hermes' custom
    provider fields are a whitelist, and `extra_headers` is not on it -
    so a delegated route's header is dropped before the request is
    built. `extra_body.ua_intent` is on it, and it reaches the body the
    gateway already reads. **Both are trusted identically.**
    """
    raw = handler.headers.get(intent_mod.INTENT_HEADER)
    if raw is None and isinstance(body, dict):
        raw = body.get(intent_mod.INTENT_BODY_FIELD)
    if raw is None:
        return None
    if isinstance(raw, (dict, list)):
        raw = json.dumps(raw)
    parsed, reason = intent_mod.parse_intent(raw)
    if parsed is None:
        _log_ignored_intent(agent, reason)
        return None
    try:
        allowed = agent_registry.check_scope(agent, intent_mod.INTENT_SCOPE)
    except Exception:
        allowed = False
    if not allowed:
        _log_ignored_intent(
            agent, "the identity %r does not hold the %r scope"
            % (agent, intent_mod.INTENT_SCOPE))
        return None
    try:
        sys.stderr.write(
            "[mesh:intent] %r placed a %r job against %d candidate(s)\n"
            % (agent, parsed.get("class"), len(parsed.get("candidates") or [])))
    except Exception:
        pass
    return parsed


def _record_refusal(m, agent, requested, result):
    """A refusal is a ledger row too.

    **A request that was refused still happened.** It cost a queue
    position, it cost the caller a retry, and it is the fact an
    operator needs when the question is "why did my job not run?".

    The ledger carried no `status: 409` lines at all - refusals were
    invisible to the next reader, and an invisible refusal reads like a
    job that simply did not happen.
    """
    row = {
        "agent": agent,
        "source": "mesh",
        "target": result.get("target") or "",
        "model": result.get("model") or requested,
        "requested_model": requested,
        "status": result.get("status"),
        "counted": False,
        "refused": True,
        "reason": result.get("error") or "",
    }
    detail = result.get("detail")
    if detail:
        row["detail"] = detail
    route = (result.get("payload") or {}).get("mesh_route") if isinstance(
        result.get("payload"), dict) else None
    if isinstance(route, dict) and route.get("failover_from"):
        row["failover_from"] = route.get("failover_from")
        row["failover_to"] = route.get("failover_to")
        row["failover_reason"] = route.get("failover_reason")
        row["requested"] = requested
        row["served"] = route.get("served") or row.get("model")
        row["reason"] = route.get("failover_reason") or result.get("error") or ""
    if isinstance(route, dict) and isinstance(route.get("intent"), dict):
        row["intent_class"] = route["intent"].get("class")
        row["intent_version"] = route["intent"].get("v")
    try:
        meta = agent_registry.metadata_for(agent) if agent else {}
    except Exception:
        meta = {}
    if meta.get("job_id"):
        row["job_id"] = meta["job_id"]
        if meta.get("job_name"):
            row["job_name"] = meta["job_name"]
    ledger.record(row)


def _fingerprint(key: str) -> str:
    """A short, non-reversible tag for a key.

    The log is a world-readable file. Printing the key into it would put
    a bearer token on disk in the clear, so the log gets a fingerprint
    instead - enough to tell two keys apart, useless to anyone who finds
    the file.
    """
    import hashlib
    return hashlib.sha256(key.encode()).hexdigest()[:8]

def _key():
    """The gateway's own key, so other apps can be given one."""
    try:
        with open(KEY_FILE) as fh:
            k = fh.read().strip()
        if k:
            return k
    except OSError:
        pass
    k = uuid.uuid4().hex
    try:
        os.makedirs(os.path.dirname(KEY_FILE), exist_ok=True)
        with open(KEY_FILE, "w") as fh:
            fh.write(k)
        os.chmod(KEY_FILE, 0o600)
    except OSError:
        pass
    return k

def _background_path(m) -> str:
    """The user's own graphic for the dashboard background, if any."""
    for src in (m.raw.get("ui") or {}).get("background_image"), \
               (m.raw.get("theme") or {}).get("background_image"):
        if src:
            return str(src)
    return ""

def _sync_hermes_fallback(provider: str, model: str) -> bool:
    """Sync Hermes agent delegation.fallback_providers in ~/.hermes/config.yaml."""
    try:
        import re
        cfg_path = Path.home() / ".hermes" / "config.yaml"
        if not cfg_path.exists():
            return False
        content = cfg_path.read_text(encoding="utf-8")
        pattern = r"fallback_providers:\s*\n(\s*-\s*provider:\s*[\w:-]+\s*\n\s*model:\s*[\w./-]+)"
        replacement = f"fallback_providers:\n    - provider: {provider}\n      model: {model}"
        if re.search(pattern, content):
            new_content = re.sub(pattern, replacement, content, count=1)
            tmp = cfg_path.with_suffix(".tmp")
            tmp.write_text(new_content, encoding="utf-8")
            os.replace(tmp, cfg_path)
            return True
    except Exception:
        pass
    return False

def _ui_payload(m) -> dict:
    """Everything the dashboard needs, in one read.

    Read-only and unauthenticated: it is a loopback service and the data
    is a catalogue, not a credential. The policy WRITE is authenticated.
    """
    import time as _time
    rows = m.catalogue()
    by_target: dict = {}
    for r in rows:
        by_target.setdefault(r["target"], []).append(r)

    targets = []
    act_by_target: dict = {}
    if ACTIVITY:
        try:
            for entry in ACTIVITY.snapshot(include_history=False).get("targets") or []:
                act_by_target[entry.get("target")] = entry
        except Exception:
            act_by_target = {}
    for t in m.targets:
        h = M.health(t)
        trows = by_target.get(t.id, [])
        resident = [r["model_id"] for r in trows if r.get("status") == "running"]
        npu_pct = None
        npu_total = None
        if t.kind == "tiiny":
            st, payload, _ = M._request(t.admin("/api/v1/npu/status"), t.key(), timeout=20)
            if isinstance(payload, dict):
                for dev in payload.get("devices") or []:
                    npu_total = dev.get("mem_total_mb") or npu_total
                    used = dev.get("mem_used_mb")
                    if used and npu_total:
                        npu_pct = round(used * 100.0 / npu_total, 1)
        act = act_by_target.get(t.id) or {}
        targets.append({
            "id": t.id,
            "kind": t.kind,
            "health": "up" if h["ok"] else "down",
            "http": h["http"],
            "ms": h["ms"],
            "capabilities": t.capabilities,
            "priority": t.priority,
            "models_served": len([r for r in trows if r.get("routable")]),
            "models_total": len(trows),
            # What the target ITSELF offers. For a cloud target with a
            # routing allow-list this is the provider's real list, not
            # the handful the operator allowed - otherwise the card
            # reads "1 of 1 models" while OpenRouter serves hundreds.
            "provider_count": len((m.provider_catalogue(t.id) or {}).get("models") or []),
            "npu_used_percent": npu_pct,
            "npu_total_mb": npu_total,
            # live load, from the activity sampler
            "npu_load_percent": act.get("util_percent"),
            "npu_state": act.get("state"),
            "active_requests": act.get("active_requests"),
            "resident": resident,
            "note": t.note,
        })

    caps = {}
    for cap in ("chat", "embedding", "tts", "asr", "image_gen", "rerank",
                "vision", "ocr", "music_gen", "video_gen"):
        available = [r["mesh_id"] for r in rows if cap in (r.get("capabilities") or [])]
        if available:
            caps[cap] = {"available": available, "used_by": cap}

    ui = m.raw.get("ui") or {}
    theme = m.raw.get("theme") or {}
    bg = ui.get("background_image") or theme.get("background_image")
    accent = ui.get("accent") or theme.get("accent")

    return {
        "generated": _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime()),
        "version": _version(),
        "theme": {
            "background_image": bg,
            "background_url": ("http://127.0.0.1:%d/ui/background" % PORT) if bg else None,
            "accent": accent,
        },
        "policy": {cap: m.policy_for(cap) for cap in
                   ("chat", "embedding", "tts", "asr", "image_gen")},
        "targets": targets,
        "config_targets": m.raw.get("targets") or {},
        "auto_restore": m.raw.get("auto_restore", True),
        "pools": m.pools().get("pools", []),
        "capabilities": caps,
        "totals": {
            "targets": len(m.targets),
            "up": len([t for t in targets if t["health"] == "up"]),
            "models": len(rows),
            "chat_routable": len(m.chat_catalogue()),
            # how many capabilities have a PRIMARY set - a capability with
            # only a secondary is a fallback, not a route
            "capabilities_routed": len([
                c for c in m.policy if (m.policy.get(c) or {}).get("primary")]),
            "capabilities_with_fallback": len([
                c for c in m.policy if (m.policy.get(c) or {}).get("secondary")]),
        },
        "amc": mesh_amc.collect({"amc": m.raw.get("amc", {})}),
        "openrouter_credits": openrouter.credits(),
        "minimax_quota": minimax_quota.quota(),
        # Who holds which Tiiny, and for how much longer. Same question
        # the availability endpoint answers, folded into the snapshot so
        # the dashboard has it without a second round trip.
        "reservations": _reservations_view(m, act_by_target),
        # What the mesh knows about each appliance's corpus — the
        # sources it owns, the chunks they made, and the bytes of the
        # documents. The appliance's own store is bigger than this and
        # is counted by the appliance inside its "System" category; the
        # panel says which is which rather than presenting one as the
        # other.
        "vault": _vault_measure(),
        "cloud_fallback": {
            "current": "none" if not (((m.policy.get("chat") or {}).get("secondary") or "").strip()) or (((m.policy.get("chat") or {}).get("secondary") or "").strip()).lower() == "none" else "openrouter" if "openrouter" in (((m.policy.get("chat") or {}).get("secondary") or "").strip()) else "minimax" if "minimax" in (((m.policy.get("chat") or {}).get("secondary") or "").strip()) else "other",
            "model": (((m.policy.get("chat") or {}).get("secondary") or "").strip()) if (((m.policy.get("chat") or {}).get("secondary") or "").strip()) and (((m.policy.get("chat") or {}).get("secondary") or "").strip()).lower() != "none" else None,
        },
        # The switch, its meaning, and its current value, so the panel can
        # show the setting WITHOUT inventing a second description of it
        # somewhere else.
        "auto_restore": m.auto_restore_state(),
    }

#: GET paths that need no key. Read-only, loopback-only, and carrying no
#: credential: the dashboard page, its data, and the background image.
_PUBLIC_READS = {"/", "/ui", "/mesh/ui", "/ui/data", "/ui/background",
                 "/mesh/background", "/mesh/health", "/mesh/targets",
                 "/targets", "/mesh/catalogue", "/catalogue", "/mesh/models", "/models", "/mesh/policy",
                 "/mesh/config", "/mesh/openrouter/credits", "/mesh/credits",
                 "/mesh/amc", "/mesh/readme", "/readme", "/mesh/fallback",
                 "/mesh/minimax/quota", "/mesh/minimax", "/mesh/pools", "/pools",
                 "/mesh/activity", "/activity", "/mesh/find", "/find",
                 "/mesh/storage", "/storage",
                 "/mesh/manifest", "/manifest",
                 "/mesh/manifest/overrides", "/manifest/overrides",
                 "/mesh/config/auto_restore",
                 "/mesh/config/keep_resident",
                 "/mesh/upgrade/status"}

def _load_upgrade():
    """Import the upgrade helper in both installed-package and flat-tree layouts."""
    import importlib
    import importlib.util
    if __package__:
        try:
            return importlib.import_module(f"{__package__}.upgrade")
        except ImportError:
            pass
    try:
        return importlib.import_module("uncommon_agency.upgrade")
    except ImportError:
        pass
    here = Path(__file__).resolve().parent
    for cand in (here / "upgrade.py", here / "uncommon_agency" / "upgrade.py"):
        if cand.exists():
            spec = importlib.util.spec_from_file_location("ua_upgrade", str(cand))
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
    raise ImportError("upgrade module is not available in this installation")


def _version() -> str:
    """The version of the code that is actually running.

    This file lives in two layouts, and they answer "what version are
    you" differently:

      * the installed package - the package's ``__init__.py`` declares
        it, and the installer's metadata says what it actually put on
        disk. These agree, and the installer's word wins.
      * a separately deployed copy - a file next to this one, named
        VERSION, written by whoever deployed it. There is no package
        around it, and the installed distribution's version says what
        PIP has, not what is SERVING. On a machine where the two differ
        - which is exactly the machine where an upgrade can half-work -
        reading the wrong one is how you report a false success.

    So: the stamp next to the running file first, then the package's own
    declaration, then the installer's metadata.
    """
    import re
    here = os.path.dirname(os.path.abspath(__file__))
    try:
        with open(os.path.join(here, "VERSION"), encoding="utf-8") as fh:
            stamp = fh.read().strip()
        if stamp:
            return stamp
    except OSError:
        pass
    try:
        from . import __version__        # the installed package
        return __version__
    except ImportError:
        pass
    for candidate in (os.path.join(here, "__init__.py"),
                      os.path.join(here, "uncommon_agency", "__init__.py")):
        try:
            with open(candidate, encoding="utf-8") as fh:
                found = re.search(r'^__version__\s*=\s*"([^"]+)"', fh.read(), re.M)
        except OSError:
            continue
        if found:
            return found.group(1)
    try:
        from importlib.metadata import version as _dist_version
        return _dist_version("uncommon-agency")
    except Exception:
        return "unknown"


def _load_mesh():
    return M.Mesh.load(CONFIG)

def _openai_error(message: str, detail: str | None = None,
                   status: int = 500) -> dict:
    """An error body in the shape an OpenAI client expects.

    **The wire format is `{"error": {"message": ..., "type": ...}}` -
    an OBJECT under "error", not a string.** A client that reads
    `error.message` finds nothing when "error" is a string, and the
    sensible conclusion is that the response was malformed.

    **That is exactly what happened.** A delegated agent asked for a
    model the appliance was too busy to serve; the mesh answered 409
    with a refusal that said WHY in plain English - the weights, the
    headroom, the model that had work in flight - and the agent was
    told the request was malformed. The information was there and
    the shape hid it.

    The message stays in `error.message`, the reason in
    `error.detail`, and the flat `detail` remains beside it for the
    panel and the CLI.
    """
    return {
        "error": {
            "message": str(message or "request failed"),
            "type": ("capacity_refusal" if status == 409 else
                     "server_error" if status >= 500 else
                     "invalid_request_error"),
            "code": str(status),
            "param": None,
            "detail": detail or "",
        },
        "detail": detail or "",
    }

def _inference_error(payload, status: int = 500,
                     borrow: dict | None = None) -> dict:
    """An error body for an OpenAI-compatible inference route.

    **Every `/v1/*` route answers errors in ONE shape**, because the
    shape is what the client reads: `{"error": {"message", "type",
    "code", "detail"}}`. A flat `{"error": "..."}` is invisible to a
    client that reads `error.message`, and the only conclusion it
    can reach is "malformed" - which is how a capacity refusal
    reached an agent as a complaint about the request.

    The borrow's structured fields ride along (`capacity`,
    `blocked`, `retryable`, `evicted`) because they are the REASON,
    not decoration: a refusal that says only "no" is a wall, and a
    refusal that says "95% of the NPU, and this model has work in
    flight" is an answer.
    """
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        body = dict(payload)
    elif isinstance(payload, dict) and payload.get("error"):
        body = _openai_error(payload.get("error"),
                             payload.get("detail"), status)
        for key, value in payload.items():
            if key not in ("error", "detail"):
                body.setdefault(key, value)
    elif isinstance(payload, dict) and payload.get("message"):
        body = _openai_error(payload.get("message"),
                             payload.get("detail"), status)
    else:
        body = _openai_error(str(payload or "request failed"),
                             None, status)
    if borrow:
        if borrow.get("retryable"):
            body["retryable"] = True
            body["error"]["retryable"] = True
        for key in ("capacity", "blocked", "evicted", "still_resident",
                    "loading", "model", "target", "retry_after_s",
                    "was_resident"):
            if key in borrow and key not in body:
                body[key] = borrow[key]
    return body

def _send_inf(self, st, payload, borrow: dict | None = None,
              headers: dict | None = None) -> None:
    """Send an inference response, normalising any error body.

    One helper for every `/v1/*` route, so no route can drift into
    the flat shape on its own.

    `headers` are the response headers the route needs - a
    `Retry-After` on a refusal that is worth retrying, for instance.
    They used to have nowhere to go: the chat route passed one and
    the helper had no parameter for it, so the call raised a
    TypeError and the client was told the GATEWAY was broken
    (HTTP 500) when the truth was that the model was still loading
    and would be there in twenty seconds.
    """
    code = st or 502
    if code >= 400:
        self._send(code, _inference_error(payload, code, borrow),
                   headers=headers)
        return
    self._send(code, payload, headers=headers)

def _borrow_status(borrow: dict | None) -> int:
    """The HTTP status for a borrow that did not produce a call.

    A refusal is **409** and a model that is still loading is **503**.
    Both are retryable, and neither is 502 — 502 says "the gateway is
    broken", and nobody retries that.

    The borrow's own status can be the STRING ``"loading"``, so it is
    MAPPED and not cast: ``int("loading")`` raises ValueError, and a
    handler that raises while answering a refusal answers with a
    stack trace instead of the refusal. Pax found this in the
    uncommitted change, before it shipped.
    """
    borrow = borrow or {}
    status = borrow.get("status")
    if isinstance(status, int):
        return status
    if borrow.get("loading") or status == "loading":
        return 503
    return 502

# The monitor needs _load_mesh, so it is built here rather than at the
# top of the file.
ACTIVITY = activity.ActivityMonitor(_load_mesh)

def _parse_multipart(raw: bytes, ctype: str, encoding: str | None) -> dict:
    """Pull the fields out of a multipart/form-data body.

    The ASR endpoint takes an audio file, so the gateway has to be able
    to read a multipart body. This is deliberately minimal: it returns
    the text fields and the first file part, so a caller can re-encode
    the request upstream.
    """
    import email.parser
    import email.policy

    header = f"Content-Type: {ctype}\r\nMIME-Version: 1.0\r\n\r\n"
    if encoding and encoding.lower() == "gzip":
        import gzip
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(
        header.encode() + raw)
    out: dict = {"files": {}}
    if not msg.is_multipart():
        return out
    for part in msg.iter_parts():
        disp = part.get("Content-Disposition", "")
        name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if filename:
            out["files"][name] = {"filename": filename,
                                  "content_type": part.get_content_type(),
                                  "data": payload}
        else:
            out[name] = payload.decode("utf-8", "replace")
    return out

def _multipart_rebuild(fields: dict) -> tuple[bytes, str]:
    """Re-encode a parsed multipart body for an upstream target."""
    import email.generator
    import email.parser
    import email.policy

    boundary = "----meshboundary7f3a2c"
    parts = []
    for key, value in fields.items():
        if key == "files":
            for name, spec in (value or {}).items():
                parts.append(
                    f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; '
                    f'filename="{spec["filename"]}"\r\n'
                    f'Content-Type: {spec["content_type"]}\r\n\r\n'.encode()
                    + spec["data"] + b"\r\n")
        else:
            parts.append(
                f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n'
                .encode() + str(value).encode() + b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"

def _post_raw(url: str, bearer: str, body: bytes, ctype: str, timeout: int = 60):
    """POST a body that is not JSON - a multipart upload, for instance."""
    headers = {"Accept": "application/json"}
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    if ctype:
        headers["Content-Type"] = ctype
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        if url.startswith("https") and M._SSL is not None:
            resp_ctx = urllib.request.urlopen(req, timeout=timeout, context=M._SSL)
        else:
            resp_ctx = urllib.request.urlopen(req, timeout=timeout)
        with resp_ctx as resp:
            raw = resp.read()
            status = resp.status
            ctype_out = resp.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        raw = e.read()
        status = e.code
        ctype_out = e.headers.get("Content-Type", "")
    except Exception as e:
        return None, f"{type(e).__name__}: {e}", {}
    if "json" in (ctype_out or ""):
        try:
            return status, json.loads(raw.decode()), {}
        except Exception:
            return status, raw.decode("utf-8", "replace"), {}
    return status, raw, {}

# --------------------------------------------------------------------------
# OpenAI streaming - server-sent events
#
# A streaming client - OpenCode, the OpenAI SDK, anything that sends
# `stream: true` - expects SSE: `data: {json}` frames separated by a
# blank line, a `text/event-stream` content type, and a last frame of
# `data: [DONE]`.
#
# **The buffered path cannot serve that.** It reads the whole upstream
# body in one go and hands it back as JSON, so an event stream comes
# back as a JSON STRING - which no client can read - the upstream's
# own response headers are thrown away (and the content type is in
# them), and the token counts in the final chunk are never seen by the
# ledger.
#
# So the streaming path does its own upstream call. It opens the
# connection, keeps the response HEADERS, and copies the body across
# while it is still arriving: **a stream that is read to the end
# before the first byte goes out is not a stream.**
#
# The rules that protect the boxes are the same ones the buffered path
# obeys. The claim on a box's session cache is taken before the
# upstream is called and given back when the stream ends, and a second
# request for a box that is already serving the model is refused with
# the mesh's own retryable 409 - quickly, not queued behind the first
# stream and not dropped.
# --------------------------------------------------------------------------

#: The content type an OpenAI client expects for a stream.
SSE_CONTENT_TYPE = "text/event-stream"

#: How much of the upstream's stream is read at a time. Small enough
#: that the first token reaches the client promptly, large enough
#: that a long answer is not a syscall per byte.
STREAM_CHUNK_BYTES = 4096


def _wants_stream(handler, body) -> bool:
    """Does this request want a server-sent-event stream?

    **`stream: true` in the body is the usual way to ask.**
    `Accept: text/event-stream` is the other way, and a client that
    sends only that wants a stream too - so the header counts.

    **An explicit `stream: false` in the body wins.** A body that
    says the client does NOT want a stream is not overruled by a
    header.
    """
    if isinstance(body, dict) and "stream" in body:
        return bool(body.get("stream"))
    accept = (handler.headers.get("Accept") or "").lower()
    return SSE_CONTENT_TYPE in accept


def _refusal_body(result: dict) -> tuple[int, dict]:
    """The mesh's standard error body for a failed chat request.

    **One shape for every failure**, and the same shape the buffered
    path uses: `{"error": {...}}` with the message in `error.message`,
    the reason in `error.detail`, and `retryable` when the failure is
    worth another attempt.

    The structured fields ride along too - the box that refused, the
    model, the seconds to wait - because they are the REASON, not
    decoration: a refusal that says only "no" is a wall.

    The difference that matters: a refusal is retryable and a broken
    gateway is not. An agent that is told "no, ask again" comes back;
    one that is told "502" gives up.
    """
    status = _borrow_status(result)
    payload = result.get("payload")
    if payload is None:
        payload = _inference_error(
            {"message": result.get("error", "request failed"),
             "detail": result.get("detail")}, status, result)
    return status, payload


def _upstream_open(url: str, bearer: str, payload: dict, timeout: int) -> dict:
    """Open an upstream chat request and hand back the LIVE response.

    Returns a dict with four keys:

      * ``status`` - the upstream's HTTP status, or None when the
        upstream could not be reached at all;
      * ``headers`` - **the upstream's own response headers**, which is
        where the content type lives. The buffered path threw these
        away, and a stream cannot be framed without them;
      * ``response`` - the open response, to be read as it arrives;
      * ``error`` - what went wrong, when something did.

    **The body is NOT read here.** Reading it here is what made the
    old path a buffered path.
    """
    data = json.dumps(payload).encode()
    headers = {
        "Content-Type": "application/json",
        # The upstream is asked for a stream, and told that a whole
        # body is acceptable if that is all it can do.
        "Accept": "%s, application/json" % SSE_CONTENT_TYPE,
    }
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        if url.startswith("https") and M._SSL is not None:
            resp = urllib.request.urlopen(req, timeout=timeout, context=M._SSL)
        else:
            resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        # **A refusal is still an answer**, and it has headers and a
        # body: the upstream's own error, handed back to the client.
        try:
            got = dict(exc.headers.items())
        except Exception:
            got = {}
        return {"status": exc.code, "headers": got, "response": exc,
                "error": "upstream answered HTTP %s" % exc.code}
    except Exception as exc:
        return {"status": None, "headers": {}, "response": None,
                "error": "%s: %s" % (type(exc).__name__, exc)}
    try:
        return {"status": resp.status, "headers": dict(resp.headers.items()),
                "response": resp, "error": None}
    except Exception as exc:
        return {"status": None, "headers": {}, "response": None,
                "error": "%s: %s" % (type(exc).__name__, exc)}


class _SSEScanner:
    """Reads the frames of an event stream and watches for the usage.

    **The bytes go to the client untouched.** This reads a copy of
    them, to find out what they say: the usage block in the final
    chunk, and the model that served the request.

    The frame format is the one the OpenAI contract specifies - lines
    of `data: {json}`, a blank line between frames, and a last frame
    of `data: [DONE]`.
    """

    def __init__(self) -> None:
        self._buffer = ""
        self.usage: dict | None = None
        self.model = ""
        self.frames = 0
        self.done = False

    def feed(self, text: str) -> None:
        """Take the next slice of the stream."""
        if not text:
            return
        self._buffer += text.replace("\r\n", "\n")
        while "\n\n" in self._buffer:
            frame, self._buffer = self._buffer.split("\n\n", 1)
            self._frame(frame)

    def _frame(self, frame: str) -> None:
        for line in frame.splitlines():
            if not line.startswith("data:"):
                continue
            data = line[len("data:"):].strip()
            if not data:
                continue
            if data == "[DONE]":
                self.done = True
                return
            try:
                chunk = json.loads(data)
            except Exception:
                continue
            if not isinstance(chunk, dict):
                continue
            self.frames += 1
            if not self.model and chunk.get("model"):
                self.model = str(chunk["model"])
            usage = chunk.get("usage")
            if isinstance(usage, dict) and usage:
                self.usage = usage


def _pump_stream(handler, response, scanner) -> int:
    """Copy the upstream's stream to the client, as it arrives.

    Returns the number of bytes copied. **The bytes are copied
    VERBATIM**: the client's stream is the upstream's stream, not a
    reconstruction of it - a chunk stays a chunk, and it is never
    relabelled as a whole message.
    """
    import codecs
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    copied = 0
    while True:
        try:
            chunk = response.read(STREAM_CHUNK_BYTES)
        except Exception:
            break
        if not chunk:
            break
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8", "replace")
        handler._stream_write(chunk)
        copied += len(chunk)
        scanner.feed(decoder.decode(chunk))
    return copied


def _stream_candidates(m, want, intent):
    """The (target, upstream) pairs a streaming request may use.

    **The same rules the buffered path uses**, so a streaming client
    and a buffered one are routed identically: the same candidates,
    the same order, the same refusals.

    Returns (candidates, refusal). `refusal` is None when there is
    something to try.
    """
    if intent:
        cands, why = m._intent_candidates(intent)
        if not cands:
            return [], {"status": 409,
                        "error": "no candidate in the intent is eligible",
                        "detail": why}
        return list(cands), None
    # A box that cannot run the model is refused before any download,
    # and the refusal names the boxes that CAN run it.
    if "/" in want:
        tid, upstream = want.split("/", 1)
        target = m.by_id.get(tid)
        if target is not None and upstream in (target.unsupported_models or []):
            elsewhere = sorted(
                t2.id for t2 in m.by_id.values()
                if t2.kind == "tiiny"
                and upstream not in (t2.unsupported_models or []))
            return [], {"status": 400,
                        "error": "%s cannot run on %s: this appliance's "
                                 "operating system does not support it"
                                 % (upstream, tid),
                        "detail": ("it can run on: " + ", ".join(elsewhere))
                                  if elsewhere else
                                  "no configured appliance can run it",
                        "target": tid, "model": upstream}
    cands = m.candidates_for(want)
    if not cands:
        # A reservation is the usual reason there is no candidate, and
        # it says so. **The status is the buffered path's status** -
        # a client must not be told one thing for a stream and another
        # for a whole body.
        try:
            blocked = m._blocked_by_reservation(want)
        except Exception:
            blocked = None
        if blocked:
            return [], {"error": blocked.get("error") or "the box is reserved",
                        "detail": blocked.get("detail")}
        return [], {"status": 502,
                    "error": "no target serves model " + repr(want)}
    return list(cands), None


def _stream_once(handler, target, upstream, payload, timeout, state,
                 record=None) -> dict:
    """Open the upstream and copy its stream to the client.

    Returns a dict:

      * ``ok`` - the upstream answered;
      * ``sent`` - **the client already has a response**, so nothing
        more may be sent to it (a second response on the same
        connection is a protocol error, not an answer);
      * ``status`` - the upstream's status;
      * ``result`` - the mesh's own record of the request, for the
        ledger.

    **Nothing is sent to the client until the upstream has answered**,
    so a refusal (429, 500, a box that is busy) can still be turned
    into the mesh's own error shape - or into a second attempt at
    another target.

    `record` is the ledger write, and it happens BEFORE the stream is
    closed: the client is told the answer is over when the last chunk
    goes out, and by then the tokens are accounted for.
    """
    opened = _upstream_open(target.chat_url(), target.key(), payload, timeout)
    status = opened.get("status")
    response = opened.get("response")
    headers = opened.get("headers") or {}
    if status is None or response is None:
        return {"ok": False, "sent": False, "status": None,
                "error": "target %s is unreachable" % target.id,
                "detail": opened.get("error") or ""}
    ctype = ""
    for name, value in headers.items():
        if name.lower() == "content-type":
            ctype = value or ""
            break
    if status >= 400:
        # **The upstream refused.** Its body is small, and it is read
        # here, because there is no stream to copy.
        detail = ""
        try:
            detail = response.read().decode("utf-8", "replace")[:400]
        except Exception:
            pass
        return {"ok": False, "sent": False, "status": status,
                "error": "target %s returned HTTP %s" % (target.id, status),
                "detail": detail}
    if SSE_CONTENT_TYPE not in (ctype or "").lower():
        # **The upstream answered with a whole body rather than a
        # stream.** It is passed through with ITS OWN content type: the
        # client gets what the upstream said, not a relabelled version
        # of it.
        raw = b""
        try:
            raw = response.read()
        except Exception:
            pass
        text = raw.decode("utf-8", "replace")
        whole = text
        if "json" in (ctype or "").lower():
            try:
                whole = json.loads(text)
            except Exception:
                whole = text
        usage = whole.get("usage") if isinstance(whole, dict) else None
        result = {"status": status, "target": target.id,
                  "payload": {"model": upstream,
                              "usage": usage if isinstance(usage, dict)
                              else None}}
        if record is not None:
            record(result)
        handler._send(status, whole, ctype or "application/json")
        return {"ok": True, "sent": True, "status": status, "result": result}
    # **The stream.** The upstream's content type is kept - it is what
    # tells the client that what follows is SSE - and the body is
    # copied across while it is still arriving.
    state["started"] = True
    scanner = _SSEScanner()
    handler._begin_stream(SSE_CONTENT_TYPE, {"X-Mesh-Target": target.id})
    try:
        _pump_stream(handler, response, scanner)
        result = {"status": status, "target": target.id,
                  "payload": {"model": scanner.model or upstream,
                              "usage": scanner.usage}}
        # **The accounting happens BEFORE the stream is closed.** The
        # client is told the answer is over when the last chunk goes
        # out, and by then the tokens are on the ledger - the same
        # fact the buffered path records out of the body.
        if record is not None:
            record(result)
    finally:
        handler._end_stream()
    return {"ok": True, "sent": True, "status": status, "result": result}


def _stream_chat(handler, m, agent, want, body, intent=None,
                 timeout: int = 300) -> None:
    """Serve a streaming chat request: the upstream's SSE, passed through.

    **The upstream's headers are kept** - the content type above all,
    because `text/event-stream` is what tells the client that what
    follows is an event stream and not a JSON body.

    **The body is copied as it arrives**, and the frames are the
    upstream's own: a chunk stays a chunk, with `choices[0].delta`,
    and it is never relabelled as a whole message.

    **The admission limit still applies.** The claim on the box's
    session cache is taken before the upstream is called and given back
    when the stream ends, and a second request for a box that is
    already serving the model is refused with the mesh's own retryable
    409 - quickly, rather than queued behind the first stream or
    dropped.
    """
    cands, refusal = _stream_candidates(m, want, intent)
    if refusal is not None:
        status, payload = _refusal_body(refusal)
        handler._send(status, payload)
        return

    tried: list[str] = []
    queue = list(cands)
    last = {"ok": False, "error": "no target serves model " + repr(want)}
    while queue:
        target, upstream = queue.pop(0)
        tried.append(target.id)
        body_up = dict(body)
        body_up["model"] = upstream
        # **The upstream is asked to STREAM.** The client asked for a
        # stream, so the body the upstream sees says so - including
        # when the client said it only with `Accept`.
        body_up["stream"] = True
        # The target's own extra body (chat_template_kwargs and the
        # like) is merged in, the same way the buffered path does it.
        for key, value in (target.extra_body or {}).items():
            body_up.setdefault(key, value)

        state: dict = {}

        def _record(result):
            """The ledger write, the same one the buffered path makes."""
            if len(tried) > 1 and isinstance(result.get("payload"), dict):
                result["payload"].setdefault("mesh_route", {})
                result["payload"]["mesh_route"].setdefault("failover_from", tried[0])
                result["payload"]["mesh_route"].setdefault("failover_to", f"{target.id}/{upstream}")
                result["payload"]["mesh_route"].setdefault("failover_reason", "429 rate limit")
                result["payload"]["mesh_route"].setdefault("served", upstream)
            _record_usage(m, agent, want, result)

        def _fn():
            return _stream_once(handler, target, upstream, body_up,
                                timeout, state, _record)

        try:
            out, borrow = m.call_with_borrow(target, upstream, _fn)
        except Exception as exc:  # noqa: BLE001
            out, borrow = None, {"error": "%s: %s" % (type(exc).__name__, exc),
                                 "status": 502}
        if out is not None and out.get("ok"):
            # **The stream is done**, and the usage the upstream
            # reported in its final chunk is already on the ledger.
            return
        if state.get("started"):
            # **The response is already on the wire.** A second
            # response on the same connection is a protocol error, so
            # the stream is ended and nothing else is sent.
            handler._end_stream()
            return
        if out is None:
            # **The box refused** - the admission limit, or a load the
            # mesh would not make. The refusal is the mesh's own, and
            # it is retryable.
            last = dict(borrow or {})
            last.setdefault("status", 502)
            continue
        last = {"ok": False, "status": out.get("status") or 502,
                "error": out.get("error") or "the target did not answer",
                "detail": out.get("detail")}
        if out.get("status") == 429:
            # **A 429 may fall over to the operator's configured
            # secondary** - the same rule the buffered path uses. A
            # PIN (the caller naming a box AND a model) may not: it is
            # refused with the upstream's own 429, so the caller can
            # choose another box or wait for this one.
            head, sep, _rest = want.partition("/")
            pinned = bool(sep) and head in m.by_id
            chat_pol = m.policy.get("chat") or {}
            sec_entry = (chat_pol.get("secondary") or "").strip()
            sec_valid = bool(sec_entry) and sec_entry.lower() != "none"
            fb_enabled = chat_pol.get("fallback_enabled") is not False
            is_local_only = (
                bool(body.get("local_only") is True or str(body.get("local_only", "")).strip().lower() in ("true", "1"))
                or str(body.get("privacy", "")).strip().lower() in ("local", "local_only")
            )
            if sec_valid and fb_enabled and not pinned and not intent:
                sec_target, sec_upstream = m._resolve_entry(sec_entry, "chat")
                if sec_target is not None and sec_target.id not in tried:
                    is_cloud = (sec_target.kind != "tiiny") and not sec_target.is_local()
                    if not (is_local_only and is_cloud):
                        queue.append((sec_target, sec_upstream))
    status, payload = _refusal_body(last)
    handler._send(status, payload)


# --------------------------------------------------------------------------
# Reservations — who has which Tiiny
# --------------------------------------------------------------------------

def _caller_agent(handler) -> str:
    """The agent identity behind a request.

    A VERIFIED KEY WINS. An issued agent key says which client this is,
    and it cannot be forged. The `X-Tiiny-Agent` header is a CLAIM - it
    is what the router plugin sets on every request, and anybody can send
    it - so it is the fallback, not the answer.

    The order matters, and it was the wrong way round for a while: the
    header was read and the registry was not, so a scheduled job
    presenting its own issued key was written into the ledger as
    whoever it said it was, or as nobody at all - which is what
    `"agent": ""` means in a ledger line. The registry existed, and
    `_resolve_agent_id` existed to use it, and neither was called from
    here.

    The header stays, because the mesh key is shared by everything that
    talks to the gateway and the plugin still labels its requests with
    it. It is the label for a human; the key is the identity.
    """
    try:
        verified = (handler._identity() or {}).get("agent")
    except Exception:
        verified = ""
    if verified:
        return str(verified)
    name = handler.headers.get("X-Tiiny-Agent") or ""
    if not name:
        # A query parameter is the fallback for clients that cannot set
        # headers (a curl in a terminal, a browser test).
        q = handler.path.split("?", 1)[1] if "?" in handler.path else ""
        for part in q.split("&"):
            if part.startswith("agent="):
                name = unquote_plus(part[len("agent="):])
                break
    return name.strip()


def _reservation_agent(handler, claimed: str = "") -> str:
    """The identity that OWNS a reservation action, not just claims one.

    `_caller_agent` (and a body's own "agent" field) trust whatever the
    request claims - fine for labelling who asked for something, not
    fine for deciding who may release it. A `reserve`-scoped agent
    holding a verified key could claim ANY name via the header/body and
    force-release (or, before the force-scope fix, plain-release)
    someone else's reservation by naming itself the holder.
    (Pax, 2026-12-11.)

    For a request authenticated as a REGISTERED AGENT (the key
    resolved to an entry in the agent registry), the registry's own
    agent id is authoritative - `claimed` and the header/query are
    both ignored. A device key or the master key has no registry
    identity to check against, so those fall back to `claimed` (the
    body's own "agent" field, for backward compatibility) and then the
    header/query claim: the master key already bypasses every scope,
    and a device key's claim was never the thing this fix closes.
    """
    who = handler._identity()
    verified = who.get("agent")
    if verified:
        return verified
    return claimed.strip() or _caller_agent(handler)


def _record_usage(m, agent: str, requested: str, result: dict) -> None:
    """Put one request's tokens in the ledger.

    Three pieces of information live in three different places: the
    upstream response carries the token counts, the mesh knows which
    target served the request, and the caller knows who asked. This is
    where they meet.

    A response with no usage block is not an error - some upstreams do
    not send one - it is a request whose cost is unknown. It is
    recorded without token counts rather than with zero counts, because
    zero would be a lie: it would say the request used no tokens,
    which is not the same as saying nothing is known about it.
    """
    payload = result.get("payload")
    if not isinstance(payload, dict):
        return
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        usage = None
    target_id = result.get("target") or ""
    source = "unknown"
    target = getattr(m, "by_id", {}).get(target_id)
    if target is not None:
        if getattr(target, "kind", "") == "tiiny":
            source = "tiiny"
        elif getattr(target, "is_local", None) and target.is_local():
            source = "local"
        else:
            source = "cloud"
    row = {
        "agent": agent,
        "source": source,
        "target": target_id,
        "model": payload.get("model") or requested,
        "requested_model": requested,
        "status": result.get("status"),
        "counted": usage is not None,
    }
    route = payload.get("mesh_route") if isinstance(payload, dict) else None
    if isinstance(route, dict) and route.get("failover_from"):
        row["failover_from"] = route.get("failover_from")
        row["failover_to"] = route.get("failover_to")
        row["failover_reason"] = route.get("failover_reason")
        row["requested"] = requested
        row["served"] = route.get("served") or row.get("model")
        row["reason"] = route.get("failover_reason")
    # A scheduled job names itself in the ledger, not just its agent id:
    # job_id/job_name come from the registry metadata, with the agent-id
    # parse as the fallback for a row that predates the metadata. An
    # unknown job name is omitted rather than written empty - the same
    # rule as an unknown token count. A non-cron agent gets neither
    # field, so the absence stays meaningful.
    try:
        meta = agent_registry.metadata_for(agent) if agent else {}
    except Exception:
        meta = {}
    if meta.get("job_id"):
        row["job_id"] = meta["job_id"]
        if meta.get("job_name"):
            row["job_name"] = meta["job_name"]
    if usage:
        row["prompt"] = usage.get("prompt_tokens")
        row["completion"] = usage.get("completion_tokens")
        row["total"] = usage.get("total_tokens")
    ledger.record(row)


def _reservations_view(m, act_by_target) -> dict:
    """Who holds which Tiiny, and for how much longer.

    A reservation is a claim on a box. Live occupancy says whether the
    box is actually working. They are different questions, and an agent
    needs both before it dispatches work, so they belong on one card.

    Only Tiiny boxes appear: the mesh also routes to local servers and
    to cloud APIs, and calling those "reservable" would promise
    exclusivity they cannot honour.
    """
    live = RESV.active()
    by_device = {}
    for entry in live:
        # Only a window that covers now holds the box; a scheduled one
        # is a plan, and it belongs on the calendar, not on this card.
        if not _reservation_holds_now(entry):
            continue
        for device in RESV.entry_devices(entry):
            if device:
                by_device[device] = entry

    rows = []
    for target in m.targets:
        if target.kind != "tiiny":
            continue
        device = target.id
        reservation = by_device.get(device)
        act = act_by_target.get(device) or {}
        requests = int(act.get("active_requests") or 0)
        row = {
            "device": device,
            "state": "free",
            "reserved_by": None,
            "reserved_for": 0,
            "purpose": None,
            "busy": False,
            "active_requests": requests,
            "util_percent": act.get("util_percent"),
        }
        if reservation:
            row["state"] = "reserved"
            row["reserved_by"] = reservation.get("owner")
            row["reserved_for"] = reservation.get("expires_in", 0)
            row["purpose"] = reservation.get("purpose") or ""
            row["reservation_id"] = reservation.get("id")
        if act.get("busy") or requests:
            row["busy"] = True
            if row["state"] == "free":
                row["state"] = "busy"
        rows.append(row)

    return {"targets": rows, "reservations": live}

def _reservation_holds_now(entry) -> bool:
    """Does this reservation's window cover the present moment?

    A reservation scheduled for next week claims that window but does not
    hold the box today, so it must not make the box read as reserved now.
    The reservations module owns the rule; this is the fallback for a
    record whose shape predates it.
    """
    fn = getattr(RESV, "holds_now", None)
    if fn is not None:
        try:
            return bool(fn(entry))
        except Exception:
            pass
    start = entry.get("starts_at")
    if start is None:
        start = entry.get("created")
    try:
        start = float(start)
        end = float(entry.get("expires") or 0)
    except (TypeError, ValueError):
        return False
    now = time.time()
    return start <= now < end

def _parse_starts_at(value):
    """A scheduled start: epoch seconds, or a local ISO-8601 timestamp.

    The calendar is read in the operator's own wall clock, so a
    human-written "2026-12-03 03:00" means their 3am, not UTC.
    """
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    try:
        return float(text)
    except ValueError:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return time.mktime(time.strptime(text, fmt))
        except ValueError:
            continue
    return None

def _availability(m) -> dict:
    """Per-Tiiny state: reserved by whom, or busy, or free.

    Three different questions, answered from three places:

      * **reserved** - the mesh's own reservation file. A claim on the right
        to use the box, whether or not it is computing right now.
      * **busy** - the device's own ``occupants`` array, sampled by
        ``activity.py``. Proof that something is actually running.
      * **free** - neither.

    Only Tiiny boxes are listed. The mesh also routes to local servers on
    the Mac and to cloud APIs; neither is an exclusive finite resource, and
    calling them "free" would imply a reservation they cannot honour.
    """
    holds = {}
    try:
        from . import mesh_watchdog

        holds = mesh_watchdog.list_holds()
    except Exception:
        holds = {}

    live_reservations = RESV.active()
    by_device = {}
    for entry in live_reservations:
        # A reservation scheduled for a future window does not hold the
        # box yet. It claims the window; it does not take the box now.
        if not _reservation_holds_now(entry):
            continue
        for device in RESV.entry_devices(entry):
            if device:
                by_device[device] = entry

    # Live occupancy, as far as the sampler knows it. The monitor returns
    # {"targets": [ {...per box...} ]}, so it is indexed by device.
    occupancy = {}
    try:
        snapshot = ACTIVITY.snapshot() if ACTIVITY else {}
        for entry in (snapshot or {}).get("targets") or []:
            device = entry.get("target") or entry.get("device")
            if device:
                occupancy[device] = entry
    except Exception:
        occupancy = {}

    # **The live claims.** A claim is the mesh's own admission truth -
    # a file, shared by every gateway process - while the occupancy
    # sampler below is a proxy of what the appliance is running. A
    # client that cannot see the claim will pick a box that is already
    # serving a request, so the claim is reported as busy.
    claims_by_device = {}
    try:
        for claim in (M.claims_state() if hasattr(M, "claims_state") else []):
            device = claim.get("target") or ""
            if device:
                claims_by_device.setdefault(device, []).append(claim)
    except Exception:
        claims_by_device = {}

    out = []
    for target in m.targets:
        if target.kind != "tiiny":
            continue
        device = target.id
        reservation = by_device.get(device)
        hold = holds.get(device)
        row = {
            "device": device,
            "address": target.admin_url or target.base_url,
            "state": "free",
            "reserved_by": None,
            "reserved_for": 0,
            "purpose": None,
            "held_models": list((hold or {}).get("models") or []),
            "busy": False,
            "active_requests": 0,
            "claimed": False,
            "claimed_models": [],
        }
        if reservation:
            row["state"] = "reserved"
            row["reserved_by"] = reservation.get("owner")
            row["reserved_for"] = reservation.get("expires_in", 0)
            row["purpose"] = reservation.get("purpose") or ""
            row["reservation_id"] = reservation.get("id")
        # Live occupancy can make a reserved box "busy" as well.
        live = occupancy.get(device) or {}
        requests = int(live.get("active_requests") or 0)
        util = live.get("util_percent")
        row["util_percent"] = util
        row["active_requests"] = requests
        if live.get("busy") or requests:
            row["busy"] = True
            if row["state"] == "free":
                row["state"] = "busy"
        # **A live claim makes the box busy too.** The claim is taken
        # before the work starts, so it is the earlier of the two
        # signals - and it is the one the mesh itself acts on.
        claims = claims_by_device.get(device) or []
        if claims:
            row["claimed"] = True
            row["claimed_models"] = [c.get("model") for c in claims if c.get("model")]
            row["busy"] = True
            if row["state"] == "free":
                row["state"] = "busy"
        out.append(row)

    return {
        "targets": out,
        "reservations": live_reservations,
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }

# ------------------------------------------------------------------ The Vault
#
# The Vault is a knowledge base that runs ON a Tiiny box. A Tiiny
# operator names their own subjects and corpora, and the mesh routes
# queries to the right box and the right corpus. An agent working on
# a task should consult the vault before it guesses.
#
# The gateway is where the Vault belongs because the gateway is where the
# reservation record is. A refresh embeds a corpus on a box, which loads
# the embedding model and can evict whatever a coding session had
# resident. So the refresh path asks the reservation store first, and the
# mesh answers, because the mesh owns that record.

def _vault_client():
    """A Vault client for the configured boxes, or None.

    None means "this install has no vault", which is a normal state and
    not an error: a mesh with no vault still routes inference.
    """
    try:
        client = vault.VaultClient(config=vault.load_vault_config(CONFIG))
    except Exception:  # noqa: BLE001
        return None
    return client if client.enabled else None

def _vault_hold(box_id: str) -> dict | None:
    """Who holds this box, if anybody.

    Reported on a read and on a failure alike: a slow box and a held box
    are usually the same box, and a caller that only sees "timed out"
    cannot tell a busy appliance from a broken one.
    """
    if not box_id:
        return None
    try:
        hold = RESV.for_device(box_id)
    except Exception:  # noqa: BLE001
        return None
    if not hold:
        return None
    return {
        "owner": hold.get("owner"),
        "purpose": hold.get("purpose"),
        "reserved_for": hold.get("expires_in"),
        "note": "another agent holds this box; the read went ahead "
                "because one embedded question does not evict a "
                "resident model",
    }

def _vault_reservation_conflict(box_id: str, agent: str) -> dict | None:
    """Is this box held by somebody else?

    The answer comes from the reservation store, which aggregates the
    mesh's own reservations and the controller's lock files. A hold by the
    caller is not a conflict; a hold by anybody else is.
    """
    try:
        hold = RESV.for_device(box_id)
    except Exception:  # noqa: BLE001
        return None
    if not hold:
        return None
    owner = str(hold.get("owner") or "")
    if agent and owner and owner == agent:
        return None
    remaining = int(hold.get("expires_in") or 0)
    return {
        "error": f"{box_id} is reserved by {owner or 'another agent'} "
                 f"for {remaining}s",
        "reserved_by": owner,
        "reserved_for": remaining,
        "purpose": hold.get("purpose"),
        "hint": "wait for the hold to end, or use the other box",
    }

#: Cache for the vault measure. The panel polls this payload, and the
#: registry is thousands of rows on disk. A minute is short enough that
#: a reader never sees a stale number and long enough that the panel's
#: poll does not become the load.
_VAULT_MEASURE_CACHE: tuple = (0.0, {})


def _vault_measure() -> dict:
    """The mesh's own measure of what each appliance holds.

    This is the MESH's measure, not the appliance's store. The registry
    knows the sources the mesh owns, the chunks they produced and the
    bytes of the documents themselves. It does NOT know the bytes the
    appliance spends on the store: the chunks' text and their vectors are
    the appliance's business, and so are the rows a purge deleted and
    compaction has not yet reclaimed. So the panel reports these as what
    they are — the corpus's shape — and tells the reader that the
    appliance's own store is counted inside its "System" category.

    Cached for a minute: the panel polls this payload, and the registry
    is thousands of rows on disk.
    """
    global _VAULT_MEASURE_CACHE
    now = time.time()
    if _VAULT_MEASURE_CACHE[0] and now - _VAULT_MEASURE_CACHE[0] < 60:
        return _VAULT_MEASURE_CACHE[1]
    out: dict = {}
    try:
        client = _vault_client()
        if client is None:
            return {}
        records = client.registry().get("sources") or {}
        if isinstance(records, dict):
            records = list(records.values())
        for rec in records:
            box = rec.get("box_id") or ""
            if not box:
                continue
            row = out.setdefault(box, {"sources": 0, "chunks": 0,
                                       "bytes": 0, "removed": 0})
            if rec.get("state") == "removed":
                row["removed"] += 1
                continue
            row["sources"] += 1
            row["chunks"] += int(rec.get("chunk_count") or 0)
            row["bytes"] += int(rec.get("bytes") or 0)
    except Exception:
        out = {}
    _VAULT_MEASURE_CACHE = (now, out)
    return out


#: The load runner, one per gateway process. A load is a background
#: job, and the runner is what keeps track of it.
_LOAD_RUNNERS = {}

#: The routes a corpus load may take.
#:
#: "typed" is the mesh's own: the mesh chunks the passages and writes
#: them with /kb/add-batch, so a corpus has one shape of passage
#: whether it was loaded from a bundle or refreshed on the box.
#: "legacy" hands the file to the appliance and lets the appliance
#: chunk it, which is how a corpus stays a file source on the
#: appliance.
#:
#: The list is here rather than imported from the loader because the
#: loader is imported lazily: a mesh without the loader still starts,
#: and the route answers with a clear error instead of the gateway
#: refusing to boot. A route the gateway cannot name is a route it
#: cannot validate, and an unvalidated route is a route that reaches
#: the appliance as something the mesh never checked.
LOAD_ROUTES = ("typed", "legacy")

def _catalog_box_url(box) -> str:
    """The appliance's reachable HTTP root.

    The KB service answers on the box's own HTTP port. It is not the
    loopback port the SSH transport uses - that port is bound to
    127.0.0.1 on the appliance and refuses a connection from the mesh.
    """
    return f"http://{box.host}"

def _catalog_client(box, client) -> tuple[str, str]:
    """The base URL and the bearer for ONE box.

    Each box carries its own key. A reader holding one box's key and
    pointed at another box's address gets a 401 that looks like a
    broken vault rather than a mismatched credential, so the two are
    resolved together and never separately.
    """
    key = vault.auth_key(box.cli_config or client.cli_config)
    return _catalog_box_url(box), key

def _discover_plan(client, box, corpus: str = "", subject: str = "") -> dict:
    """Read a box's inventory and say what the catalogue would do.

    Nothing is written. The plan is a description, and the operator
    decides whether to make it real.
    """
    try:
        from . import vault_catalog
    except ImportError as exc:
        raise RuntimeError(
            f"vault cataloguing is not available in this install: {exc}") from exc
    base_url, key = _catalog_client(box, client)
    sources = vault_catalog.fetch_sources(base_url, key, timeout=90)
    plan = vault_catalog.discover(sources, box.id, corpus=corpus, subject=subject)
    known = {r.get("source_id") for r in
             vault.vault_sources.list_sources(client.registry())}
    plan = vault_catalog.partition(plan, known)
    plan["box"] = box.id
    plan["catalogued"] = len(known)
    plan["candidates_count"] = len(plan["candidates"])
    # The records themselves are an internal detail: the browser does
    # not need 260 records to show the operator what it would catalogue.
    plan.pop("records", None)
    return plan

def _catalog_write(client, box, corpus: str = "", subject: str = "",
                   only: list | None = None) -> dict:
    """Catalogue a box's contents into the registry.

    Every record written is observed and unmanaged. The catalogue
    describes; it never takes custody.

    ``only`` narrows the write to specific source ids. It exists so
    the operator can record ONE source and then adopt it, without
    sweeping the whole appliance into the registry first.
    """
    try:
        from . import vault_catalog
    except ImportError as exc:
        raise RuntimeError(
            f"vault cataloguing is not available in this install: {exc}") from exc
    base_url, key = _catalog_client(box, client)
    sources = vault_catalog.fetch_sources(base_url, key, timeout=90)
    plan = vault_catalog.discover(sources, box.id, corpus=corpus, subject=subject)
    registry = client.registry()
    known = {r.get("source_id") for r in
             vault.vault_sources.list_sources(registry)}
    plan = vault_catalog.partition(plan, known)
    wanted = {str(s) for s in (only or []) if str(s)}
    written = 0
    for record in plan["records"]:
        if wanted and record.get("source_id") not in wanted:
            continue
        vault.vault_sources.catalog_source(
            record, registry=registry,
            path=vault.vault_sources.registry_path(), allow_live=True)
        written += 1
    return {
        "ok": True,
        "box": box.id,
        "discovered": plan["discovered"],
        "catalogued": written,
        "already_known": len(plan["known"]),
        "candidates": plan["candidates"],
        "candidates_count": len(plan["candidates"]),
    }

def _capacity_report(client, box) -> dict:
    """How much room is left on an appliance, as the appliance reports it."""
    try:
        from . import vault_catalog
    except ImportError as exc:
        raise RuntimeError(
            f"vault cataloguing is not available in this install: {exc}") from exc
    base_url, key = _catalog_client(box, client)
    health = vault_catalog.fetch_health(base_url, key, timeout=45)
    report = vault_catalog.capacity(health)
    report["box"] = box.id
    return report

def _norm_path(raw: str) -> str:
    """The request path, with the query and any trailing slash removed.

    The root is the one exception. Stripping the slash from "/" leaves
    an empty string, and an empty string is not a path - it is the
    absence of one. Every route in the allowlist and every route in
    this file is written with a leading slash, so the root has to keep
    its own: otherwise the one path every caller tries first is the one
    path that matches nothing.
    """
    path = raw.split("?")[0]
    if path == "/":
        return "/"
    return path.rstrip("/")

def _resolve_box(client, box_id: str = "", corpus: str = ""):
    """Find the box a request means.

    A request may carry a box id, a corpus name, or neither. The
    distinction matters: a box id names a machine, and a corpus name
    names a collection of files that lives on one of them.

    The two used to be resolved by the same call, which meant asking
    for the box named "tiiny-b" went through a corpus matcher and
    landed on whichever box had a corpus whose name merely contained
    that text. An id is now matched exactly.
    """
    if client is None:
        return None
    want = str(box_id or "").strip()
    if want:
        box = client.box_by_id(want)
        if box is not None:
            return box
        # A corpus name is still accepted here: an operator who typed
        # the corpus they meant gets the box that holds it.
        return client.box_for_corpus(want)
    if corpus:
        box = client.box_for_corpus(corpus)
        if box is not None:
            return box
    return client.default_box()

def _load_runner(client, box_id: str = ""):
    """The load runner for one box, or an error when the loader is absent.

    The import is deferred so a mesh without the loader still starts:
    the route answers with a clear error instead of the gateway refusing
    to boot.

    The runner is built per BOX, not per mesh, because each box has its
    own bearer and its own address. A runner holding one box's key and
    pointed at another box's address fails in a way that looks like a
    broken vault rather than a mismatched credential, so the box is
    resolved first and the key is that box's own.
    """
    global _LOAD_RUNNERS
    if client is None:
        raise RuntimeError("no vault configured")
    box = _resolve_box(client, box_id)
    if box is None:
        raise RuntimeError("no Tiiny box with a vault is configured")
    cached = _LOAD_RUNNERS.get(box.id)
    if cached is not None:
        return cached
    try:
        from . import vault_load
    except ImportError as exc:
        raise RuntimeError(
            f"corpus loading is not available in this install: {exc}") from exc
    # The gateway names the routes itself, because the loader is
    # imported lazily. The two lists have to agree, and the check is
    # here so a disagreement is found when the loader is used rather
    # than in production.
    vault_load.assert_routes_match(LOAD_ROUTES)
    # The KB service answers on the box's own HTTP port. It is not the
    # loopback port the SSH transport uses - that port is bound to
    # 127.0.0.1 on the appliance and refuses a connection from the mesh.
    base_url = f"http://{box.host}"
    key = vault.auth_key(box.cli_config or client.cli_config)
    runner = vault_load.LoadRunner(
        base_url=base_url,
        auth_key=key,
        registry_path=client.registry_path,
        allow_live=True,
    )
    _LOAD_RUNNERS[box.id] = runner
    return runner

class _TLSServer(ThreadingHTTPServer):
    """A server that wraps each accepted socket in TLS.

    The wrapper is the difference between "the gateway is configured for
    TLS" and "the gateway serves TLS".  A certificate that is loaded and
    then never applied to a socket is a setting, not a feature.

    The context is built once, at start-up, from the certificate and key
    the operator configured.  If it cannot be built, the gateway does
    not start - there is no plaintext fallback, because a gateway that
    quietly downgrades is worse than one that refuses.
    """

    tls_context = None

    def get_request(self):
        sock, addr = self.socket.accept()
        if self.tls_context is not None:
            try:
                sock = self.tls_context.wrap_socket(sock, server_side=True)
            except OSError as exc:
                # One bad handshake is one bad client. The server lives.
                sys.stderr.write("[tls] handshake failed from %s: %s\n" % (addr[0], exc))
                try:
                    sock.close()
                except OSError:
                    pass
                raise
        return sock, addr


#: Routes requiring the `route` scope: they spend inference capacity,
#: and a read-only watcher does not get to spend it. Vault retrieve and
#: query also sit here - each one consumes the box and discloses a
#: corpus, which a read-only key does not get to do either.
_ROUTE_SCOPE_PATHS = frozenset({
    "/v1/chat/completions", "/chat/completions",
    "/v1/embeddings", "/embeddings",
    "/v1/audio/speech", "/audio/speech",
    "/v1/audio/transcriptions", "/audio/transcriptions",
    "/v1/images/generations", "/images/generations",
    "/mesh/vault/retrieve", "/mesh/vault/query",
})

#: Routes that only read - a catalogue POST, or a status check that
#: happens to be a POST because it takes a body.
_READ_SCOPE_POST_PATHS = frozenset({
    "/mesh/vault/catalog",
})

#: Routes requiring `reserve`: taking a reservation. Releasing one is
#: handled in do_DELETE, where ownership (not just scope) decides it.
_RESERVE_SCOPE_PATHS = frozenset({"/mesh/reservations", "/reservations"})

#: Routes requiring `panel`: panel curation, manifest overrides, and
#: keep-resident/auto-restore configuration (scoped admin auth for panel
#: editing, the author ratified 2026-12-14). Scoped panel credentials or master
#: break-glass may mutate these paths; generic agent keys (admin, reserve,
#: read, route) are forbidden (403).
_PANEL_SCOPE_PATHS = frozenset({
    "/mesh/config/keep_resident",
    "/mesh/config/auto_restore",
    "/mesh/manifest/overrides",
    "/mesh/policy",
    "/mesh/config/policy",
    "/mesh/config/target/enable",
    "/mesh/config/target/upsert",
    "/mesh/config/target/save",
    "/mesh/config/target/remove",
    "/mesh/upgrade/check",
    "/mesh/upgrade/apply",
})

#: Routes requiring `admin`: they change what is loaded, downloaded or
#: running on an appliance.
_ADMIN_SCOPE_PATHS = frozenset({
    "/mesh/lifecycle",
    "/mesh/vault/load", "/mesh/vault/evict", "/mesh/vault/adopt",
    "/mesh/vault/release", "/mesh/vault/subject",
    "/mesh/vault/unload/start",
})
_ADMIN_SCOPE_PREFIXES = ("/mesh/vault/unload/cancel/", "/mesh/vault/unload/resume/")

#: Routes requiring `master`: they change who may do what, or who is
#: told what - revoking an identity, changing policy or config, or
#: clearing the background image everyone sees.
_MASTER_SCOPE_PATHS = frozenset({
    "/mesh/config",
    "/mesh/config/policy/targets", "/mesh/fallback",
    "/ui/background", "/mesh/background",
})


def _is_models_path(path: str) -> bool:
    """/v1/models, /models, /v1/models/<id>, and "/" - all one route.

    Checked against the actual do_GET branch below before trusting
    Pax's spec, rather than the other way round: "/" is bundled with
    the other two model-listing paths in the SAME handler, with no
    earlier interception serving anything else at "/" - so it is
    genuinely the same route under three names, and belongs in the
    same scope bucket, not a special case.
    """
    return path in ("/", "/v1/models", "/models") or path.startswith("/v1/models/")


def _required_post_scope(path: str, body: dict | None) -> str:
    """The scope a POST to this path requires.

    Fail closed: a path this function does not recognise needs
    `master`. A route added to do_POST without a matching entry here
    gets the strictest scope rather than the loosest - the old bug was
    the opposite default, where every unmapped POST inherited "read".

    `/mesh/vault/refresh` is the one route whose scope depends on the
    body: planning (``apply`` false or absent) writes nothing and reads
    the catalogue, so it needs `read`; applying embeds a corpus on a
    box and needs `admin`.
    """
    if path.startswith("/mesh/agents/") and path.endswith("/revoke"):
        return "master"
    if path in _ROUTE_SCOPE_PATHS:
        return "route"
    if path in _READ_SCOPE_POST_PATHS:
        return "read"
    if path.startswith("/mesh/vault/unload/job/"):
        return "read"          # status only; no mutation happens here.
    if path == "/mesh/vault/refresh":
        return "admin" if bool((body or {}).get("apply")) else "read"
    if path in _PANEL_SCOPE_PATHS or path == "/manifest/overrides":
        return "panel"
    if path in _RESERVE_SCOPE_PATHS:
        return "reserve"
    if path in _ADMIN_SCOPE_PATHS or path.startswith(_ADMIN_SCOPE_PREFIXES):
        return "admin"
    if path in _MASTER_SCOPE_PATHS:
        return "master"
    return "master"



def _required_delete_scope(path: str, force: bool) -> str:
    """The scope a DELETE to this path requires.

    Fail closed, same as POST: an unrecognised path needs `master`.

    A reservation release normally needs only `reserve` - RESV.release
    checks that the caller is the reservation's own holder, so the
    scope and the ownership check are two separate gates. `force=1`
    bypasses the ownership check entirely, and a scope gate that let
    any `reserve` agent force-release ANY reservation would make the
    ownership check decorative. So force needs `admin`.
    """
    if path in ("/ui/background", "/mesh/background"):
        return "master"
    if path == "/mesh/manifest/overrides" or path == "/manifest/overrides":
        return "panel"
    if path.startswith("/mesh/reservations/") or path.startswith("/reservations/"):
        return "admin" if force else "reserve"
    return "master"



class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # keep the console readable
        if config_paths.env("TIINY_MESH_QUIET"):
            return
        sys.stderr.write("%s - %s\n" % (self.address_string(), format % args))

    # ---------------------------------------------------------------- utils
    def _send(self, code, payload, ctype="application/json", headers=None):
        if isinstance(payload, (bytes, bytearray)):
            self._send_binary(code, bytes(payload),
                              ctype if ctype != "application/json" else "application/octet-stream",
                              headers)
            return
        if isinstance(payload, (dict, list)):
            body = json.dumps(payload).encode()
        else:
            body = str(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def handle_one_request(self):
        """Never drop a connection on an exception.

        The default handler closes the socket without a response when a
        handler raises, which looks to the client like a network fault
        rather than a bug. Answer with a 500 and the traceback instead.
        """
        try:
            super().handle_one_request()
        except Exception:
            import traceback
            detail = traceback.format_exc()
            try:
                self._send(500, {"error": "gateway handler failed",
                                 "detail": detail[-1500:]})
            except Exception:
                pass

    def _send_binary(self, code, body: bytes, ctype="application/octet-stream", headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _begin_stream(self, ctype="text/event-stream", headers=None):
        """Start a streaming response.

        **Chunked, because the body has no length.** A response that
        announced a Content-Length would have to be read to the end
        before the first byte could be sent - which is the one thing a
        stream must not do. The chunked framing says "the body goes on
        until I say so", and the client reads it as it arrives.
        """
        self._stream_ended = False
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def _stream_write(self, data: bytes) -> None:
        """One chunk of a chunked body."""
        if not data:
            return
        try:
            self.wfile.write(b"%X\r\n" % len(data))
            self.wfile.write(data)
            self.wfile.write(b"\r\n")
            self.wfile.flush()
        except Exception:  # noqa: BLE001
            pass

    def _end_stream(self) -> None:
        """The last chunk of a chunked body: an empty one.

        **Once only.** A second terminating chunk on the same body is
        a protocol error, and the stream may be ended from either side
        of an error - so the flag is the guard.
        """
        if getattr(self, "_stream_ended", False):
            return
        self._stream_ended = True
        try:
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except Exception:  # noqa: BLE001
            pass

    def _drain_body(self):
        """Read and discard the request body.

        The connection is HTTP/1.1 and therefore keep-alive. A handler that
        answers without reading the body leaves those bytes in the socket,
        and the next request on that connection is parsed starting from
        them - the server sees a method line like
        '{"capability":"tts"}GET' and answers 501. One rejected write then
        breaks every later request the browser makes, which reads as an
        authentication fault rather than a framing one.

        So every early return reads the body first.

        If `_body()` already read it (do_POST calls it early for
        `/mesh/vault/refresh`, to decide the scope the apply flag
        needs), this must not read again: the bytes are gone and a
        second `rfile.read(length)` blocks waiting for bytes the
        client already finished sending, which hangs the request
        rather than draining it.
        """
        if hasattr(self, "_body_cache"):
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            length = 0
        if length > 0:
            try:
                self.rfile.read(length)
            except Exception:
                pass

    def _body(self):
        # Memoized: do_POST reads the body once, to resolve the scope
        # a route needs before authorising it, and the route's own
        # handler reads it again for its own purposes. The stream can
        # only be read once, so the second read must return the same
        # parse rather than blocking on an empty socket.
        if hasattr(self, "_body_cache"):
            return self._body_cache
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            self._body_cache = {}
            return self._body_cache
        ctype = (self.headers.get("Content-Type") or "").lower()
        raw = self.rfile.read(length)
        if "multipart/form-data" in ctype:
            self._body_cache = _parse_multipart(raw, ctype, self.headers.get("Content-Encoding"))
            return self._body_cache
        try:
            self._body_cache = json.loads(raw.decode())
        except Exception:
            self._body_cache = {}
        return self._body_cache

    def _raw_body(self):
        """The request body and its content type, for passthrough."""
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return b"", ""
        return self.rfile.read(length), (self.headers.get("Content-Type") or "")

    def _query(self) -> dict:
        """The query parameters of this request, as a plain dict.

        The mesh reads its own query string rather than pulling in a
        parser, and it URL-decodes the values because a search phrase
        arrives with spaces in it.
        """
        out: dict = {}
        if "?" not in self.path:
            return out
        query = self.path.split("?", 1)[1]
        for pair in query.split("&"):
            if not pair:
                continue
            name, _, value = pair.partition("=")
            out[unquote_plus(name)] = unquote_plus(value)
        return out

    def _presented_key(self) -> str:
        """The key this request carries, if any.

        The key may arrive three ways: the Authorization header (what an
        API client sends), the X-Mesh-Key header, or a `key` query
        parameter or cookie (what a page in a browser can use, because a
        fetch() from the page cannot set a header on a navigation).
        """
        given = self.headers.get("Authorization") or ""
        if given.startswith("Bearer "):
            return given[len("Bearer "):].strip()
        if self.headers.get("X-Mesh-Key"):
            return self.headers["X-Mesh-Key"].strip()
        query = ""
        if "?" in self.path:
            query = self.path.split("?", 1)[1]
        for pair in query.split("&"):
            name, _, value = pair.partition("=")
            if name == "key":
                return unquote_plus(value)
        cookie = self.headers.get("Cookie") or ""
        for part in cookie.split(";"):
            name, _, value = part.strip().partition("=")
            if name == "mesh_key":
                return unquote_plus(value)
        return ""



    def _identity(self) -> dict:
        """Who is asking, and what may they do.

        The scopes are independent: `read` and `route` do not imply one
        another, so a device can use the capacity without seeing who
        else is spending it, and can watch without being able to spend.
        """
        host = self.client_address[0]
        if not EXPOSED and host not in ("127.0.0.1", "::1", "localhost"):
            # On a loopback bind, only loopback may talk to the gateway
            # at all. On a LAN bind the key is the gate instead, and
            # the key travels with the request wherever it comes from.
            return {"ok": False, "device": "", "scopes": [], "why": "loopback only"}
        key = self._presented_key()
        if not key:
            # A mesh with no key at all has no secret to protect, and a
            # loopback install with no key is an ordinary thing to be -
            # so the request is authorised without one.
            #
            # On a LAN bind it is not. A gateway on the network with no
            # key is an open gateway, and "there is nothing to check"
            # is not the same thing as "everything is permitted".
            try:
                empty = not lan_keys.any_key(_key())
            except lan_keys.StoreCorrupt as exc:
                sys.stderr.write("[lan] the key store is broken: %s\n" % exc)
                return {"ok": False, "device": "", "scopes": [],
                        "why": "the key store is broken: %s" % exc}
            if not EXPOSED and empty:
                return {"ok": True, "device": "none",
                        "scopes": list(lan_keys.SCOPES), "master": True}
            return {"ok": False, "device": "", "scopes": [], "why": "no key"}
        try:
            who = lan_keys.verify(key, host, _key())
        except lan_keys.StoreCorrupt as exc:
            # A store that cannot be read is not a set of unknown keys.
            # Saying "unknown key" here would send whoever is looking
            # for the fault in the wrong direction: the file is broken,
            # and every key in the mesh is fine.
            sys.stderr.write("[lan] the key store is broken: %s\n" % exc)
            return {"ok": False, "device": "", "scopes": [],
                    "why": "the key store is broken: %s" % exc}
        if not who.get("device"):
            # Not a device key. It may still be a REGISTERED AGENT's key,
            # and an agent's scopes are its own: `read` and `route` do not
            # imply one another, and neither implies `master`.
            #
            # This is the difference the registry exists for. The
            # X-Tiiny-Agent header names a label for a human; the KEY is
            # the identity. A revoked agent's key stops working on its
            # next request - the registry is consulted per request, not
            # cached at start-up.
            agent = agent_registry.resolve_agent(key)
            if agent.get("registered"):
                return {"ok": True, "device": agent.get("agent", ""),
                        "scopes": agent.get("scopes") or [],
                        "master": False, "agent": agent.get("agent", "")}
            return {"ok": False, "device": "", "scopes": [], "why": "unknown key"}
        return {"ok": True, "device": who.get("device", ""),
                "scopes": who.get("scopes") or [],
                "master": bool(who.get("master"))}

    def _auth(self) -> dict:
        """The caller's verified auth identity, scopes, and master status."""
        return self._identity()

    def _authorised(self, scope: str = "read") -> bool:
        """May this request happen, and may this device do it?

        `scope` is one of "read", "route", "reserve", "admin", "panel", or
        "master". Master is implicit for every scope: a master
        identity is not a holder of the "read"/"route"/"reserve"/
        "admin"/"panel" scopes individually, so a check that required one of
        those by name used to fail master too. Master means all of
        them.
        """
        who = self._identity()
        if not who.get("ok"):
            lan_keys.audit("denied", who.get("device", ""), _norm_path(self.path),
                           False, who.get("why", ""), self.client_address[0])
            return False
        if who.get("master"):
            return True
        if scope == "master":
            lan_keys.audit("denied", who.get("device", ""),
                           _norm_path(self.path), False,
                           "wants the master key", self.client_address[0])
            return False
        if scope and scope not in who.get("scopes", []):
            lan_keys.audit("denied", who.get("device", ""),
                           _norm_path(self.path), False,
                           "wants %s" % scope, self.client_address[0])
            return False
        return True

# -------------------------------------------------------------------------- GET
    def do_GET(self):
        path = _norm_path(self.path)
        # Whether this path may be read without a key.
        #
        # On loopback, the public set is readable without one: it is a
        # loopback service and the data is a catalogue, not a
        # credential, and a browser cannot put a bearer header on a
        # navigation, so requiring one would make the page unusable.
        # Everything that CHANGES state still requires the key.
        #
        # Beyond loopback that reasoning stops being true. The public
        # set carries the reservation view - which names the owner of
        # each box - and the ledger History, which says who spent what.
        # A panel that names those to anyone on the wire is not a
        # read-only view; it is an inventory. So beyond loopback there
        # is NO public read at all: the key comes with the request, and
        # the page takes it in its URL and strips it from the address
        # bar.
        #
        # This gate was lost in the merge that restored the LAN
        # machinery, and it was the difference between "a key on every
        # read" and "a key on some reads". The tests now assert it on
        # every path in the public set, with no key, on a LAN bind.
        allowed = self._authorised("read") if EXPOSED else (
            path in _PUBLIC_READS or self._authorised("read"))
        if not allowed and _is_models_path(path):
            # A client that only spends capacity still needs to see
            # what is available to spend it on - route scope is
            # enough to list or read models, not just read scope.
            # (Pax, 2026-12-11: route-only clients were locked out.)
            allowed = self._authorised("route")
        if not allowed:
            self._send(401, {"error": "unauthorised"})
            return
        m = _load_mesh()

        if path == "/mesh/agents":
            # Registry enumeration is not a device-read: it lists every
            # agent's id, scopes and usage, which is the registry's own
            # administration - not a fact about the mesh's targets or
            # models. A read-scoped device or agent does not get this.
            if not self._authorised("master"):
                self._send(401, {"error": "unauthorised"})
                return
            # Who is registered against this mesh, what each may do, and
            # what it has used. The registry is the authority: the panel
            # reads this rather than guessing from the reservations.
            try:
                rows = agent_registry.agents()
            except Exception as exc:  # noqa: BLE001
                self._send(500, {"error": str(exc)})
                return
            out = []
            for row in rows:
                aid = row.get("id", "")
                out.append({
                    "id": aid,
                    "display_name": row.get("display_name", "") or aid,
                    "owner": row.get("owner", ""),
                    "created": row.get("created", 0),
                    "last_seen": row.get("last_seen", 0),
                    "scopes": row.get("scopes") or [],
                    "revoked": bool(row.get("revoked")),
                    "usage": agent_registry.get_usage(aid),
                })
            self._send(200, {"agents": out})
            return

        if path in ("/mesh/ledger", "/ledger"):
            # The Week tab's data: a month of requests, tokens, and who
            # asked for them. This route is deliberately NOT in the
            # public set - the ledger is accounting, not a catalogue,
            # and it says who spent what.
            try:
                days = int(self._query().get("days", "7"))
            except (TypeError, ValueError):
                days = 7
            days = max(1, min(days, ledger.RETENTION_DAYS))
            self._send(200, ledger.summarize(days))
            return

        if path in ("/", "/v1/models", "/models"):
            data = []
            for r in m.available():
                data.append({
                    "id": r["mesh_id"],
                    "object": "model",
                    "created": int(time.time()),
                    "owned_by": r["target"],
                    # the fields a client that only knows OpenAI asks for
                    "target": r["target"],
                    "model_id": r["model_id"],
                    "status": r.get("status"),
                    "npu_usage": r.get("npu_usage"),
                    "context_window": r.get("context_window"),
                })
            self._send(200, {"object": "list", "data": data})
            return

        if path.startswith("/v1/models/"):
            want = path[len("/v1/models/"):]
            row = m.by_mesh_id(want)
            if row is None:
                self._send(404, {"error": f"no model {want}"})
                return
            self._send(200, row)
            return

        if path in ("/mesh/targets", "/targets"):
            out = []
            for t in m.targets:
                h = M.health(t)
                out.append({
                    "id": t.id,
                    "kind": h["kind"],
                    "health": "up" if h["ok"] else "down",
                    "http": h["http"],
                    "ms": h["ms"],
                    "models_served": h["models"],
                    "note": t.note,
                })
            self._send(200, {"targets": out})
            return

        if path in ("/mesh/ui", "/ui/data"):
            self._send(200, _ui_payload(m))
            return

        if path in ("/mesh/config", "/mesh/config/targets"):
            self._send(200, {
                "targets": m.raw.get("targets") or {},
                "config_targets": m.raw.get("targets") or {},
                "defaults": m.defaults,
                "policy": m.policy,
                "auto_restore": m.raw.get("auto_restore", True),
            })
            return

        if path == "/mesh/config/keep_resident":
            # The keep-resident feature whole: the switch AND the per-box
            # lists, plus what each box actually offers, so the panel can
            # offer a choice instead of asking the operator to type a model
            # id from memory.
            state = m.keep_resident_state()
            available: dict[str, list[dict]] = {}
            unavailable: dict[str, str] = {}
            for tgt in m.targets:
                if tgt.kind != "tiiny":
                    continue
                rows: list[dict] = []
                try:
                    rows = M.catalogue(tgt).get("models") or []
                except Exception as e:
                    # Not swallowed: a picker with nothing in it looks like
                    # "this box has no models", which is a different and
                    # wrong answer.
                    unavailable[tgt.id] = str(e)
                declared = set(tgt.unsupported_models or [])
                available[tgt.id] = [
                    {"model_id": r.get("model_id"), "status": r.get("status"),
                     "npu_usage": r.get("npu_usage"),
                     "runnable": r.get("runnable")}
                    for r in rows
                    if r.get("model_id")
                    and r.get("status") in ("downloaded", "running")
                    # A model the box's operating system cannot run is
                    # not a choice.
                    and r.get("model_id") not in declared
                    # And a model the catalogue has marked not-runnable is
                    # not one to offer: the router will not pick it either,
                    # so offering it is offering something that does not
                    # work.
                    and r.get("runnable") is not False
                ]
            state["available"] = available
            if unavailable:
                state["unavailable"] = unavailable
            self._send(200, state)
            return

        if path == "/mesh/config/auto_restore":
            # The switch, its meaning, and what it is set to. Read-only and
            # unauthenticated like the rest of the dashboard's data: it is a
            # setting, not a credential.
            self._send(200, m.auto_restore_state())
            return

        if path in ("/mesh/policy", "/mesh/config/policy"):
            caps = sorted(set(list(m.policy.keys()) + list(m.defaults.keys())))
            self._send(200, {
                "policy": m.policy,
                "resolved": {c: m.policy_for(c) for c in caps},
                "capabilities": caps,
            })
            return

        if path in ("/ui", "/ui/"):
            page = Path(__file__).resolve().parent / "ui" / "index.html"
            if not page.exists():
                self._send(404, {"error": "no dashboard at " + str(page)})
                return
            # The dashboard is a live view and carries its own CSS and JS
            # inline, so a cached copy is a copy of an OLD dashboard. Say
            # so, or the browser keeps serving yesterday's buttons.
            self._send(200, page.read_bytes(), "text/html; charset=utf-8",
                       {"Cache-Control": "no-store, max-age=0",
                        "Pragma": "no-cache",
                        "Expires": "0"})
            return

        if path in ("/ui/background", "/mesh/background"):
            image = _background_path(m)
            if not image or not Path(image).expanduser().exists():
                self._send(404, {"error": "no background image configured"})
                return
            try:
                data = Path(image).expanduser().read_bytes()
            except OSError as e:
                self._send(404, {"error": f"cannot read the background: {e}"})
                return
            ctype = "image/png"
            if data[:2] == b"\xff\xd8":
                ctype = "image/jpeg"
            elif data[:4] == b"RIFF":
                ctype = "image/webp"
            elif data[:6] in (b"GIF87a", b"GIF89a"):
                ctype = "image/gif"
            self._send(200, data, ctype)
            return

        if path in ("/mesh/health", "/health"):
            # The version goes in the health answer because "is the right
            # code running?" is a health question. An upgrade that leaves
            # the old process serving looks perfectly healthy - it answers
            # 200 and everything works - and nothing in the response says
            # which version is actually on the wire. This is the field
            # that lets a reader check.
            self._send(200, {"ok": True, "targets": len(m.targets),
                              "models": len(m.available()),
                              "version": _version()})
            return

        if path == "/mesh/upgrade/status":
            # Local-only status: current version, install method, restart
            # mode, and busy state. Never contacts PyPI (no background
            # polling, no telemetry).
            try:
                upg = _load_upgrade()
                snap = upg.upgrade_status_snapshot(current=_version())
                self._send(200, snap)
            except Exception as exc:  # noqa: BLE001
                self._send(500, {"ok": False, "error": str(exc)})
            return

        if path == "/mesh/vault/status":
            # What the Vault holds, per box, and how current it is.
            # Not a public read: the answer carries the box addresses, and
            # the Vault is not a catalogue.
            client = _vault_client()
            if client is None:
                self._send(404, {"error": "no vault configured"})
                return
            try:
                self._send(200, client.status(manifest=vault.read_manifest()))
            except Exception as exc:  # noqa: BLE001
                self._send(502, {"error": str(exc)})
            return

        if path == "/mesh/vault/sources":
            # The source inventory for one corpus on one box, paged.
            # The registry is the authority on what the mesh owns, so
            # ownership is computed here rather than in the browser.
            client = _vault_client()
            if client is None:
                self._send(404, {"error": "no vault configured"})
                return
            q = self._query()
            box_id = str(q.get("box") or "").strip()
            corpus = str(q.get("corpus") or "").strip()
            subject = str(q.get("subject") or "").strip()
            try:
                offset = max(0, int(q.get("offset") or 0))
                limit = min(500, max(1, int(q.get("limit") or 50)))
            except (TypeError, ValueError):
                offset, limit = 0, 50
            registry = client.registry()
            if subject and not corpus:
                spec = client.subject(subject)
                if spec is not None and spec.corpora:
                    # A subject's corpora are declarations, so the label
                    # is what the caller named - not a key and not a
                    # type.
                    corpus = spec.corpora[0].get("name") or ""
            if not box_id and corpus:
                box = client.box_for_corpus(corpus)
                box_id = box.id if box else ""
            if not box_id:
                box = client.default_box()
                box_id = box.id if box else ""
            if not box_id:
                self._send(404, {"error": "no Tiiny box with a vault is configured"})
                return
            records = vault.vault_sources.sources_for_corpus(box_id, corpus, registry)
            window = records[offset:offset + limit]
            self._send(200, {
                "box": box_id,
                "corpus": corpus,
                "offset": offset,
                "limit": limit,
                "total": len(records),
                # Custody is the count that matters for a decision:
                # only managed sources may be evicted or deleted.
                # Provenance is reported too, because it is a different
                # fact and the two must not be confused.
                "managed": sum(1 for r in records
                               if vault.vault_sources.is_managed(r)),
                "unmanaged": sum(1 for r in records
                                 if not vault.vault_sources.is_managed(r)),
                "owned": sum(1 for r in records if r.get("by") == "bridge"),
                "observed": sum(1 for r in records if r.get("by") != "bridge"),
                "sources": window,
            })
            return

        if path.startswith("/mesh/vault/job/"):
            # The progress of a load job.
            job_id = path.rsplit("/", 1)[-1]
            # A job lives on the runner of the box it was started for, and
            # the box is not known from the job id alone. Every runner is
            # asked, because a caller that only has a job id still needs
            # to be able to ask how it is doing.
            job = None
            for runner in list(_LOAD_RUNNERS.values()):
                job = runner.job(job_id)
                if job is not None:
                    break
            if job is None:
                self._send(404, {"error": f"no job {job_id}"})
                return
            self._send(200, job)
            return

        if path == "/mesh/vault/evict/preview":
            # What an eviction WOULD remove. Reads only, and writes
            # nothing: the operator confirms this, and then the apply
            # route checks that the corpus has not changed underneath.
            client = _vault_client()
            if client is None:
                self._send(404, {"error": "no vault configured"})
                return
            q = self._query()
            box_id = str(q.get("box") or "").strip()
            corpus = str(q.get("corpus") or "").strip()
            if not corpus:
                self._send(400, {"error": "corpus is required"})
                return
            if not box_id:
                box = client.box_for_corpus(corpus)
                box_id = box.id if box else ""
            if not box_id:
                self._send(404, {"error": "no Tiiny box with a vault is configured"})
                return
            try:
                plan = vault.vault_sources.evict_plan(box_id, corpus, client.registry())
            except Exception as exc:  # noqa: BLE001
                self._send(502, {"error": str(exc)})
                return
            plan["box_hold"] = _vault_hold(box_id)
            self._send(200, plan)
            return

        if path == "/mesh/vault/discover":
            # Catalogue what is already in an appliance's vault (D7).
            #
            # The published solution ships an EMPTY registry, because
            # we are not assuming that everybody wants the same corpus.
            # But an appliance's vault is rarely empty when the mesh
            # arrives: it holds whatever was there before, including
            # the TiinyOS chat agent's own memories.
            #
            # This route is a DRY RUN by default. It reads the
            # appliance's inventory, classifies every source, and says
            # what it would catalogue and what it would offer - without
            # writing a single record. The operator sees the catalogue
            # before it exists. A POST to /mesh/vault/catalog is what
            # makes it real.
            client = _vault_client()
            if client is None:
                self._send(404, {"error": "no vault configured"})
                return
            q = self._query()
            box_id = str(q.get("box") or "").strip()
            box = _resolve_box(client, box_id)
            if box is None:
                self._send(404, {"error": "no Tiiny box with a vault is configured"})
                return
            corpus = str(q.get("corpus") or "").strip()
            subject = str(q.get("subject") or "").strip()
            try:
                plan = _discover_plan(client, box, corpus=corpus, subject=subject)
            except Exception as exc:  # noqa: BLE001
                self._send(502, {"error": str(exc)})
                return
            self._send(200, plan)
            return

        if path == "/mesh/vault/capacity":
            # How much room is left on an appliance.
            #
            # The appliance reports its own budget, and that is the only
            # honest source: the mesh cannot measure the disk without
            # root, and a solution that needed root would not be
            # installable by the people meant to use it.
            client = _vault_client()
            if client is None:
                self._send(404, {"error": "no vault configured"})
                return
            q = self._query()
            box_id = str(q.get("box") or "").strip()
            box = _resolve_box(client, box_id)
            if box is None:
                self._send(404, {"error": "no Tiiny box with a vault is configured"})
                return
            try:
                report = _capacity_report(client, box)
            except Exception as exc:  # noqa: BLE001
                self._send(502, {"error": str(exc)})
                return
            self._send(200, report)
            return

        if path == "/mesh/vault/attribute":
            # Which sources an answer came from, and whether each is
            # tracked. A hit with no registry record is reported
            # unattributed, never guessed.
            client = _vault_client()
            if client is None:
                self._send(404, {"error": "no vault configured"})
                return
            q = self._query()
            question = str(q.get("question") or "").strip()
            if not question:
                self._send(400, {"error": "question is required"})
                return
            corpus = str(q.get("corpus") or "").strip()
            try:
                top_k = min(50, max(1, int(q.get("top_k") or 10)))
            except (TypeError, ValueError):
                top_k = 10
            try:
                result = client.retrieve(question, top_k=top_k, corpus=corpus)
            except vault.VaultError as exc:
                self._send(502, {"error": str(exc)})
                return
            registry = client.registry()
            box_id = result.get("box") or ""
            rows = []
            for entry in result.get("results") or []:
                name = entry.get("source") or ""
                record = vault.vault_sources.find_by_filename(box_id, name, registry)
                rows.append({
                    "source": name,
                    "tracked": record is not None,
                    "by": (record or {}).get("by"),
                    "state": (record or {}).get("state"),
                    "publisher": (record or {}).get("publisher"),
                    "source_url": (record or {}).get("source_url"),
                    "published_at": (record or {}).get("published_at"),
                    "semantic_score": entry.get("semantic_score"),
                })
            result["attribution"] = rows
            result["unattributed"] = sum(1 for r in rows if not r["tracked"])
            self._send(200, result)
            return

        if path in ("/mesh/models", "/models"):
            # The PROVIDER view: every model a target offers, with the
            # routing allow-list taken out of the way. The panel asks
            # for one target at a time, because OpenRouter's list is
            # hundreds of models long.
            q = self._query()
            tid = (q.get("target") or "").strip()
            if not tid:
                self._send(400, {"error": "target is required: /mesh/models?target=<id>"})
                return
            state = m.provider_catalogue(tid)
            self._send(200 if state.get("ok") else 404, state)
            return

        if path in ("/mesh/catalogue", "/catalogue"):
            rows = m.catalogue()
            by_target = {}
            for r in rows:
                by_target.setdefault(r["target"], []).append(r)
            self._send(200, {
                "object": "list",
                "total": len(rows),
                "chat_routable": len(m.chat_catalogue()),
                "targets": [{
                    "id": t.id,
                    "kind": t.kind,
                    "priority": t.priority,
                    "capabilities": t.capabilities,
                    "models": by_target.get(t.id, []),
                } for t in m.targets],
            })
            return

        if path in ("/mesh/manifest/overrides", "/manifest/overrides"):
            self._send(200, {
                "ok": True,
                "overrides": manifest_overrides_mod.load(),
            })
            return

        if path in ("/mesh/manifest", "/manifest"):
            # **The manifest, resolved against the live estate.**
            #
            # This is the shared model knowledge, so every harness gets
            # the same set from the same place instead of carrying its
            # own table. The shape is harness-neutral: categories, their
            # ordered candidates, and each candidate's ACTUAL state on
            # the target that offers it.
            #
            # `?category=code` narrows it to one class AND returns that
            # class's candidates in the exact shape the intent
            # contract wants - a list of {"target", "model"} pairs - so
            # a caller can send the set straight to /v1/chat/completions
            # as a placement request without translating anything.
            #
            # `?intent=1` returns a wrapper with version, category, and
            # the candidate list in `candidates`, ready for a caller to
            # unwrap and send in an intent placement request.
            rows = m.catalogue()
            by_target = {}
            for r in rows:
                by_target.setdefault(r["target"], []).append(r)
            try:
                resolved = manifest_resolver_mod.resolve(
                    by_target, manifest_overrides_mod.load())
            except Exception as exc:
                self._send(500, {"error": "could not resolve the manifest: %s"
                                 % exc})
                return
            q = self._query()
            category = (q.get("category") or "").strip()
            if category:
                if category not in (resolved.get("categories") or {}):
                    self._send(404, {
                        "error": "no such category: %s" % category,
                        "categories": sorted(resolved.get("categories") or {}),
                    })
                    return
                entry = resolved["categories"][category]
                if q.get("intent"):
                    self._send(200, {
                        "version": resolved.get("version"),
                        "category": category,
                        "candidates": manifest_resolver_mod.candidate_set(
                            resolved, category),
                    })
                    return
                self._send(200, {
                    "version": resolved.get("version"),
                    "source_date": resolved.get("source_date"),
                    "provenance": resolved.get("provenance"),
                    "category": category,
                    "candidates": entry.get("candidates") or [],
                    "unavailable": entry.get("unavailable") or [],
                    "intent_candidates": manifest_resolver_mod.candidate_set(
                        resolved, category),
                })
                return
            self._send(200, resolved)
            return

        if path in ("/mesh/storage", "/storage"):
            self._send(200, m.storage())
            return

        if path.startswith("/mesh/storage/"):
            target_id = path.split("/")[3]
            self._send(200, m.storage(target_id))
            return

        if path in ("/mesh/find", "/find"):
            q = self._query()
            query = (q.get("q") or q.get("query") or "").strip()
            if not query:
                self._send(400, {"error": "find needs a query: /mesh/find?q=..."})
                return
            try:
                limit = int(q.get("limit") or 8)
            except ValueError:
                limit = 8
            self._send(200, m.find(query, q.get("type") or "", limit))
            return

        # read-only admin proxies: NPU headroom, device status, the store
        if path.startswith("/mesh/npu/") or path.startswith("/mesh/status/") \
                or path.startswith("/mesh/store/") or path.startswith("/mesh/running/"):
            kind, target_id = path.split("/")[2], path.split("/")[3]
            target = m.by_id.get(target_id)
            if target is None:
                self._send(404, {"error": f"no target {target_id}"})
                return
            routes = {
                "npu": "/api/v1/npu/status",
                "status": "/api/v1/sys/status",
                "store": "/api/v1/models/online_models",
                "running": "/api/v1/models/running",
            }
            if kind not in routes:
                self._send(404, {"error": f"no proxy {kind}"})
                return
            st, payload, _ = M._request(target.admin(routes[kind]), target.key(),
                                        timeout=30)
            self._send(st or 502, payload if payload is not None else
                       {"error": "target unreachable"})
            return

        if path in ("/mesh/openrouter/credits", "/mesh/credits"):
            from . import openrouter
            force = "refresh=1" in (self.path.split("?", 1) + [""])[1]
            self._send(200, openrouter.credits(force=force))
            return

        if path in ("/mesh/minimax/quota", "/mesh/minimax"):
            from . import minimax_quota
            force = "refresh=1" in (self.path.split("?", 1) + [""])[1]
            self._send(200, minimax_quota.quota(force=force))
            return

        if path == "/mesh/amc":
            from . import mesh_amc
            force = "refresh=1" in (self.path.split("?", 1) + [""])[1]
            self._send(200, mesh_amc.collect({"amc": m.raw.get("amc", {}), "force": force}))
            return

        if path in ("/mesh/readme", "/readme"):
            from . import mdrender
            readme_path = Path(__file__).resolve().parent / "README.md"
            if not readme_path.exists():
                self._send(404, {"error": "README.md not found"})
                return
            html = mdrender.render_markdown(readme_path.read_text(encoding="utf-8"), title="Uncommon Agency Documentation")
            self._send(200, html.encode("utf-8"), ctype="text/html; charset=utf-8")
            return

        if path == "/mesh/fallback":
            chat_sec = ((m.policy.get("chat") or {}).get("secondary") or "").strip()
            if not chat_sec or chat_sec.lower() == "none":
                current = "none"
                model_val = None
            elif "openrouter" in chat_sec:
                current = "openrouter"
                model_val = chat_sec
            elif "minimax" in chat_sec:
                current = "minimax"
                model_val = chat_sec
            else:
                current = "other"
                model_val = chat_sec
            self._send(200, {
                "ok": True,
                "current": current,
                "model": model_val,
                "options": {
                    "none": None,
                    "openrouter": "openrouter/google/gemini-3.8-flash",
                    "minimax": "minimax/MiniMax-M3.1-Flash",
                },
            })
            return

        if path in ("/mesh/pools", "/pools"):
            self._send(200, m.pools())
            return

        if path in ("/mesh/reservations", "/reservations"):
            # Who holds which Tiiny, and for how much longer.
            self._send(200, {"reservations": RESV.active(),
                              "agent": _caller_agent(self)})
            return

        if path in ("/mesh/availability", "/availability"):
            # Per-box state: reserved, busy, or free. The answer an agent
            # asks before it dispatches work to a device.
            payload = _availability(m)
            payload["agent"] = _caller_agent(self)
            self._send(200, payload)
            return

        if path in ("/mesh/activity", "/activity"):
            # Live "is this box working right now" telemetry. Served from
            # the sampler's rolling history, so the panel can draw a
            # sparkline without polling the appliances itself.
            snap = ACTIVITY.snapshot() if ACTIVITY else {"targets": []}
            if path == "/mesh/activity" and self.path.find("history=0") != -1:
                for entry in snap.get("targets") or []:
                    entry.pop("history", None)
            self._send(200, snap)
            return

        if path == "/mesh/vault/unload/inventory":
            # Per-box inventory from the registry: which corpora exist
            # on this box, how many sources and chunks each has, how
            # many bytes of documents, and the free space the box
            # reports.
            client = _vault_client()
            if client is None:
                self._send(404, {"error": "no vault configured"})
                return
            b = self._body()
            box_id = str(b.get("box") or "").strip()
            if not box_id:
                box = client.default_box()
                box_id = box.id if box else ""
            if not box_id:
                self._send(404, {"error": "no Tiiny box with a vault is configured"})
                return
            from . import vault_unload as U
            # Get free space from the appliance so the report is honest.
            free_bytes = None
            system_bytes = None
            try:
                from . import vault_catalog
                box = client.box_by_id(box_id) or client.box_for_corpus(box_id)
                if box is not None:
                    base_url = f"http://{box.host}"
                    key = vault.auth_key(box.cli_config or client.cli_config)
                    health = vault_catalog.fetch_health(base_url, key, timeout=45)
                    system_bytes = (health.get("disks") or {}).get("total")
                    system_free = (health.get("disks") or {}).get("free")
                    if system_free is not None:
                        free_bytes = system_free
            except Exception:
                pass  # inventory still works without health data
            try:
                reg = client.registry()
                subjects = {}
                for sub in (client.subjects() or []):
                    s = sub.as_dict() if hasattr(sub, "as_dict") else sub
                    subjects[s.get("name", "")] = s
                result = U.inventory(box_id, registry=reg, subjects=subjects,
                                     free_bytes=free_bytes, system_bytes=system_bytes)
            except Exception as exc:  # noqa: BLE001
                self._send(502, {"error": str(exc)})
                return
            self._send(200, result)
            return

        if path == "/mesh/vault/unload/preview":
            # Scope confirmation: exactly what would be removed, and
            # whether a hold on the box refuses the operation. The
            # operator reads this, confirms, and the apply route
            # re-derives the token.
            client = _vault_client()
            if client is None:
                self._send(404, {"error": "no vault configured"})
                return
            b = self._body()
            box_id = str(b.get("box") or "").strip()
            corpus = str(b.get("corpus") or "").strip()
            requester = m.agent if hasattr(m, "agent") and m.agent else ""
            if not corpus:
                self._send(400, {"error": "corpus is required"})
                return
            if not box_id:
                box = client.box_for_corpus(corpus)
                box_id = box.id if box else ""
            if not box_id:
                self._send(404, {"error": "no Tiiny box with a vault is configured"})
                return
            try:
                from . import vault_unload as U
                reg = client.registry()
                subjects = {}
                for sub in (client.subjects() or []):
                    s = sub.as_dict() if hasattr(sub, "as_dict") else sub
                    subjects[s.get("name", "")] = s
                plan = U.preview(box_id, corpus, requester=requester,
                                 registry=reg, subjects=subjects)
                plan["box_hold"] = _vault_hold(box_id)
            except Exception as exc:  # noqa: BLE001
                self._send(502, {"error": str(exc)})
                return
            self._send(200, plan)
            return

        if path == "/mesh/vault/unload/jobs":
            # Queue overview: every unload job across all boxes, with
            # progress and state. A caller can poll this to see what
            # is running, done, or failed.
            from . import vault_unload as U
            runners = list(_UNLOAD_RUNNERS.values())
            all_jobs = []
            for runner in runners:
                try:
                    all_jobs.extend(runner.jobs())
                except Exception:
                    pass
            self._send(200, {"jobs": all_jobs, "queue_depth": len([
                j for j in all_jobs if j.get("state") == "running"
            ])})
            return

        self._send(404, {"error": "not found", "path": path})

    # ----------------------------------------------------------------- POST
    def do_POST(self):
        path = _norm_path(self.path)
        # The scope this path requires. Fail closed: an unrecognised
        # path needs `master`, not the old default of `read` - a route
        # added here without an entry in the map gets the strictest
        # gate, not the loosest.
        body = self._body() if path == "/mesh/vault/refresh" else None
        required = _required_post_scope(path, body)
        if not self._authorised(required):
            self._drain_body()
            if (path in _PANEL_SCOPE_PATHS or path == "/manifest/overrides") and self._identity().get("ok"):
                self._send(403, {"error": "forbidden"})
            else:
                self._send(401, {"error": "unauthorised"})
            return
        m = _load_mesh()
        # Who is asking - see do_GET. The agent header decides whether a
        # reserved Tiiny may be used for this request.
        m.agent = _caller_agent(self)

        if path.startswith("/mesh/agents/") and path.endswith("/revoke"):
            # Revoking withdraws access. The agent's key stops working on
            # its next request - the registry is consulted per request, so
            # there is nothing to restart and nothing to expire.
            #
            # This is the MASTER scope: it changes who may do what, and
            # the generic POST gate only asks for a plain authorisation.
            if not self._authorised("master"):
                self._drain_body()
                self._send(401, {"error": "unauthorised"})
                return
            agent_id = unquote_plus(path[len("/mesh/agents/"):-len("/revoke")])
            if not agent_id:
                self._send(400, {"error": "an agent id is required"})
                return
            try:
                record = agent_registry.revoke(agent_id)
            except Exception as exc:  # noqa: BLE001
                self._send(400, {"error": str(exc)})
                return
            agent_registry.audit("revoked", agent_id, "master", True,
                                 "revoked by the operator from %s"
                                 % self.client_address[0])
            self._send(200, {"revoked": True, "agent": record})
            return

        # ---------------------------------------------------------- the Vault
        #
        # The read path and the write path have different rules, and the
        # difference is deliberate.
        #
        # A READ embeds one question. The embedding model is 2% of the NPU
        # and co-resides with the generalist, so the blast radius is
        # small - and refusing the read would take the tool away in
        # exactly the situation an agent needs it, which is while
        # somebody else is coding on that box. So a read proceeds and
        # REPORTS the hold, so the caller can see who has the box.
        #
        # A WRITE embeds a whole corpus - minutes of NPU time on a box
        # that is somebody's workspace. That is guaranteed interference,
        # not a risk of it, so a write refuses and says who holds the box
        # and for how long.
        if path in ("/mesh/vault/retrieve", "/mesh/vault/query"):
            client = _vault_client()
            if client is None:
                self._send(404, {"error": "no vault configured"})
                return
            b = self._body()
            question = str(b.get("question") or "").strip()
            if not question:
                self._send(400, {"error": "question is required"})
                return
            # Name the box before the call: a failure has to be able to
            # say who holds it, and after a timeout there is no result
            # to take the box name from.
            corpus = str(b.get("corpus") or "").strip()
            target_box = client.box_for_corpus(corpus) or client.default_box()
            box_id = target_box.id if target_box else ""
            try:
                if path.endswith("/retrieve"):
                    try:
                        top_k = int(b.get("top_k") or 5)
                    except (TypeError, ValueError):
                        top_k = 5
                    floor = b.get("floor")
                    # A caller that asks for the slow path gets the slow
                    # path. Silently ignoring the flag would mean the
                    # operator cannot tell which behaviour they got.
                    fast = b.get("fast_mode")
                    if fast is not None:
                        fast = bool(fast)
                    result = client.retrieve(
                        question, top_k=top_k, corpus=corpus,
                        floor=float(floor) if floor is not None else None,
                        fast_mode=fast)
                else:
                    result = client.query(question)
            except vault.VaultError as exc:
                failure = {"error": str(exc)}
                hold = _vault_hold(box_id)
                if hold:
                    failure["box_hold"] = hold
                self._send(502, failure)
                return
            # Report who holds the box, so the agent knows what it is
            # reading on top of.
            hold = _vault_hold(result.get("box") or "")
            if hold:
                result["box_hold"] = hold
            self._send(200, result)
            return

        if path == "/mesh/vault/refresh":
            client = _vault_client()
            if client is None:
                self._send(404, {"error": "no vault configured"})
                return
            b = self._body()
            corpus = str(b.get("corpus") or "").strip()
            if not corpus:
                self._send(400, {"error": "corpus is required"})
                return
            directory = str(b.get("directory") or "").strip()
            apply = bool(b.get("apply"))
            box = client.box_for_corpus(corpus) or client.default_box()
            if box is None:
                self._send(404, {"error": "no Tiiny box with a vault is configured"})
                return
            # Planning is free and writes nothing, so a plan is always
            # allowed. APPLYING embeds a corpus on a box that is somebody's
            # workspace, so it needs both the request and the box to be
            # free: an explicit apply, and no other agent holding the box.
            if apply:
                conflict = _vault_reservation_conflict(box.id, m.agent)
                if conflict:
                    # 409: the request was understood, and the world says no.
                    self._send(409, conflict)
                    return
            try:
                result = client.refresh(box, corpus, directory,
                                         apply=apply,
                                         prune=bool(b.get("prune")))
            except vault.VaultError as exc:
                self._send(502, {"error": str(exc)})
                return
            self._send(200, result)
            return

        if path == "/mesh/fallback":
            b = self._body()
            target_val = b.get("target")
            target_choice = str(target_val or "").strip().lower()
            if target_choice in ("none", "null", ""):
                res = m.set_policy("chat", secondary="")
                if not res.get("ok"):
                    self._send(500, res)
                    return
                self._send(200, {
                    "ok": True,
                    "current": "none",
                    "model": None,
                    "hermes_synced": False,
                    "hermes_fallback": None,
                })
                return
            options = {
                "openrouter": ("openrouter/google/gemini-3.8-flash", "openrouter", "google/gemini-3.8-flash"),
                "minimax": ("minimax/MiniMax-M3.1-Flash", "minimax", "MiniMax-M3"),
            }
            if target_choice not in options:
                self._send(400, {"error": f"target must be one of: {['none'] + list(options.keys())}"})
                return
            mesh_secondary, hermes_prov, hermes_mod = options[target_choice]
            res = m.set_policy("chat", secondary=mesh_secondary)
            if not res.get("ok"):
                self._send(500, res)
                return
            synced = _sync_hermes_fallback(hermes_prov, hermes_mod)
            self._send(200, {
                "ok": True,
                "current": target_choice,
                "model": mesh_secondary,
                "hermes_synced": synced,
                "hermes_fallback": {"provider": hermes_prov, "model": hermes_mod},
            })
            return

        if path == "/mesh/config/keep_resident":
            b = self._body()
            if "target" not in b:
                self._send(400, {"error": "target is required"})
                return
            mode = b.get("mode")
            models = b.get("models")
            if mode == "none" and models is None:
                models = []
            elif not isinstance(models, list):
                self._send(400, {"error": "models is required (a list, possibly empty)"})
                return
            result = m.set_keep_resident(str(b.get("target") or ""), models, mode=mode)
            self._send(200 if result.get("ok") else 400, result)
            return

        if path == "/mesh/config/auto_restore":
            b = self._body()
            if "enabled" not in b:
                self._send(400, {"error": "enabled is required (true or false)"})
                return
            # NOT bool(...): `bool("false")` is True, and the string
            # "false" is what a client that is careless sends. The mesh
            # refuses anything that is not a real boolean.
            result = m.set_auto_restore(b.get("enabled"))
            self._send(200 if result.get("ok") else 400, result)
            return

        if path == "/mesh/upgrade/check":
            # User-initiated PyPI update check (no telemetry, no auto-apply).
            try:
                upg = _load_upgrade()
                cur = _version()
                check = upg.check_for_updates(cur)
                snap = upg.upgrade_status_snapshot(current=cur)
                target = check.get("latest") or cur
                method = upg.detect_install_method()
                exact_cmd = upg.exact_upgrade_command(target, method)
                rollback_preview = upg.rollback_instruction(
                    cur, "<backup-directory-created-before-upgrade>")
                self._send(200, {
                    "ok": True,
                    "current": check.get("current", cur),
                    "latest": check.get("latest"),
                    "available": bool(check.get("available")),
                    "message": check.get("message", ""),
                    "release_notes": check.get("release_notes") or {
                        "url": None, "verified": False,
                        "note": "No release notes verified.",
                    },
                    "install_method": snap.get("install_method", "unknown"),
                    "gateway_mode": snap.get("gateway_mode", "unknown"),
                    "can_self_upgrade": bool(snap.get("can_self_upgrade")),
                    "busy": snap.get("busy") or {"allowed": True, "active": []},
                    "exact_command": exact_cmd,
                    "restart_step": snap.get("restart_step", ""),
                    "rollback_preview": rollback_preview,
                    "auto_upgrade": False,
                    "telemetry": False,
                })
            except Exception as exc:  # noqa: BLE001
                self._send(500, {"ok": False, "error": str(exc)})
            return

        if path == "/mesh/upgrade/apply":
            # User-initiated upgrade execution. Requires explicit confirmation
            # and target version. Refuses while busy (409), backs up metadata
            # first, never logs secrets, and returns either verified upgrade or
            # honest exact pinned command + restart + rollback instructions.
            b = self._body()
            if b.get("confirm") is not True:
                self._send(400, {
                    "ok": False,
                    "error": "Explicit user confirmation required: send confirm: true.",
                })
                return
            target = str(b.get("target") or "").strip()
            if not target:
                self._send(400, {"ok": False, "error": "target version is required"})
                return
            try:
                upg = _load_upgrade()
                result = upg.execute_panel_upgrade(target, current=_version())
                status_code = int(result.get("status") or (200 if result.get("ok") else 500))
                self._send(status_code, result)
            except Exception as exc:  # noqa: BLE001
                self._send(500, {"ok": False, "error": str(exc)})
            return

        if path == "/mesh/config/target/enable":
            b = self._body()
            tid = str(b.get("target") or "").strip()
            if not tid:
                self._send(400, {"error": "target is required"})
                return
            enabled = b.get("enabled")
            if not isinstance(enabled, bool):
                self._send(400, {"error": "enabled must be true or false"})
                return
            cfg_path = getattr(m, "config_path", None) or CONFIG
            try:
                res = config_engine.apply_config(
                    cfg_path,
                    lambda doc: config_engine.set_target_enabled(doc, tid, enabled),
                )
                if res.get("ok") and hasattr(m, "_write_sibling"):
                    try:
                        m._write_sibling(lambda doc: config_engine.set_target_enabled(doc, tid, enabled))
                    except Exception:
                        pass
                self._send(200 if res.get("ok") else 400, res)
            except Exception as exc:
                self._send(400, {"error": str(exc)})
            return

        if path in ("/mesh/config/target/upsert", "/mesh/config/target/save"):
            b = self._body()
            tid = str(b.get("target") or "").strip()
            spec = b.get("spec")
            if not tid:
                self._send(400, {"error": "target is required"})
                return
            if not isinstance(spec, dict):
                self._send(400, {"error": "spec must be an object"})
                return
            cfg_path = getattr(m, "config_path", None) or CONFIG
            try:
                res = config_engine.apply_config(
                    cfg_path,
                    lambda doc: config_engine.upsert_target(doc, tid, spec),
                )
                if res.get("ok") and hasattr(m, "_write_sibling"):
                    try:
                        m._write_sibling(lambda doc: config_engine.upsert_target(doc, tid, spec))
                    except Exception:
                        pass
                self._send(200 if res.get("ok") else 400, res)
            except Exception as exc:
                self._send(400, {"error": str(exc)})
            return

        if path == "/mesh/config/target/remove":
            b = self._body()
            tid = str(b.get("target") or "").strip()
            if not tid:
                self._send(400, {"error": "target is required"})
                return
            cfg_path = getattr(m, "config_path", None) or CONFIG
            try:
                res = config_engine.apply_config(
                    cfg_path,
                    lambda doc: config_engine.remove_target(doc, tid),
                )
                if res.get("ok") and hasattr(m, "_write_sibling"):
                    try:
                        m._write_sibling(lambda doc: config_engine.remove_target(doc, tid))
                    except Exception:
                        pass
                self._send(200 if res.get("ok") else 400, res)
            except Exception as exc:
                self._send(400, {"error": str(exc)})
            return

        if path in ("/mesh/manifest/overrides", "/manifest/overrides"):
            b = self._body()
            action = b.get("action") or "save"
            if action == "reset":
                category = b.get("category")
                if category:
                    data = manifest_overrides_mod.reset_category(str(category).strip())
                else:
                    manifest_overrides_mod.clear()
                    data = {}
                self._send(200, {"ok": True, "action": "reset", "overrides": data})
                return
            if action == "add_model":
                category = str(b.get("category") or "").strip()
                model = str(b.get("model") or "").strip()
                if not category or not model:
                    self._send(400, {"error": "category and model are required"})
                    return
                data = manifest_overrides_mod.add_model_to_category(category, model)
                self._send(200, {"ok": True, "action": "add_model", "overrides": data})
                return
            if action == "remove_model":
                category = str(b.get("category") or "").strip()
                model = str(b.get("model") or "").strip()
                if not category or not model:
                    self._send(400, {"error": "category and model are required"})
                    return
                data = manifest_overrides_mod.remove_model_from_category(category, model)
                self._send(200, {"ok": True, "action": "remove_model", "overrides": data})
                return
            if action == "set_category":
                category = str(b.get("category") or "").strip()
                models = b.get("models")
                if not category or not isinstance(models, list):
                    self._send(400, {"error": "category and models (list) are required"})
                    return
                data = manifest_overrides_mod.set_category_models(category, models)
                self._send(200, {"ok": True, "action": "set_category", "overrides": data})
                return
            save_data = b.get("overrides") if isinstance(b.get("overrides"), dict) else b
            manifest_overrides_mod.save(save_data)
            self._send(200, {"ok": True, "action": "save", "overrides": manifest_overrides_mod.load()})
            return

        if path in ("/mesh/policy", "/mesh/config/policy"):
            b = self._body()
            capability = str(b.get("capability") or "").strip()
            if not capability:
                self._send(400, {"error": "capability is required"})
                return
            # absent -> None (leave that slot alone); "" -> clear it
            primary = b["primary"] if "primary" in b else None
            secondary = b["secondary"] if "secondary" in b else None
            primary = None if primary is None else str(primary).strip()
            secondary = None if secondary is None else str(secondary).strip()
            result = m.set_policy(capability, primary, secondary)
            self._send(200 if result.get("ok") else 400, result)
            return

        if path in ("/mesh/config", "/mesh/config/policy/targets"):
            b = self._body()
            saved = m.save_config(b)
            self._send(200 if saved.get("ok") else 400, saved)
            return

        if path in ("/ui/background", "/mesh/background"):
            body, ctype = self._raw_body()
            if not body:
                self._send(400, {"error": "no image bytes in the request"})
                return
            if len(body) > 12 * 1024 * 1024:
                self._send(413, {"error": "the image is larger than 12 MB"})
                return
            kind = (ctype or "").lower()
            if not any(k in kind for k in ("image/png", "image/jpeg", "image/webp",
                                           "image/gif")):
                self._send(415, {"error": "send a png, jpeg, webp or gif"})
                return
            ext = {"image/png": ".png", "image/jpeg": ".jpg",
                   "image/webp": ".webp", "image/gif": ".gif"}.get(kind, ".img")
            saved = m.set_background(body, ext)
            self._send(200 if saved.get("ok") else 400, saved)
            return

        if path in ("/v1/embeddings", "/embeddings"):
            b = self._body()
            want = b.get("model") or ""
            target, upstream, how = m.resolve_capability("embedding", want)
            if target is None:
                _send_inf(self, 404, {"error": "no target serves embeddings",
                                     "hint": "GET /mesh/catalogue lists every model"})
                return
            # **The candidates are the boxes that serve the SAME
            # embedding model.**
            #
            # The dimension is part of the contract: a RAG index breaks if
            # the route shifts underneath it. So moving to another box is
            # fine, because the other box serves the same model - and
            # substituting a DIFFERENT embedding model is not fine at all,
            # whatever it costs.
            cands = m.candidates_for(upstream) or [(target, upstream)]
            last = None
            response = None
            for cand_target, cand_model in cands:
                # **The same guard as chat**: claim the box's session
                # cache, and borrow the model so it is loaded if it is
                # not resident. Without the claim, concurrent embedding
                # requests are not counted at all.
                claimed = False
                borrowed = None
                try:
                    ok, _count = m._inflight_acquire(cand_target, cand_model)
                    if not ok:
                        last = {"error": "%s is already serving %s"
                                % (cand_target.id, cand_model),
                                "status": 409, "retryable": True,
                                "detail": "1 request(s) are in flight on %s and "
                                          "the limit is 1. The cache headroom "
                                          "is there for one at a time." % cand_target.id}
                        continue
                    claimed = True
                    if cand_target.kind == "tiiny":
                        borrow = m.borrow(cand_target, cand_model)
                        if not borrow.get("ok", True):
                            # **A model that cannot be loaded refuses
                            # readably** - it does not 404 from the
                            # appliance, and it does not fall back to a
                            # different model.
                            last = {"error": borrow.get("error") or
                                    "could not load %s on %s" % (cand_model, cand_target.id),
                                    "status": borrow.get("status") or 409,
                                    "detail": borrow.get("detail") or ""}
                            continue
                        borrowed = borrow
                    b["model"] = cand_model
                    st, payload, _ = M._request(
                        cand_target.base_url.rstrip("/") + "/embeddings",
                        cand_target.key(), method="POST", body=b, timeout=120)
                    if isinstance(payload, dict):
                        payload.setdefault("mesh_target", cand_target.id)
                        payload["mesh_route"] = {"target": cand_target.id,
                                                 "requested": want,
                                                 "served": cand_model, "how": how}
                        # the dimension is part of the contract: a RAG index breaks
                        # if the route shifts underneath it
                        dim = None
                        try:
                            dim = len(payload["data"][0]["embedding"])
                        except Exception:
                            dim = M.embed_dimension(cand_model) if hasattr(M, "embed_dimension") else None
                        if dim:
                            payload["mesh_route"]["dimension"] = dim
                    response = (st, payload)
                    break
                finally:
                    # **The claim comes back BEFORE the answer goes out.**
                    # A caller that finishes one request and starts the
                    # next must not be refused because the server has not
                    # got round to its cleanup yet.
                    if borrowed and borrowed.get("needed"):
                        try:
                            m.unborrow(cand_target, cand_model,
                                       borrowed.get("was_resident", []),
                                       borrowed.get("evicted", []))
                        except Exception:
                            pass
                    if claimed:
                        m._inflight_release(cand_target, cand_model)
            if response is not None:
                _send_inf(self, response[0], response[1])
                return
            _send_inf(self, (last or {}).get("status") or 502,
                      {"error": (last or {}).get("error") or
                       "no target serves embeddings",
                       "detail": (last or {}).get("detail") or ""})
            return

        if path in ("/v1/audio/speech", "/audio/speech"):
            b = self._body()
            want = b.get("model") or ""
            target, upstream, how = m.resolve_capability("tts", want)
            if target is None:
                _send_inf(self, 404, {"error": "no target serves text-to-speech"})
                return
            b["model"] = upstream
            # A Tiiny TTS model does not accept an OpenAI-style voice name.
            # "default" becomes a voice the model actually has.
            if M.CAP is not None:
                b["voice"] = M.CAP.resolve_voice(upstream, b.get("voice", ""))
            result, borrow = m.call_with_borrow(
                target, upstream,
                lambda: M._request(
                    target.base_url.rstrip("/") + "/audio/speech",
                    target.key(), method="POST", body=b, timeout=180))
            if result is None:
                _send_inf(self, _borrow_status(borrow),
                               borrow or {"error": "could not load the model"},
                               borrow)
                return
            st, payload, headers = result
            if isinstance(payload, (bytes, bytearray)):
                self._send_binary(st or 200, bytes(payload), "audio/wav")
                return
            if isinstance(payload, dict):
                payload.setdefault("mesh_target", target.id)
                payload["mesh_route"] = {"target": target.id, "requested": want,
                                         "served": upstream, "how": how,
                                         "borrowed": bool(borrow)}
            _send_inf(self, st, payload)
            return

        if path in ("/v1/audio/transcriptions", "/audio/transcriptions"):
            fields = self._body()
            want = fields.get("model") or ""
            target, upstream, how = m.resolve_capability("asr", want)
            if target is None:
                _send_inf(self, 404, {"error": "no target serves transcription"})
                return
            fields["model"] = upstream
            body, ctype = _multipart_rebuild(fields)
            result, borrow = m.call_with_borrow(
                target, upstream,
                lambda: _post_raw(
                    target.base_url.rstrip("/") + "/audio/transcriptions",
                    target.key(), body, ctype, timeout=180))
            if result is None:
                _send_inf(self, _borrow_status(borrow),
                               borrow or {"error": "could not load the model"},
                               borrow)
                return
            st, payload, _ = result
            if isinstance(payload, dict):
                payload.setdefault("mesh_target", target.id)
                payload["mesh_route"] = {"target": target.id, "requested": want,
                                         "served": upstream, "how": how}
            _send_inf(self, st, payload)
            return

        if path in ("/v1/images/generations", "/images/generations"):
            b = self._body()
            want = b.get("model") or ""
            target, upstream, how = m.resolve_capability("image_gen", want)
            if target is None:
                _send_inf(self, 404, {"error": "no target serves image generation"})
                return
            b["model"] = upstream
            result, borrow = m.call_with_borrow(
                target, upstream,
                lambda: M._request(
                    target.base_url.rstrip("/") + "/images/generations",
                    target.key(), method="POST", body=b, timeout=300))
            if result is None:
                _send_inf(self, _borrow_status(borrow),
                               borrow or {"error": "could not load the model"},
                               borrow)
                return
            st, payload, _ = result
            if isinstance(payload, dict):
                payload.setdefault("mesh_target", target.id)
                payload["mesh_route"] = {"target": target.id, "requested": want,
                                         "served": upstream, "how": how}
            _send_inf(self, st, payload)
            return

        if path == "/mesh/policy":
            b = self._body()
            capability = b.get("capability")
            if not capability:
                self._send(400, {"error": "capability is required"})
                return
            result = m.set_policy(capability,
                                   primary=b.get("primary", ""),
                                   secondary=b.get("secondary", ""))
            self._send(200 if result.get("ok") else 400, result)
            return

        if path == "/mesh/lifecycle":
            b = self._body()
            action = b.get("action")
            model = b.get("model")
            target = b.get("target")
            if action == "boot":
                if not target:
                    self._send(400, {"error": "target is required"})
                    return
                self._send(200, m.boot_target(target))
                return
            if not (action and model and target):
                self._send(400, {"error": "action, model and target are required"})
                return
            if action not in ("download", "start", "stop"):
                self._send(400, {"error": f"unknown action {action}"})
                return
            consent = False
            if action == "stop":
                who = self._auth() if hasattr(self, "_auth") else self._identity()
                caller_scopes = who.get("scopes", [])
                is_panel_or_master = bool(who.get("master") or "panel" in caller_scopes)
                tgt = m.by_id.get(target)
                is_strict_keep = bool(tgt and tgt.effective_keep_resident_mode == "strict"
                                      and model in tgt.keep_resident)
                if is_strict_keep and b.get("consent") and not is_panel_or_master:
                    # Agent admin cannot supply user consent!
                    self._send(403, {"ok": False, "error": "stopping a Strict keep-resident model requires user consent via panel or master credential; agent tokens cannot consent"})
                    return
                consent = bool(b.get("consent")) and is_panel_or_master
            # A direct start is an OPERATOR action: there is no request
            # afterwards to clean up after it, so it refuses a headroom
            # violation and says what would have to stop. `evict: true`
            # is the operator saying "yes, stop those".
            result = m.lifecycle(target, model, action,
                                 evict=bool(b.get("evict")),
                                 consent=consent)
            self._send(200 if result.get("ok") else 409, result)
            return

        if path in ("/mesh/reservations", "/reservations"):
            b = self._body()
            # Ownership: a verified agent key's registry identity, not
            # whatever the request claims. See _reservation_agent.
            agent = _reservation_agent(self, str(b.get("agent") or ""))
            devices = b.get("devices")
            if not devices:
                one = b.get("device")
                devices = [one] if one else []
            if isinstance(devices, str):
                devices = [devices]
            devices = [str(d).strip() for d in devices if str(d).strip()]

            # Only Tiiny boxes can be reserved. A cloud endpoint or a local
            # server is not an exclusive finite resource, and promising
            # exclusivity the mesh cannot deliver would be a lie the agent
            # then makes decisions on.
            known = {t.id for t in m.targets if t.kind == "tiiny"}
            unknown = [d for d in devices if d not in known]
            if unknown:
                self._send(400, {"error": "not a reservable Tiiny box",
                                 "unknown": unknown,
                                 "reservable": sorted(known)})
                return
            if not devices:
                self._send(400, {"error": "no device given",
                                 "reservable": sorted(known)})
                return

            try:
                ttl = int(b.get("ttl") or b.get("seconds") or 900)
            except (TypeError, ValueError):
                ttl = 900
            starts_at = _parse_starts_at(b.get("starts_at") or b.get("start"))
            reservation, error = RESV.reserve(
                devices, agent, ttl=ttl,
                purpose=str(b.get("purpose") or b.get("task") or ""),
                models=list(b.get("models") or []),
                starts_at=starts_at)
            if reservation is None:
                self._send(409, {"error": error})
                return
            self._send(201, {"reservation": reservation})
            return

        if path in ("/v1/chat/completions", "/chat/completions"):
            b = self._body()
            want = b.get("model") or ""
            # The identity is read before the request, because the
            # ledger entry is about who asked, and a request that fails
            # still cost something.
            agent = _caller_agent(self)
            hdr_local_only = (
                self.headers.get("X-Local-Only", "").strip().lower() in ("1", "true", "yes", "on")
                or self.headers.get("X-Privacy", "").strip().lower() in ("local", "local_only", "true", "1")
                or self.headers.get("Privacy", "").strip().lower() in ("local", "local_only")
            )
            if hdr_local_only and isinstance(b, dict):
                b.setdefault("local_only", True)
            # **The intent is read before the request, because whether
            # the request is a pin or a placement is a question about
            # WHO is asking.** An intent from an identity without the
            # scope is ignored, and the request is a pin.
            intent = _intent_for(self, agent, m, b)
            # **The intent is the gateway's business, not the
            # appliance's.** It is stripped before the body goes
            # upstream, so the appliance never sees a field it does not
            # understand and cannot answer.
            if intent is not None and isinstance(b, dict):
                b = {k: v for k, v in b.items()
                     if k != intent_mod.INTENT_BODY_FIELD}
            if _wants_stream(self, b):
                # **A STREAMING CLIENT GETS A STREAM.** The upstream's
                # event stream is copied across as it arrives, under
                # the content type that says so - and the buffered
                # path below is untouched for everyone else.
                _stream_chat(self, m, agent, want, b, intent=intent)
                return
            result = m.chat(want, b, timeout=300, intent=intent)
            _record_usage(m, agent, want, result)
            # **A refusal is a STATUS, not the mesh's `ok` flag.**
            #
            # The mesh's `ok` says whether it routed the request
            # cleanly; a request the upstream answered - even with an
            # error the caller needs to see - comes back with
            # `ok: False` and the upstream's status. So `not ok` is not
            # a refusal: a 200 that the mesh passed through is not a
            # refusal, and recording it as one would put a success in
            # the ledger wearing a refusal's label.
            _status = result.get("status")
            try:
                _refused = int(_status) >= 400
            except (TypeError, ValueError):
                _refused = False
            if _refused:
                _record_refusal(m, agent, want, result)
            if result.get("loading"):
                # The model is still loading on the appliance. That is not a
                # broken gateway, and a bare 502 says it is - which sends
                # the caller off to look for a fault that is not there.
                # Name the model, name the box, say when to come back.
                _retry = int(result.get("retry_after_s") or 20)
                _send_inf(self, 503, {
                    "error": result.get("error") or "the model is still loading",
                    "loading": True,
                    "model": result.get("model"),
                    "target": result.get("target"),
                    "retry_after_s": _retry,
                    "detail": result.get("detail"),
                    "mesh_route": {"requested": want,
                                   "loading_on": result.get("target"),
                                   "model": result.get("model")},
                }, headers={"Retry-After": str(_retry)})
                return
            if not result.get("ok"):
                status = result.get("status") or 502
                payload = result.get("payload")
                if payload is None:
                    payload = _openai_error(
                        result.get("error", "request failed"),
                        result.get("detail"),
                        status)
                    if result.get("retryable"):
                        # A refusal is retryable; a broken gateway is not.
                        # The difference is worth carrying, because an
                        # agent that is told "no, ask again" comes back
                        # and one that is told "502" gives up.
                        payload["retryable"] = True
                        payload["error"]["retryable"] = True
                self._send(status, payload)
                return
            self._send(result["status"], result["payload"])
            return

        if path == "/mesh/vault/subject":
            # Create a subject, or update the one with that name. Any
            # name is allowed: there is no list of known subjects and no
            # allow-list, because the operator names a subject after
            # whatever their work is about.
            client = _vault_client()
            if client is None:
                self._send(404, {"error": "no vault configured"})
                return
            b = self._body()
            name = str(b.get("subject") or b.get("name") or "").strip()
            if not name:
                self._send(400, {"error": "subject is required"})
                return
            corpora = b.get("corpora")
            if corpora is None:
                # The singular form. A dashboard that posts "corpus"
                # instead of "corpora" is not making a mistake the
                # operator has to notice: the corpus still gets
                # created, and it still gets its type.
                corpora = b.get("corpus")
            if isinstance(corpora, str):
                corpora = [corpora]
            if corpora is None:
                corpora = []
            box_id = str(b.get("box") or "").strip()
            try:
                expiry = int(b.get("expiry_days") or 90)
            except (TypeError, ValueError):
                expiry = 90
            try:
                spec = client.create_subject(
                    name, box=box_id, corpora=corpora,
                    expiry_days=expiry, config_path=CONFIG)
            except vault.VaultError as exc:
                self._send(400, {"error": str(exc)})
                return
            self._send(200, {"ok": True, "subject": spec.as_dict(),
                              "subjects": [s.as_dict() for s in client.subjects()]})
            return

        if path == "/mesh/vault/evict":
            # Evict a corpus: the vectors AND the documents. This is how
            # a user changes what a vault is for.
            client = _vault_client()
            if client is None:
                self._send(404, {"error": "no vault configured"})
                return
            b = self._body()
            corpus = str(b.get("corpus") or "").strip()
            box_id = str(b.get("box") or "").strip()
            token = str(b.get("token") or "").strip()
            if not corpus:
                self._send(400, {"error": "corpus is required"})
                return
            if not token:
                self._send(400, {"error": "token is required: take it from "
                                         "the eviction preview"})
                return
            if not b.get("confirm"):
                self._send(400, {"error": "confirm is required: eviction "
                                         "removes documents and their "
                                         "vectors"})
                return
            if not box_id:
                box = client.box_for_corpus(corpus)
                box_id = box.id if box else ""
            if not box_id:
                self._send(404, {"error": "no Tiiny box with a vault is configured"})
                return
            # Eviction writes to a box that is somebody's workspace, so
            # it needs the box to be free, the same way a refresh does.
            conflict = _vault_reservation_conflict(box_id, m.agent)
            if conflict:
                self._send(409, conflict)
                return
            try:
                result = vault.vault_sources.evict_apply(
                    box_id, corpus, token,
                    include_observed=bool(b.get("include_observed")),
                    registry=client.registry(),
                    path=vault.vault_sources.registry_path(),
                    allow_live=True)
            except Exception as exc:  # noqa: BLE001
                self._send(409, {"error": str(exc)})
                return
            self._send(200, result)
            return

        if path == "/mesh/vault/catalog":
            # Make the catalogue real: write a registry record for every
            # source the appliance holds that the registry does not
            # already know.
            #
            # Every record it writes is observed and unmanaged. This
            # route cannot delete anything, cannot evict anything, and
            # cannot claim anything - it describes, and describing is
            # not taking custody.
            client = _vault_client()
            if client is None:
                self._send(404, {"error": "no vault configured"})
                return
            b = self._body()
            box_id = str(b.get("box") or "").strip()
            corpus = str(b.get("corpus") or "").strip()
            subject = str(b.get("subject") or "").strip()
            box = _resolve_box(client, box_id)
            if box is None:
                self._send(404, {"error": "no Tiiny box with a vault is configured"})
                return
            only = b.get("only") or []
            if isinstance(only, str):
                only = [only]
            try:
                result = _catalog_write(client, box, corpus=corpus,
                                         subject=subject, only=only)
            except Exception as exc:  # noqa: BLE001
                self._send(502, {"error": str(exc)})
                return
            self._send(200, result)
            return

        if path == "/mesh/vault/adopt":
            # Adopt a corpus candidate: name the corpus it belongs to,
            # categorise it, and CLAIM it (D6).
            #
            # This is the only action in the catalogue flow that changes
            # custody, and it is explicit - the operator saw the
            # candidate and chose it.
            client = _vault_client()
            if client is None:
                self._send(404, {"error": "no vault configured"})
                return
            b = self._body()
            source_id = str(b.get("source_id") or "").strip()
            if not source_id:
                self._send(400, {"error": "source_id is required"})
                return
            corpus = str(b.get("corpus") or "").strip()
            subject = str(b.get("subject") or "").strip()
            who = str(b.get("who") or "").strip()
            registry = client.registry()
            # One write, three effects. Naming the corpus is part of
            # adopting it: a candidate adopted without a corpus would be
            # managed but homeless, and a managed source with nowhere
            # to live is a source the mesh cannot evict by corpus.
            ok, reason = vault.vault_sources.adopt_source(
                source_id, corpus=corpus, subject=subject, who=who,
                registry=registry,
                path=vault.vault_sources.registry_path(), allow_live=True)
            if not ok:
                self._send(404, {"error": reason})
                return
            record = vault.vault_sources.find_by_source_id(source_id, registry)
            self._send(200, {"ok": True, "source_id": source_id,
                             "corpus": (record or {}).get("corpus", ""),
                             "managed": True})
            return

        if path == "/mesh/vault/release":
            # Give up custody of a source. It stays in the registry and
            # it stays catalogued, but the mesh will not remove it.
            client = _vault_client()
            if client is None:
                self._send(404, {"error": "no vault configured"})
                return
            b = self._body()
            source_id = str(b.get("source_id") or "").strip()
            if not source_id:
                self._send(400, {"error": "source_id is required"})
                return
            registry = client.registry()
            ok, reason = vault.vault_sources.release_source(
                source_id, registry=registry,
                path=vault.vault_sources.registry_path(), allow_live=True)
            if not ok:
                self._send(404, {"error": reason})
                return
            self._send(200, {"ok": True, "source_id": source_id,
                             "managed": False})
            return

        if path == "/mesh/vault/load":
            # Start a load job. The job runs in the BACKGROUND: a
            # 600-file corpus takes about 46 minutes, and a browser
            # request cannot hold that open.
            client = _vault_client()
            if client is None:
                self._send(404, {"error": "no vault configured"})
                return
            b = self._body()
            bundle = str(b.get("bundle") or "").strip()
            subject = str(b.get("subject") or "").strip()
            corpus = str(b.get("corpus") or "").strip()
            box_id = str(b.get("box") or "").strip()
            data_type = str(b.get("data_type") or b.get("type") or "").strip()
            # The route is the mesh's own choice by default: the mesh
            # owns the chunk shape. A caller may still ask for the
            # legacy upload route for a corpus that must stay a file
            # source on the appliance.
            route = str(b.get("route") or "").strip()
            if route and route not in LOAD_ROUTES:
                self._send(400, {
                    "error": f"unknown load route: {route}",
                    "routes": list(LOAD_ROUTES),
                })
                return
            if not bundle:
                self._send(400, {"error": "bundle is required"})
                return
            if not subject:
                self._send(400, {"error": "subject is required"})
                return
            if not corpus:
                corpus = subject
            # The corpus name is the operator's, verbatim. It is not
            # checked against a list, because there is no list: a
            # corpus is named after whatever the operator's work is
            # about, and the mesh has no opinion about what that is.
            try:
                corpus = vault.vault_sources.normalize_corpus_name(corpus)
            except ValueError as exc:
                self._send(400, {"error": str(exc)})
                return
            if data_type and data_type not in vault.DATA_TYPES:
                self._send(400, {
                    "error": f"unknown data type: {data_type}",
                    "types": list(vault.DATA_TYPES),
                })
                return
            # Resolve the box ONCE. The job then carries the appliance
            # that was actually chosen, and every record it writes says
            # which appliance holds it. A record that carries what the
            # caller typed cannot answer that question.
            #
            # A "box" that is neither a configured box nor a known
            # corpus is refused rather than quietly answered with the
            # default box. Silently loading onto the wrong appliance is
            # the one outcome worse than an error.
            if box_id and client.box_by_id(box_id) is None \
                    and client.box_for_corpus(box_id) is None:
                self._send(400, {
                    "error": f"no box or corpus named {box_id}",
                    "boxes": [b.id for b in client.boxes()],
                })
                return
            box = _resolve_box(client, box_id, corpus=corpus)
            if box is None:
                self._send(404, {"error": "no Tiiny box with a vault is configured"})
                return
            resolved_box = box.id
            try:
                runner = _load_runner(client, resolved_box)
            except Exception as exc:  # noqa: BLE001
                self._send(503, {"error": str(exc)})
                return
            try:
                job = runner.start(subject, corpus, bundle,
                                   box_id=resolved_box,
                                   data_type=data_type,
                                   corpus_key=vault.corpus_key(corpus),
                                   route=route)
            except Exception as exc:  # noqa: BLE001
                self._send(400, {"error": str(exc)})
                return
            self._send(202, job)
            return

        if path == "/mesh/vault/unload/start":
            # Start an unload job. The operation runs in the background
            # (a 600-file unload can take minutes). The operator gets a
            # 202 with a job id, polls the job route for progress, and
            # can cancel or resume if interrupted.
            client = _vault_client()
            if client is None:
                self._send(404, {"error": "no vault configured"})
                return
            b = self._body()
            box_id = str(b.get("box") or "").strip()
            corpus = str(b.get("corpus") or "").strip()
            token = str(b.get("token") or "").strip()
            requester = m.agent if hasattr(m, "agent") and m.agent else ""
            if not corpus:
                self._send(400, {"error": "corpus is required"})
                return
            if not token:
                self._send(400, {"error": "token is required: take it from "
                                         "the unload preview"})
                return
            if not b.get("confirm"):
                self._send(400, {"error": "confirm is required: unload "
                                         "removes documents and their vectors"})
                return
            if not box_id:
                box = client.box_for_corpus(corpus)
                box_id = box.id if box else ""
            if not box_id:
                self._send(404, {"error": "no Tiiny box with a vault is configured"})
                return
            # The unload writes to a box that is somebody's workspace,
            # so it needs the box to be free — the same way a refresh
            # and an eviction do.
            box = client.box_by_id(box_id)
            if box is None:
                box = client.box_for_corpus(corpus)
            box_id = box.id if box else box_id
            if not box_id:
                self._send(404, {"error": "no Tiiny box with a vault is configured"})
                return
            conflict = _vault_reservation_conflict(box_id, requester)
            if conflict:
                self._send(409, conflict)
                return
            # Build the UnloadRunner for this box. We need functions
            # that query the box for catalog count and free space.
            try:
                from . import vault_unload as U
                from . import vault_catalog
                reg = client.registry()
                subjects = {}
                for sub in (client.subjects() or []):
                    s = sub.as_dict() if hasattr(sub, "as_dict") else sub
                    subjects[s.get("name", "")] = s
                state_path = _unload_state_path(box_id)
                box_cfg = box.cli_config or client.cli_config
                # Functions for the runner. The deleter calls the
                # appliance's source delete endpoint; the catalog
                # function returns the source count; the free function
                # returns free bytes from the health endpoint.
                deleter = lambda sid: _unload_delete_source(box, box_cfg, sid)
                catalog_fn = lambda: vault_catalog.fetch_sources(
                    f"http://{box.host}",
                    vault.auth_key(box_cfg), timeout=30) or []
                free_fn = lambda: _get_free_bytes(box, box_cfg)
                runner = U.UnloadRunner(
                    deleter=deleter,
                    catalog_fn=catalog_fn,
                    free_fn=free_fn,
                    state_path=state_path,
                    registry=reg, subjects=subjects,
                    registry_path=vault.vault_sources.registry_path(),
                    allow_live=True,
                )
                _UNLOAD_RUNNERS[box_id] = runner
            except Exception as exc:  # noqa: BLE001
                self._send(503, {"error": str(exc)})
                return
            try:
                job = runner.start(
                    box_id, corpus, token, requester=requester,
                    include_observed=bool(b.get("include_observed")),
                    claim_by=requester,
                )
            except U.UnloadRefused as exc:
                self._send(409, {"error": str(exc)})
                return
            except Exception as exc:  # noqa: BLE001
                self._send(400, {"error": str(exc)})
                return
            self._send(202, job)
            return

        if path.startswith("/mesh/vault/unload/job/"):
            # Progress of a specific unload job.
            job_id = path.rsplit("/", 1)[-1]
            job = None
            for runner in list(_UNLOAD_RUNNERS.values()):
                try:
                    job = runner.job(job_id)
                    if job is not None:
                        break
                except Exception:
                    pass
            if job is None:
                self._send(404, {"error": f"no unload job {job_id}"})
                return
            self._send(200, job)
            return

        if path.startswith("/mesh/vault/unload/cancel/"):
            # Cancel a running job. Cancellation stops new submissions;
            # in-flight deletes are reported as in-flight, not pretended
            # away.
            job_id = path.rsplit("/", 1)[-1]
            from . import vault_unload as U
            for runner in list(_UNLOAD_RUNNERS.values()):
                try:
                    cancelled = runner.cancel(job_id)
                    if cancelled:
                        job = runner.job(job_id)
                        self._send(200, job)
                        return
                except Exception:
                    pass
            self._send(404, {"error": f"cannot cancel job {job_id}"})
            return

        if path.startswith("/mesh/vault/unload/resume/"):
            # Resume an interrupted job. Only ids with no recorded
            # outcome are attempted, and only after the reservation
            # gate is re-checked.
            job_id = path.rsplit("/", 1)[-1]
            from . import vault_unload as U
            for runner in list(_UNLOAD_RUNNERS.values()):
                try:
                    done = runner.resume(job_id, synchronous=True)
                    self._send(200, done)
                    return
                except U.UnloadRefused as exc:
                    self._send(409, {"error": str(exc)})
                    return
                except Exception:
                    pass
            self._send(404, {"error": f"no unload job {job_id} to resume"})
            return

        self._send(404, {"error": "not found", "path": path})

    def do_DELETE(self):
        path = _norm_path(self.path)
        force = "force=1" in (self.path.split("?", 1)[1] if "?" in self.path else "")
        required = _required_delete_scope(path, force)
        if not self._authorised(required):
            self._drain_body()
            if (path in _PANEL_SCOPE_PATHS or path == "/manifest/overrides") and self._identity().get("ok"):
                self._send(403, {"error": "forbidden"})
            else:
                self._send(401, {"error": "unauthorised"})
            return
        m = _load_mesh()
        if path in ("/ui/background", "/mesh/background"):
            self._send(200, m.clear_background())
            return
        if path in ("/mesh/manifest/overrides", "/manifest/overrides"):
            manifest_overrides_mod.clear()
            self._send(200, {"ok": True, "action": "clear", "overrides": {}})
            return
        if path.startswith("/mesh/reservations/") or path.startswith("/reservations/"):
            rid = path.rsplit("/", 1)[-1]
            agent = _reservation_agent(self)
            ok, message = RESV.release(rid, agent, force=force)
            self._send(200 if ok else 409, {"ok": ok, "message": message})
            return
        self._send(404, {"error": "not found", "path": path})


#: The unload runner cache: one per box, built on first unload request.
#: The runner holds the deleter, catalog, and free-space functions
#: for that appliance, and persists its job state to disk.
_UNLOAD_RUNNERS: dict = {}


def _unload_state_path(box_id: str) -> str:
    """Persist unload jobs so a gateway restart does not lose them.

    The path is under the mesh config directory so it survives a
    restart but is local to the appliance: different boxes get their
    own state file, and a reload of a different box does not see the
    other box's jobs.
    """
    import os
    return os.path.join(config_paths.path("mesh"), "unload_jobs.json")


def _unload_delete_source(box, box_cfg, source_id: str):
    """Delete one source on the appliance.

    The deleter calls the appliance's source delete endpoint, raising
    DeleteTimeout if the appliance does not answer in time. The error
    is caught by the runner and treated as queued-or-done: never
    retried, because resubmitting is how orphaned backlogs are born.
    """
    from . import vault_catalog
    base_url = f"http://{box.host}"
    key = vault.auth_key(box_cfg)
    vault_catalog.delete_source(base_url, key, source_id, timeout=30)


def _get_free_bytes(box, box_cfg) -> int | None:
    """Free bytes from the appliance, or None if the health check fails."""
    try:
        from . import vault_catalog
        base_url = f"http://{box.host}"
        key = vault.auth_key(box_cfg)
        health = vault_catalog.fetch_health(base_url, key, timeout=30)
        return (health.get("disks") or {}).get("free")
    except Exception:
        return None


def _restore_worker():
    """Re-load the models the appliances should keep resident.

    A Tiiny unloads everything on reboot. The gateway starts at login and
    the boxes may still be coming up, so this waits, retries, and then
    loads what is missing. It runs in a thread so the gateway serves
    immediately rather than blocking on a sleeping appliance.
    """
    for attempt in range(6):
        try:
            m = _load_mesh()
            wanted = [t for t in m.targets if getattr(t, "keep_resident", None)]
            if not wanted:
                return
            results = m.restore()
            pending = [r for r in results if r.get("action") == "start" and not r.get("ok")]
            if not pending:
                for r in results:
                    sys.stderr.write(
                        f"[restore] {r['target']} {r['model']}: {r['action']}\n")
                for r in results:
                    if r.get("action") == "start":
                        status = m.wait_resident(r["target"], r["model"], wait_s=120)
                        sys.stderr.write(
                            f"[restore] {r['target']} {r['model']} -> {status}\n")
                return
            sys.stderr.write(
                f"[restore] attempt {attempt + 1}: {len(pending)} target(s) not up yet\n")
        except Exception as e:
            sys.stderr.write(f"[restore] attempt {attempt + 1} failed: {e}\n")
        time.sleep(20)

def _credits_worker():
    """Background refresh of OpenRouter credits.

    Every five minutes, not every day: a balance that is a day old is
    the same as no balance at all.
    """
    from . import openrouter
    while True:
        try:
            res = openrouter.credits(force=True)
            if res.get("ok"):
                sys.stderr.write(f"[credits] refreshed OpenRouter credits ({res.get('scope')})\n")
        except Exception as e:
            sys.stderr.write(f"[credits] refresh failed: {e}\n")
        time.sleep(300)

def _minimax_quota_worker():
    """Background periodic monitor of MiniMax Token Plan quota."""
    from . import minimax_quota
    while True:
        try:
            q = minimax_quota.quota(force=True)
            if q.get("ok"):
                if q.get("is_exhausted"):
                    sys.stderr.write(
                        "[quota:minimax] quota exhausted (recommend switching fallback to OpenRouter or None; will not auto-switch)\n")
                else:
                    sys.stderr.write(
                        f"[quota:minimax] healthy (weekly: {q.get('weekly_remaining_percent')}%, "
                        f"5h: {q.get('interval_remaining_percent')}%)\n")
        except Exception as e:
            sys.stderr.write(f"[quota:minimax] poll error: {e}\n")
        time.sleep(300)

def _tls_enabled() -> bool:
    """Is TLS configured for this gateway?

    A certificate and key, or an explicit instruction to use them. The
    decision is made ONCE at start-up, because a gateway that can
    change its mind about TLS between requests is a gateway whose
    security depends on when you asked.
    """
    cert = config_paths.env("TIINY_MESH_TLS_CERT", "").strip()
    keyfile = config_paths.env("TIINY_MESH_TLS_KEY", "").strip()
    explicit = config_paths.env("TIINY_MESH_TLS", "").strip().lower() in ("1", "true", "yes", "on")
    if explicit and cert and keyfile:
        return True
    if cert and keyfile:
        return True
    return False


def main():
    if not os.path.exists(CONFIG):
        sys.stderr.write(f"no mesh config at {CONFIG}\n")
        return 2
    key = _key()
    m = _load_mesh()
    # The port may already be taken - a second gateway is a common
    # mistake and a traceback does not say so.
    # The listen socket must use BIND_HOST. It used to hardcode
    # "127.0.0.1" while BIND_HOST was computed and used only for the
    # AUTH decisions - so the LAN bind was dead code behind a loopback
    # socket: the gateway computed EXPOSED, then listened on loopback
    # anyway. A computed value that nothing binds to is a value that
    # does nothing.
    #
    # TLS is decided here, once, and never silently: if TLS is
    # configured and cannot be loaded, the gateway REFUSES TO START
    # rather than falling back to plaintext. A gateway that downgrades
    # quietly is worse than one that will not start.
    tls_enabled = _tls_enabled()
    # The decision, and it is ONE variable.
    #
    # A gateway bound to the network with no certificate REFUSES TO
    # START by default. That is the rule the product ends on: a
    # gateway on a network should not serve plaintext without being
    # told to. Refusal protects every install that has not set the
    # opt-in, including the one that predates this rule.
    #
    # TIINY_MESH_ALLOW_PLAINTEXT_LAN=1 is the explicit opt-in that
    # starts it anyway, with a loud warning on every start. It exists
    # because a browser cannot verify a fingerprint, so a certificate
    # on this bind protects against passive sniffing of the key - a
    # real threat - but not against an operator who clicks through a
    # browser warning. The opt-in names that trade-off; it does not
    # pretend TLS would be useless here.
    #
    # TIINY_MESH_REQUIRE_TLS_LAN is recognised and is now a no-op:
    # refusal is already the default, so the variable cannot weaken
    # anything by being unset. Kept for anyone who already set it.
    #
    # What is NOT a choice: TLS configured but broken must never fall
    # back to plaintext. That is handled below and it is settled.
    allow_plaintext = config_paths.env("TIINY_MESH_ALLOW_PLAINTEXT_LAN", "").strip() in ("1", "true", "yes")
    if EXPOSED and not tls_enabled and not allow_plaintext:
        sys.stderr.write(
            "[tls] refusing to start: this gateway is bound to the network "
            "(%s) and no certificate is configured.\n"
            "  Configure a certificate (see tls_pinning.py), or set "
            "TIINY_MESH_ALLOW_PLAINTEXT_LAN=1 to start anyway with a "
            "warning.\n" % BIND_HOST)
        return 1
    if tls_enabled:
        try:
            from . import tls_pinning
            # The certificate and key are read HERE, in main(), because
            # they are what main() hands to the server. Reading them
            # inside _tls_enabled() and then using them out here was a
            # NameError, and the broad except reported it as "cannot
            # load the certificate" - so a perfectly good certificate
            # was refused for the same reason as a broken one.
            tls_cert = config_paths.env("TIINY_MESH_TLS_CERT", "").strip()
            tls_key = config_paths.env("TIINY_MESH_TLS_KEY", "").strip()
            if not tls_cert or not tls_key:
                raise RuntimeError(
                    "TLS is on but the certificate or the key is missing: "
                    "TIINY_MESH_TLS_CERT=%s TIINY_MESH_TLS_KEY=%s"
                    % ("set" if tls_cert else "unset",
                       "set" if tls_key else "unset"))
            ctx = tls_pinning.make_server_context(tls_cert, tls_key)
        except Exception as exc:  # noqa: BLE001
            # TLS is configured and cannot be loaded: refuse to start.
            # Plaintext is not the fallback.
            sys.stderr.write(
                "[tls] cannot load the certificate: %s: %s\n"
                % (type(exc).__name__, exc))
            sys.stderr.write("[tls] refusing to start rather than serving plaintext.\n")
            return 1
        _TLSServer.tls_context = ctx
        # The CERTIFICATE's fingerprint, not the mesh key's. The key is
        # this install's secret and must never be printed anywhere a
        # reader might photograph it; the certificate's fingerprint is
        # public by design - it is how a client proves it is talking to
        # the gateway it meant to, and how a person checks by hand.
        try:
            _fp = tls_pinning.compute_fingerprint_hex(tls_cert)
        except Exception as exc:  # noqa: BLE001
            _fp = "(unreadable: %s)" % exc
        sys.stderr.write(
            "  certificate fingerprint (SHA-256): %s\n"
            "    pin this in a client to prove you are talking to THIS "
            "gateway, or check it by hand:\n"
            "      openssl x509 -in %s -noout -fingerprint -sha256\n"
            % (_fp, tls_cert))
    try:
        srv = _TLSServer((BIND_HOST, PORT), Handler)
    except OSError as e:
        if e.errno == 48:
            sys.stderr.write(
                f"port {PORT} is already in use - is a gateway already running?\n"
                f"  TIINY_MESH_PORT=<other> picks a different one\n")
            return 1
        raise
    if EXPOSED and not tls_enabled:
        # Pax's wording, verbatim: it names the real threat (passive
        # sniffing of the key) instead of claiming TLS would not help.
        sys.stderr.write(
            "[tls] WARNING: serving PLAINTEXT on the network (%s). "
            "Anyone on this network can read the key and the panel data "
            "in transit. A certificate would encrypt this; a browser "
            "cannot use fingerprint pinning, so it would rely on the "
            "operator accepting the certificate.\n" % BIND_HOST)
    elif tls_enabled:
        sys.stderr.write("[tls] certificate configured; TLS wrapping is wired.\n")
    scheme = "https" if tls_enabled else "http"
    sys.stderr.write(f"Uncommon Agency gateway on {scheme}://{BIND_HOST}:{PORT}\n")
    sys.stderr.write(f"  targets: {len(m.targets)}   chat-routable models: {len(m.available())}\n")
    sys.stderr.write(f"  key fingerprint: {_fingerprint(key)}   (in {KEY_FILE})\n")
    sys.stderr.write("  point an app at this URL with that key.\n")

    if EXPOSED:
        # The mDNS advertisement. It is DISCOVERY - it says where the
        # panel is; the key still decides who may use it.
        #
        # It was lost once: a publish regenerated this startup block and
        # dropped the call while keeping the function. The LAN name kept
        # working only because seven orphaned dns-sd processes from an
        # earlier day were still advertising - so the panel's URL would
        # have stopped resolving at the next reboot, with nothing in the
        # logs to say why.
        #
        # Gated on EXPOSED on purpose: the loopback gateway must not
        # advertise under the same name as the LAN one, or the name
        # would resolve to two ports and a browser would pick one at
        # random.
        _install_shutdown_handlers()
        _advertise_mdns(tls_enabled)

    # The auto-loader is opt-out. During a delegated coding run the
    # manager decides what stays resident, and a loader that puts the
    # appliances back to their default models will evict the specialist
    # mid-batch. Set "auto_restore": false in the config to switch it off;
    # the default is unchanged for every other use.
    auto_restore = m.raw.get("auto_restore", True)
    restore_targets = [t.id for t in m.targets if getattr(t, "keep_resident", None)]
    if not auto_restore:
        restore_targets = []
        sys.stderr.write("[restore] disabled by config (auto_restore=false)\n")
    if restore_targets:
        sys.stderr.write(f"  restoring resident models on: {', '.join(restore_targets)}\n")
        threading.Thread(target=_restore_worker, daemon=True).start()

    threading.Thread(target=_credits_worker, daemon=True).start()
    threading.Thread(target=_minimax_quota_worker, daemon=True).start()
    # The activity sampler: polls each appliance's NPU telemetry on a
    # timer so the panel can show whether a box is working right now.
    # A failure here must never take the gateway down, so it lives in
    # its own thread and swallows its own errors.
    threading.Thread(target=ACTIVITY.run_forever, daemon=True).start()

    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        # Stop the advertiser this gateway started. See _ADVERTISER:
        # a restart that leaves it behind is a restart that adds another
        # process claiming to be the panel.
        _stop_advertiser()
    return 0

if __name__ == "__main__":
    sys.exit(main())
