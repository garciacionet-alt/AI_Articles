---
name: uncommon-agency
description: Use an Uncommon Agency gateway from any agent — check health, targets, catalogue, policy and availability, reserve a Tiiny device, route an explicit chat model, release it, and check ledger attribution. Use for inference through Uncommon Agency or a local AI device it manages.
version: 0.1.1
license: MIT
---

# Uncommon Agency

This is the **generic agent skill** for an Uncommon Agency gateway — not the same-named
command-line program or package the operator uses to run it and issue keys. It assumes a gateway
already exists and the operator issued this agent its own scoped key. Behaviour was checked against
gateway source during development; the live catalogue, policy, and errors are the authority for the
installation in front of you. If they contradict this skill, stop and report the mismatch. Do not
invent endpoints or fields.

## When to use it
Use it to discover targets and models, reserve a Tiiny device, send an OpenAI-compatible chat
completion, or show where a request ran and which agent it was attributed to. Installing,
configuring, upgrading, model downloads/removal, and other agents' keys or reservations are operator
actions unless the operator explicitly authorises them for this task.

- **Plain inference:** one short completion on a resident model often needs no reservation, but
  still check targets, catalogue, chat policy, and availability first — otherwise the common failure
  is a reserved-device `502` you could have seen coming.
- **Managed work:** sustained, multi-request, scheduled, or device-sensitive Tiiny work reserves one
  device first, holds it for the job, and releases it in a `finally` path.
- A model appearing in a list never proves it can run now.

## Hard rules
1. **Gateway only.** Never call a managed device directly, even if a response reveals an address.
   Never record, report, or use a device address learned from any response; redact bodies first.
2. **You never choose a fallback.** If the chosen target or model is unavailable, stop and report,
   or use an alternative the task already allows. Never reroute because a device is busy, reserved,
   or down, and never use a possibly paid/off-box target without explicit consent (rule 3).
3. **Default-deny non-Tiiny targets.** `target_kind: "tiiny"` rows are local appliances. The wire
   has no local/paid field, and local servers and cloud providers can share a kind such as
   `"openai"`, so never guess from kind or name: every non-Tiiny target is possibly paid/off-box
   unless the operator or task names that exact target as local or consents to that exact target.
4. **The gateway itself can fall back — check before sending.** This is not a no-fallback guarantee:
   on an upstream HTTP `429` the gateway re-sends an **unqualified** request (a bare model id, a
   capability, or the default) to `policy.chat.secondary` if one is configured, with no per-request
   consent check. An **exact pin** — the checked catalogue `mesh_id`, `"<target>/<model_id>"` — is
   different: **gateway 0.10.24 or later** refuses a pinned `429` with that same `429`, and does
   not call the secondary and does not move the request to another box. Before every chat request
   read `GET /mesh/policy` **and** `GET /mesh/health`.
   **Proceed with a configured secondary only when ALL of these hold:** the gateway version is
   0.10.24 or later (a version you cannot read or parse **fails closed**), the request model is the
   exact checked `mesh_id` you took from the catalogue, and you verify `mesh_route` afterwards —
   the intended target and model, and **no `failover_from`**. **Never send a bare model id.**
   On an older gateway, or for any unqualified request, proceed only if `policy.chat.secondary` is
   empty or consent covers that exact secondary as a checked catalogue `mesh_id`; refuse a bare
   target or a bare model secondary, which is not pinned to one target. For local-only or sensitive
   work also get operator confirmation that no secondary is configured and none will be added
   during the job, because policy can change between your read and the request.
   `mesh_route.failover_from` / `failover_reason` appear only after a successful failover; if the
   secondary fails, the prompt was still sent — which is why unqualified requests stay gated.
   So the two cases differ: a **pinned** `429` means the target was rate-limited and you should
   choose another target or wait; an **unpinned** `429` may mean your prompt already reached the
   secondary.

   **A placement request is a third thing, and it needs a scope you may not have.** A caller can
   send a versioned intent alongside the request — a job CLASS and a set of candidate
   box-and-model pairs — saying "this is a guess, place it on whichever of these can serve it".
   The gateway honours that only from a credential holding the `schedule` scope; from any other
   credential the intent is ignored and the request is treated as the hard pin it appears to be,
   and the ignoring is logged. **A pinned request and a placement request are both answers to
   "where should this run?", and they are not the same answer** — so if you are getting a `409`
   from a busy box and you did not name that box, you are in the second case and your key does not
   carry the scope that would move you. Report that; do not work around it by naming a box.
   **A candidate may name a cloud target.** The set says where the work may run, and you are the
   one who knows whether the operator has paid for a cloud model — so `{"target": "openrouter",
   "model": "..."}` is a legal candidate, first or last. First makes it the primary; last makes it
   the fallback you chose for when the local boxes are busy. The gateway walks the list in order
   and **does not reach for a provider the set does not name** — so a placement request never
   falls to `policy.chat.secondary` on its own. Naming a cloud candidate is how you consent to
   one, and it is the only way.
   **Where the set comes from: `GET /mesh/manifest`.** The gateway ships a dated, versioned
   curation of which models serve which class of work — `research`, `index`, `code`, `browser`,
   `draft`, `general`, `vision`, plus descriptive capability categories for the full downloadable catalogue (never chat intent sets) — and resolves it against the live estate, so each candidate carries that
   target's actual state. Ask for one class with `?category=code`, or ask for the set alone with
   `?category=code&intent=1`, which returns a wrapper whose `candidates` is the `[{"target","model"}, …]` list this
   request needs. **Do not carry your own table of models and job classes** — the manifest is the
   shared knowledge, and it is resolved against the devices as they are now rather than as they
   were when the table was written. Two things it will not do for you: it never guesses a live
   model into a class (an unclaimed model comes back `uncategorized`), and it never overrides a
   device (a model the box cannot run is not a candidate there).
5. **No lifecycle surprises.** Do not download, start, stop, or remove models, change gateway
   settings, or force-release a reservation without explicit operator authorisation. Chat to a
   downloaded non-resident Tiiny model can make the gateway load then unload it; prefer resident,
   and get task approval before deliberately causing that churn.
6. **Your identity and secrets only.** Use your scoped key; never borrow a master, device, or other
   agent's key, claim another identity, print/log/commit the key, or put it in a URL.
7. **Release what you hold, report evidence.** Bounded TTL, release on every path the runtime
   permits, and record route evidence and cleanup — not intention.

## Configuration and authentication

Default root `http://127.0.0.1:8767`. `TIINY_MESH_URL` may be the root or end in `/v1`;
`TIINY_MESH_KEY` holds your issued key. `AGENT_COMMONS_URL` / `AGENT_COMMONS_KEY` are recognised
aliases and win if both forms are set; URL and key resolve independently, so confirm a mixed pair
belongs together. There are no `UNCOMMON_AGENCY_*` variables — do not invent them. Empty values
count as unset in the snippets.

Normalise before use: strip surrounding whitespace and trailing slashes, remove one trailing `/v1`
(any case), and reject non-HTTP(S) schemes, credential-bearing URLs, queries, and fragments. Then
append full paths such as `/mesh/health` and `/v1/chat/completions`.

Send `Authorization: Bearer <issued-key>` on every request; no query key, cookie, or alternative
header, and no identity header (a verified issued key determines identity). Scopes are independent:
`read`, `route`, `reserve`, `admin` (operator-grade; a normal agent should not need it). Managed
work needs `read` + `route` + `reserve`. On loopback some reads are public; **beyond loopback every
GET needs `read`** (model lists also accept `route`), so a route-only key gets `401` even on health.

A remote/LAN gateway should be an operator-given `https://` URL. **Never disable TLS verification**
to make a self-signed certificate work. Stop and ask the operator for a supported trust path: a
certificate/CA your client can verify, or fingerprint pinning against the certificate SHA-256
fingerprint the gateway prints at startup. The snippets use default verification and fail closed.
Plaintext beyond loopback exposes key and prompts; use it only if the operator explicitly directs it.

Only the operator issues keys:
`uncommon-agency agent issue <name> --scope route --scope read --scope reserve`
(`--scope` repeatable, at least one required, key shown once into the secret environment). If no key
or scope is configured, stop and ask; never search the filesystem for somebody else's key.

## Discovery: health is only the first check
Canonical reads, always with the Bearer key. Scope: `public*` = public on loopback, `read` beyond.

| Request | Scope | What it proves |
|---|---|---|
| `GET /mesh/health` | public* | Gateway answered: `ok`, `targets`, `models`, `version`. |
| `GET /mesh/targets` | public* | Per-target `id`, `kind`, `health` (`up`/`down`), probe detail. |
| `GET /mesh/activity` | public* | `idle`/`busy`/`offline`/`unknown`, utilisation, `active_requests`. |
| `GET /mesh/catalogue` | public* | Models grouped by target, with status/capabilities/`routable`/`runnable`. |
| `GET /mesh/manifest` | public* | Our curated model manifest, resolved against the live estate: job classes and their ordered candidates. |
| `GET /mesh/manifest?category=code` | public* | One class: its candidates with each target's actual state, plus `intent_candidates` in the intent contract's own shape. |
| `GET /mesh/manifest?category=code&intent=1` | public* | Wrapper carrying `version`, `category`, and `candidates` list (`[{"target","model"}, …]`) ready to unwrap and send in placement intent. |
| `GET /mesh/policy` | public* | `{policy, resolved, capabilities}`; check `policy.chat.secondary`. |
| `GET /mesh/availability` | `read` | Tiiny reservation/busy state plus your `agent` identity. |
| `GET /mesh/reservations` | `read` | Live reservations and controller locks, plus `agent`. |
| `GET /mesh/ledger?days=7` | `read` | Aggregate attribution (below). |
| `GET /v1/models` | `read`/`route` | OpenAI-style chat-routable list; strips `runnable`. |

- `ok: true` does **not** mean any target is up. Health `version` is a stamp re-read per request, so
  alone it does not prove the loaded code; record it, decide from observed fields.
- A down target has empty catalogue `models` and no per-target error; a Tiiny store failure can fall
  back to a resident-only list, so a short catalogue is not proof models were removed. Cross-check
  `/mesh/targets`.
- Catalogue and health can be slow: targets are probed sequentially with long upstream timeouts, and
  one hanging target can take well over 30 seconds. Use a generous read timeout (snippets: 300s). A
  client timeout on a read is not proof the gateway is dead; connection refused on health is much
  stronger evidence. Healthy gateway plus `health: "down"`, `state: "offline"`, or empty models
  points to the target. Keep those diagnoses separate.

## Choosing a model
Catalogue rows include `target`, `model_id`, `mesh_id` (`"<target>/<model_id>"`), `target_kind`,
`status` (`running`, `downloaded`, `not_downloaded`, `available`, …), `capabilities`, `type`,
`context_window`, `routable`, and `runnable` (some fields vary by kind). Copy `mesh_id` whole;
`model_id` can contain slashes. Check `context_window` when sizing a prompt; do not assume it.

`capabilities` is a list of canonical names such as `chat`, `vision`, `embedding`, `asr`, `tts`,
`image_gen`, `ocr`, `rerank`. **Chat requires `"chat"` in `capabilities`.** `routable` means chat
*or* vision in a routable status, so a vision/OCR-only row can be routable and still wrong for chat.

`runnable` is tri-state: `true` = `running` now (running wins, though a declared-unsupported model
can still be refused); `null` = `downloaded`/`pending`/`loading`/`available` and not declared
unsupported — it may run, unproven, and non-Tiiny `available` rows are `null` too; `false` =
declared unsupported, a start failure seen in that request, or another status such as
`not_downloaded`. Over HTTP the failed-start set is fresh per request, so downloaded + `false` is in
practice declared unsupported — but `false` carries no machine-readable reason, so report it simply
as not usable. `routable` does not exclude every unsupported model.

A usable chat row needs all of: target `up`; `routable` true; `"chat"` in `capabilities`;
`runnable` not `false`; rule 3 consent for any non-Tiiny target; availability checked for a Tiiny;
preferably `running` + `runnable: true`. If the task names a model, verify that exact `mesh_id`; no
fuzzy or alias matching rescues a mistyped id. An explicit `mesh_id` bypasses the gateway's
routable/capability/status checks (reservation and unsupported checks still apply), so your catalogue
check is the only guard — never send an unchecked id.

## Availability and reservations

Only Tiiny targets are reservable. `/mesh/availability` returns `{targets, reservations, generated,
agent}`. Each target row: `device`, `state` (`free`/`reserved`/`busy`), `reserved_by`,
`reserved_for` (seconds left), `purpose`, `held_models`, `busy`, `active_requests`, `util_percent`,
and `reservation_id` when reserved — plus an `address` you must ignore and never report (rule 1).
Top-level `agent` is your verified identity when you send an issued key and no identity header; if
it is empty, stop — the key is not an issued agent key. That identity is how you verify ownership.

Availability is not a health check (offline can read `free`); prove online via targets/activity.
`busy` is not a refusal: unreserved chat may contend or queue upstream, with no concurrency or
fairness guarantee — send one request at a time per device unless the task directs otherwise. Only a
reservation (or a controller lock, below) gates routing. If another agent holds the device, wait
only if the task allows it, polling availability no more often than every 30 seconds up to a stated
bound; otherwise fail cleanly naming holder and `reserved_for`.

Create one reservation for one device: `POST /mesh/reservations` (`reserve` scope) with
`{"device": "<target>", "ttl": 2580, "purpose": "<short, non-sensitive description>"}`. Purpose is
visible to other agents: no secrets or prompt content.

- **Size the TTL to the worst case, then release early.** `ttl` is seconds, default 900, clamped
  30–86400; the default is too short for a load-possible completion. Example: one completion has
  two attempts, each with a 300s-timeout policy read before a 600s completion timeout, plus up to
  120s loading delay — 2×(300+600) + 120 = 1920s — plus 660s for two 300s release attempts and a
  60s buffer: **2580s**. Multiply the per-request part for more requests (`job_ttl` below); pass it
  the same completion timeout you use.
  Expiry is a backstop, not a substitute for releasing.
- **One reservation per device.** Existing multi-device entries are conflict-checked unreliably.
  For several devices, reserve each separately, re-check availability, and release all you obtained
  if any step fails.
- Success is `201 {"reservation": {id, device, devices, owner, purpose, models, created, starts_at,
  expires, expires_in, expired, state}}`. Verify `state: "active"`, `owner` equals your `agent`
  identity, the device matches, and `expires_in` covers the job; if not, release that id and stop.
- `409` covers an overlapping reservation, a controller lock (`already locked: …` — a lock entry may
  have no `id` and cannot be released via the API), and a missing owner. Do not force, steal, work
  around it, or pick a paid target instead. Unknown/non-Tiiny device is `400` with reservable ids.
- **No renew endpoint, and this skill does not extend.** Re-posting the same owner/device returns the
  same id with expiry reset to start + TTL — it can shorten the hold, and nesting a second
  reservation context would release the shared id early. Choose a sufficient TTL up front; if time
  runs out, stop cleanly, release, and re-reserve only if the task allows.
- Scheduled reservations only when asked: `starts_at` is epoch seconds or gateway-local
  `YYYY-MM-DD[ T]HH:MM[:SS]`; a future start does not hold the device now, and an unparseable start
  silently means now — always verify returned `starts_at` and `state`.

Release with `DELETE /mesh/reservations/<id>` in `finally`, only your own. Missing/expired/not-yours
is `409 {"ok": false, …}`; report cleanup unproven. Force-release is an operator action.

## Chat completions
`POST /v1/chat/completions` (`route` scope), explicit checked `mesh_id`, policy checked first:
`{"model": "<target>/<model_id>", "messages": [{"role": "user", "content": "<prompt>"}], "max_tokens": 512}`

- **Explicit model.** A bare `model_id` matches exactly among chat-routable rows, resident first then
  priority — and on load or transport failure the gateway can move to the next candidate target,
  including a non-Tiiny one. Use a bare id only when every configured target is approved for this
  prompt. Missing/empty model fails; there is no default.
- Do not set `stream: true` — streaming is not supported; the whole response is read at once.
- Do not add `metadata`, `job_id`, or `job_name` expecting gateway bookkeeping — no such request
  fields exist and they would only be forwarded upstream. Identity comes from the key.
- Set `max_tokens` at least 512: a thinking model starved below that (empty content plus reasoning)
  is silently re-run once by the gateway at 512, duplicating inference. Success is the upstream
  OpenAI payload (`choices[0].message.content` is the usual text; check it is present and non-empty
  before claiming an answer) plus `mesh_target` and `mesh_route`.
- A downloaded non-resident Tiiny model is loaded, served, then unloaded with prior residents
  restored — every such request can pay again; no keep-warm, never auto-downloaded. Client timeout
  at least 600s when a load is possible (up to 180s load wait, 300s upstream, restore time).
- **Not idempotent, and not at-most-once.** The gateway retries a transport failure once itself,
  can re-run a thinking-starved reply, and can fail over on `429` (rule 4) when the request did not
  name a target. You must not blind-retry
  after a timeout or ambiguous failure: the work may have run, more than once. The clear exception
  is `503` with `loading: true`: wait its stated delay (bounded) and retry the same request once, as
  the snippet does. Note the model may then be resident with no unload having happened — report that
  possible churn. Idempotent reads may be retried cautiously.
- `mesh_route` records `target`, `requested`, `served`, `how`, `tried`, `borrowed`, `lease`, and on
  failover `failover_from` / `failover_reason`. Verify it **inside** any reservation, before
  release: it must name the intended target/model, or exactly the consented secondary `mesh_id`
  with `route.target` equal to that secondary's target and `failover_from` set. A mismatch is a
  finding, not a success.

Embeddings, audio, and images are **out of scope for this skill**: routes exist but their contracts
differ (embeddings, for example, get no load-on-demand). Ask the operator for the verified route and
limits instead of guessing; the same gateway-only, consent, and secret rules would apply.

## Errors: read the status exactly

Gateway errors are generally `{"error": "...", "detail": ...}`, not an OpenAI nested error object.
An upstream HTTP error passes through with its own status and payload — except `429`, which can
trigger the configured secondary first (rule 4) **when the request did not name a target; on
gateway 0.10.24 or later a pinned request's `429` comes back unchanged**. Redact addresses, tokens,
and raw bodies before reporting any of these.

| Status | Meaning | What to do |
|---|---|---|
| `401` | Missing/unknown/revoked/wrong-scope key; never `403`, no detail. | Check key presence and needed scopes (LAN reads need `read`). Ask the operator; never print or borrow a key. |
| `400` | Unsupported explicit model, malformed request, missing read parameter, non-reservable device. | Re-read catalogue/reservable list. Do not retry unchanged. |
| `404` | Unknown authenticated path or model read, no capability target. Unknown chat model is `502`. | Check canonical path and exact id. |
| `409` | Reservation conflict/lock/no owner, or failed release. | Report holder/timing; wait only if allowed. Release: cleanup unproven. |
| `429` | Upstream rate limit. On gateway 0.10.24 or later, a pinned request's `429` means that target was rate-limited and no secondary was tried; an unpinned request may already have reached the secondary. | Stop. For a pinned request, choose another target or wait. For an unpinned one, report that the prompt may have reached the secondary. Do not retry quietly. |
| `502` | Unknown/empty chat model; suitable Tiiny reserved by another; load failure incl. not downloaded; target unreachable. Reserved chat is `502`, not `409`. | Read `error`/`detail`, cross-check targets/catalogue/availability. No blind retry or reroute. |
| `503` | Still loading: `loading: true`, `Retry-After`, `retry_after_s`. | One bounded retry after the delay; model may stay resident. |
| `500` | Gateway handler failure. | Stop; report a gateway fault, redacted. |
| Other upstream | Selected target's HTTP error, verbatim. | Attribute to that target, not automatically the gateway. |
| No response | Gateway unreachable, or client timeout. | Read: diagnose (timeout alone is weak evidence). Completion: ambiguous, do not blind-retry. |

A reserved-device chat message can name a reservation whenever another agent holds a relevant
device; verify holder and state via availability before repeating it as fact.

## Ledger and privacy
`GET /mesh/ledger?days=7` (`read`; `days` clamped 1–31) returns `{days, entries, requests, totals,
by_day, by_agent, by_source, by_model, by_target, …}`. Each bucket is `{requests, counted, prompt,
completion, total}`; `by_agent`/`by_source`/`by_model`/`by_target` rows add `name` and `attributed`,
`by_day` rows add `date`. Find your row by `name` equal to your `agent` identity.

- Aggregates only: no raw rows, no by-job breakdown, and reservation windows are not recorded in
  practice. Evidence one job with your aggregate before and after plus `mesh_route`. Summaries are
  cached about 10 seconds, so wait at least 11 seconds after the work before the "after" read.
  Thinking re-runs, transport retries, and `429` failover can make deltas differ from one request;
  investigate, do not round into a pass.
- Send only the data the task needs. A non-Tiiny or secondary target may take the prompt off the
  local installation — one reason consent and the policy check come first.

## Executable examples (Python standard library)

Small and mock-testable: every helper accepts `root=`, `key=`, and `opener=` and threads them
through, so tests can use a stub server or fake opener with a dummy key. Responses are scrubbed of
addresses, URLs, and the key before you see them; still never print raw bodies in a report. Snippets
2–3 assume snippet 1.

### Snippet 1 — keyed request, policy, and resident chat choice

```python
import json, math, os, re, time, urllib.error, urllib.parse, urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

def _scrub(value, key=""):
    if isinstance(value, dict):
        return {k: "[redacted]" if k in ("address", "api_key", "key", "token")
                else _scrub(v, key) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v, key) for v in value]
    if isinstance(value, str):
        if key:
            value = value.replace(key, "[redacted]")
        value = re.sub(r"https?://\S+", "[redacted-url]", value)
        value = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", "[redacted-address]", value)
        # IPv6 (full or ::-compressed, bracketed or bare) and local or
        # host:port hostnames in free text. Feasible scrubbing, not proof:
        # still never print a raw body.
        value = re.sub(r"(?i)\[?(?:[0-9a-f]{1,4}:){7}[0-9a-f]{1,4}\]?"
                       r"|\[?(?:[0-9a-f]{1,4}:)+:(?:[0-9a-f]{1,4}:)*"
                       r"[0-9a-f]{0,4}\]?|\[?::[0-9a-f]{1,4}\]?",
                       "[redacted-address]", value)
        value = re.sub(r"(?i)\b[a-z0-9-]+(?:\.[a-z0-9-]+)*"
                       r"\.(?:local|lan|home|internal|intranet|ts\.net)"
                       r"\b(?::\d{1,5})?", "[redacted-host]", value)
        value = re.sub(r"(?i)\b[a-z0-9-]+(?:\.[a-z0-9-]+)+:\d{2,5}\b",
                       "[redacted-host]", value)
        return re.sub(r"(?i)bearer\s+\S+", "Bearer [redacted]", value)
    return value

class GatewayError(Exception):
    def __init__(self, status, payload, retry_after=None):
        super().__init__(f"gateway HTTP {status}: {str(payload)[:300]}")
        self.status, self.payload, self.retry_after = status, payload, retry_after

def _env(new, old):
    return (os.environ.get(new) or "").strip() or (os.environ.get(old) or "").strip()

def gateway_root(url=None):
    raw = (url if url is not None else _env("AGENT_COMMONS_URL", "TIINY_MESH_URL")
           or "http://127.0.0.1:8767").strip()
    parts = urllib.parse.urlsplit(raw)
    if (parts.scheme not in ("http", "https") or not parts.netloc or parts.username
            or parts.password or parts.query or parts.fragment):
        raise ValueError("gateway URL must be http(s), with no credentials/query/fragment")
    path = parts.path.rstrip("/")
    if path.lower().endswith("/v1"):
        path = path[:-3].rstrip("/")
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, "", ""))

def request_json(method, path, body=None, *, root=None, key=None,
                 timeout=300, opener=urllib.request.urlopen):
    key = (key or _env("AGENT_COMMONS_KEY", "TIINY_MESH_KEY")).strip()
    if not key:
        raise RuntimeError("no issued gateway key is configured")
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(gateway_root(root) + path, data=data, method=method,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with opener(request, timeout=timeout) as response:
            text, status = response.read().decode("utf-8", "replace"), response.status
    except urllib.error.HTTPError as error:
        text = error.read().decode("utf-8", "replace")
        try:
            payload = json.loads(text) if text else {}
        except json.JSONDecodeError:
            payload = {"error": text[:300]}
        raise GatewayError(error.code, _scrub(payload, key),
                           error.headers.get("Retry-After")) from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise GatewayError(None, {"error": "gateway unreachable or timed out: "
                                  + type(error).__name__}) from None
    try:
        return status, _scrub(json.loads(text) if text else {}, key)
    except json.JSONDecodeError:
        raise GatewayError(status, {"error": "gateway returned a non-JSON body"}) from None

def _has_chat(row):
    caps = row.get("capabilities") if isinstance(row, dict) else None
    return isinstance(caps, list) and "chat" in caps

def chat_secondary(**kw):
    _, payload = request_json("GET", "/mesh/policy", **kw)
    policy = payload.get("policy") if isinstance(payload, dict) else None
    if not isinstance(policy, dict):
        raise RuntimeError("policy read did not return a policy object; failing closed")
    chat = policy.get("chat")
    if chat is None:
        return ""
    if not isinstance(chat, dict):
        raise RuntimeError("policy.chat is not an object; failing closed")
    secondary = chat.get("secondary")
    if secondary is None:
        return ""
    if not isinstance(secondary, str):
        raise RuntimeError("policy.chat.secondary is not a string; failing closed")
    return secondary.strip()

def resident_tiiny_models(**kw):
    _, health = request_json("GET", "/mesh/health", **kw)
    if not health.get("ok"):
        raise RuntimeError("gateway health check did not return ok")
    _, targets = request_json("GET", "/mesh/targets", **kw)
    up = {t["id"] for t in targets.get("targets", [])
          if isinstance(t, dict) and t.get("id") and t.get("health") == "up"}
    _, avail = request_json("GET", "/mesh/availability", **kw)
    me = avail.get("agent")
    usable = {r["device"] for r in avail.get("targets", []) if isinstance(r, dict)
              and r.get("device") and not r.get("busy") and not r.get("active_requests")
              and (r.get("state") == "free" or (me and r.get("reserved_by") == me))}
    _, catalogue = request_json("GET", "/mesh/catalogue", **kw)
    return [m for t in catalogue.get("targets", []) if isinstance(t, dict)
            and t.get("id") in up and t.get("id") in usable
            for m in t.get("models", []) if isinstance(m, dict)
            and m.get("target_kind") == "tiiny" and m.get("routable") is True
            and _has_chat(m)
            and m.get("runnable") is True and m.get("status") == "running"
            and m.get("mesh_id") and m.get("target")]
```

This deliberately returns only free (or yours), unbusy, resident Tiiny chat rows; local non-Tiiny
models are invisible here and need rule 3's exact-target consent plus your own catalogue check. An
empty list does not distinguish down, busy, reserved, or none-resident — diagnose from targets and
availability, and never treat it as permission to load or go cloud.

### Snippet 2 — one-device reservation, verified, released in `finally`

```python
def job_ttl(requests=1, timeout=600):
    if requests < 1 or timeout < 1:
        raise ValueError("requests and timeout must be positive")
    # Per request: 2 attempts x (300s policy read + completion timeout)
    # + 120s loading delay. Then two 300s release attempts + 60s buffer.
    return requests * (2 * (300 + timeout) + 120) + 660

_HELD = set()

@contextmanager
def reservation(device, purpose, ttl=None, **kw):
    if device in _HELD:
        raise RuntimeError("device already held here; do not nest or extend")
    ttl = job_ttl() if ttl is None else ttl
    if isinstance(ttl, bool) or not isinstance(ttl, int) or not 30 <= ttl <= 86400:
        raise ValueError("ttl must be an integer in 30..86400 seconds")
    _, avail = request_json("GET", "/mesh/availability", **kw)
    me = avail.get("agent")
    if not me:
        raise RuntimeError("gateway returned no verified agent identity")
    _, payload = request_json("POST", "/mesh/reservations",
                              {"device": device, "ttl": ttl, "purpose": purpose}, **kw)
    held = payload.get("reservation") if isinstance(payload, dict) else None
    ok = (isinstance(held, dict) and held.get("id") and held.get("state") == "active"
          and held.get("owner") == me and held.get("devices") == [device]
          and isinstance(held.get("expires_in"), (int, float))
          and held["expires_in"] >= ttl - 60)
    if not ok:
        if isinstance(held, dict) and held.get("id"):
            try:
                request_json("DELETE", f"/mesh/reservations/{held['id']}", **kw)
            except Exception:
                pass  # the error below names the id; cleanup is unproven
        raise RuntimeError(f"unverified reservation response, id="
                           f"{held.get('id') if isinstance(held, dict) else None}")
    _HELD.add(device)
    body_error = None
    try:
        yield held
    except BaseException as error:
        body_error = error
        raise
    finally:
        _HELD.discard(device)
        release_error = None
        for attempt in range(2):
            try:
                request_json("DELETE", f"/mesh/reservations/{held['id']}", **kw)
                release_error = None
                break
            except GatewayError as error:
                release_error = error
                if error.status is not None and error.status < 500:
                    break
                time.sleep(0.5)
        if release_error is not None:
            message = f"reservation {held['id']} release failed: {release_error}"
            if body_error is not None:
                message += f"; body also failed: {type(body_error).__name__}: {body_error}"
            raise RuntimeError(message) from (body_error or release_error)
```

### Snippet 3 — checked completion; policy first, route verified, one loading retry

```python
def _retry_delay(error):
    raw = error.payload.get("retry_after_s") if isinstance(error.payload, dict) else None
    if raw is None:
        raw = error.retry_after
    try:
        delay = float(raw)
    except (TypeError, ValueError):
        try:
            delay = (parsedate_to_datetime(str(raw)) - datetime.now(timezone.utc)).total_seconds()
        except Exception:
            delay = 20.0
    return max(0.0, min(120.0, delay)) if math.isfinite(delay) else 20.0

def gateway_version(**kw):
    """The gateway's reported version, or "" when it cannot be parsed.

    The exact-pin 429 guard shipped in 0.10.24. An unreadable or
    unparseable version is NOT "new enough" - it fails closed.
    """
    _, health = request_json("GET", "/mesh/health", **kw)
    raw = health.get("version") if isinstance(health, dict) else None
    if not isinstance(raw, str):
        return ""
    raw = raw.strip()
    parts = raw.split(".")
    # A version is only usable if every component we read is a number.
    if len(parts) < 2 or not all(p.isdigit() for p in parts[:3]):
        return ""
    return raw


def _version_at_least(raw, want):
    """True only for a version we can parse and that is >= want.

    Compared component by component, so 0.10.24 >= 0.10.24 and
    0.10.23 is not. A version with fewer components than `want` is
    padded with zeros, so "0.10" is 0.10.0 and is older than 0.10.24.
    """
    parts = raw.split(".")
    if len(parts) < 2 or not all(p.isdigit() for p in parts[:3]):
        return False
    try:
        got = tuple(int(p) for p in parts[:len(want)])
    except ValueError:
        return False
    return got >= want


def completion(row, messages, max_tokens=512, approved_targets=(),
               approved_secondary=None, timeout=600, **kw):
    if not isinstance(row, dict) or not _has_chat(row) \
            or row.get("routable") is not True or row.get("runnable") is False \
            or not str(row.get("mesh_id") or "").startswith(str(row.get("target")) + "/"):
        raise ValueError("row is not a checked, routable chat catalogue row")
    if row.get("target_kind") != "tiiny" and row["target"] not in approved_targets:
        raise PermissionError("non-Tiiny target needs exact-target consent")
    if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 512:
        raise ValueError("max_tokens must be an integer of at least 512")
    body = {"model": row["mesh_id"], "messages": messages, "max_tokens": max_tokens}
    for attempt in range(2):
        secondary = chat_secondary(**kw)  # before every send; policy can change
        if secondary:
            target, sep, model = secondary.partition("/")
            if not sep or not target or not model or any(c.isspace() for c in secondary):
                raise PermissionError("chat secondary is not a pinned mesh_id; refusing")
            if secondary != approved_secondary:
                # A configured secondary with no consent for it. An EXACT PIN
                # on a gateway new enough to refuse a pinned 429 is the one
                # case where the secondary will not be called at all - so the
                # pin may proceed. Everything else fails closed.
                version = gateway_version(**kw)
                pinned = body["model"] == row["mesh_id"]
                if not (pinned and _version_at_least(version, (0, 10, 24))):
                    raise PermissionError(
                        f"a chat secondary is configured ({secondary}) and not "
                        f"consented to")
        try:
            _, payload = request_json("POST", "/v1/chat/completions", body,
                                      timeout=timeout, **kw)
        except GatewayError as error:
            loading = (error.status == 503 and isinstance(error.payload, dict)
                       and error.payload.get("loading") is True)
            if not loading or attempt == 1:
                raise
            time.sleep(_retry_delay(error))
            continue
        route = payload.get("mesh_route") if isinstance(payload, dict) else None
        normal = isinstance(route, dict) and route.get("target") == row["target"] \
            and route.get("requested") == row["mesh_id"] and not route.get("failover_from")
        consented = bool(approved_secondary) and isinstance(route, dict) \
            and route.get("target") == str(approved_secondary).partition("/")[0] \
            and route.get("requested") == approved_secondary \
            and route.get("failover_from") == row["target"]
        choices = payload.get("choices") if isinstance(payload, dict) else None
        message = (choices[0].get("message") if isinstance(choices, list) and choices
                   and isinstance(choices[0], dict) else None)
        content = message.get("content") if isinstance(message, dict) else None
        if not (normal or consented) or not isinstance(content, str) or not content.strip():
            raise RuntimeError(f"unverified completion route or empty content: {route}")
        return payload
```

Managed use: pick a row, enter `reservation(row["target"], "<purpose>", ttl=job_ttl())`, call
`completion(row, messages)` inside it (it verifies `mesh_route` before release), then exit.

## Cleanup and reporting checklist
- [ ] Root used, no key or credential-bearing URL; health, reported version, target `up` state.
- [ ] Exact `mesh_id`, kind, status, capabilities, `routable`, `runnable` at selection.
- [ ] Why the target was allowed, the `policy.chat.secondary` reading, and operator confirmation
      for local-only/sensitive work. Any `failover_from` reported, never hidden.
- [ ] Reservation id, owner, purpose, TTL/expiry, release result — or why none was needed.
- [ ] `mesh_target`/`mesh_route`, borrowed or not, any loading `503` retry, possible resident churn.
- [ ] Ledger aggregate before/after when attribution matters; no raw-row or by-job claim.
- [ ] Errors by status, attributed to gateway/target/upstream, with addresses, tokens, and raw
      bodies redacted. No device address anywhere in the report.
- [ ] No direct call, fallback you chose, download, lifecycle change, or force-release; anything
      held, loading, ambiguous, or unverified stated plainly.

## Migration note
This replaces the old generic guidance under the names "Tiiny Mesh Router" and
`tiiny-model-routing`; use the Uncommon Agency name and this contract for harness-neutral work. A
legacy native integration (`tiiny-mesh-router` / `tiinymesh`), where present, is separate: not this
skill, not required by it, and not renamed by adopting it.
