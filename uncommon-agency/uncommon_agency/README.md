# Uncommon Agency

**One URL for every inference target you have — and one place that governs
who gets them.**

Whatever you have — one Tiiny appliance or several, a Mac running Off Grid
AI / LM Studio / Ollama, a cloud provider, or any mix of them — behind one
endpoint, with one catalogue, with the ability to load a model on demand
and put the device back afterwards, and with one authority that decides
which of them answers, for how long, and on whose say-so.

Standard library only. Python 3.9+.

**Documents** — [Install guide](./INSTALL.md)

---

## Quick start

```bash
cp config.example.json config.json
$EDITOR config.json                     # set base_urls and key_env names
export AGENT_COMMONS_CONFIG="$PWD/config.json"
python3 gateway.py
```

The gateway prints its URL and a **key fingerprint**. The key itself is
written to `~/.hermes/agent-commons/gateway_key` (mode `0600`) — read it
from there, not from the log.

Point an app at it:

```bash
curl -s http://127.0.0.1:8767/v1/chat/completions \
  -H "Authorization: Bearer $(cat ~/.hermes/agent-commons/gateway_key)" \
  -H "Content-Type: application/json" \
  -d '{"model":"Qwen/Qwen3.6-35B-A3B","messages":[{"role":"user","content":"hello"}]}'
```

### Environment

Most inherited variables answer to **two** names: the Uncommon Agency name, and the
older `TIINY_MESH_*` name. Newer bind/TLS variables below currently have only
the spelling shown in the code. **The Uncommon Agency name wins when
both are set**, and the old name keeps working — so an existing deployment
needs no edit, and a new one never has to learn the old spelling.

| variable | legacy alias | default | what it does |
|---|---|---|---|
| `AGENT_COMMONS_CONFIG` | `TIINY_MESH_CONFIG` | `~/.hermes/agent-commons/config.json` | the config file |
| `AGENT_COMMONS_PORT` | `TIINY_MESH_PORT` | `8767` | the port to listen on |
| `AGENT_COMMONS_KEY_FILE` | `TIINY_MESH_KEY_FILE` | `~/.hermes/agent-commons/gateway_key` | where the key lives |
| `AGENT_COMMONS_KEY` | `TIINY_MESH_KEY` | — | the key itself, overriding the file |
| `AGENT_COMMONS_ENV` | `TIINY_MESH_ENV` | `~/.hermes/.env` | where credentials are read from |
| `AGENT_COMMONS_QUIET` | `TIINY_MESH_QUIET` | — | quiet the request log |
| `TIINY_MESH_BIND` | — (no alias yet) | `127.0.0.1` | opt-in listen address; beyond loopback every read needs a key |
| `TIINY_MESH_TLS_CERT` / `TIINY_MESH_TLS_KEY` | — (no alias yet) | — | in-development TLS configuration; do not rely on it as a shipped HTTPS listener yet |
| `OPENROUTER_API_KEY` | — | — | key for inference calls and `/api/v1/key` cap check |
| `OPENROUTER_MANAGEMENT_KEY` | — | — | management key for `/api/v1/credits` account balance |
| `OPENROUTER_CREDITS_CACHE` | — | `~/.hermes/agent-commons/.openrouter_credits.json` | credits cache file (24h TTL) |

> ### The configuration directory
>
> It lives in `~/.hermes/agent-commons/`. If that directory does not exist
> and the older `~/.hermes/mesh/` does, the older one is read instead —
> **nothing is ever moved**, because that directory holds the gateway key,
> the device registry, the source registry and the live reservation state.
> Creating `~/.hermes/agent-commons/` is what switches to the new path.

---

> ### A modest machine is enough
>
> The Tiiny boxes are *one* option for compute, and they are not the only
> thing on the gateway. **Off Grid AI Desktop** (`:7878`), **Ollama**
> (`:11434`) and **LM Studio** (`:1234`) all speak the OpenAI API, so each
> one is a single line in the config. They are optional, and the shipped
> config has them switched off because they are not always running — a
> gateway that probes three dead ports every startup is noise, not
> capability.
>
> Turn one on when you have it:
>
> ```sh
> uncommon-agency doctor --add ollama --write
> ```
>
> The thing worth knowing is what a *small* local model is actually for.
> A chat model wants a GPU. **An embedding model does not.** `bge-m3`
> runs on a laptop CPU in a couple of gigabytes, and it is all that is
> needed to turn a pile of text into vectors — which is exactly what
> **Engraphis**, the service that augments agent memory, does. So a
> machine with no Tiiny at all, no GPU, and nothing but Ollama can still
> run a local embedding model and give an agent real semantic recall over
> its own history.
>
> The gateway is what makes that composable: one endpoint, one catalogue,
> and a capability the router can pick — embed locally on the laptop,
> chat on the Tiiny, and fall back to the cloud only when it must.

## The routes

```
POST /v1/chat/completions      routed by model id
POST /v1/embeddings            routed by capability, dimension tagged
POST /v1/audio/speech          routed by capability, audio/wav passthrough
POST /v1/audio/transcriptions  multipart, routed by capability
POST /v1/images/generations    routed by capability
GET  /v1/models                the CHAT catalogue
GET  /v1/models/<id>           one model, with its target
GET  /mesh/catalogue           the full catalogue, every capability
GET  /mesh/targets             every target, its health and model count
GET  /mesh/health              summary
GET  /mesh/npu/<target>        the device's NPU headroom
GET  /mesh/status/<target>     the device's sys status
GET  /mesh/store/<target>      the device's full model store
GET  /mesh/running/<target>    what is resident on the device
GET  /mesh/activity            is a device working right now - live load,
                              in-flight requests, running tasks, the
                              reservation owner, and a rolling history
GET  /mesh/storage             disk usage per appliance - free space, the
                              model store's size, what the agent apps
                              have taken
GET  /mesh/find?q=...          which model can do this job, and what it
                              would take to run it on each box
POST /mesh/lifecycle           download / start / stop / boot
GET  /mesh/openrouter/credits  OpenRouter credit balance or key usage
GET  /mesh/amc                 AMC subsystem status (Engraphis, Obsidian, iDrive)
GET  /mesh/readme              this documentation rendered as HTML
```

Loopback by default. See **On the network** below before changing the bind.

### The control panel

```
GET    /ui                     the dashboard page
GET    /mesh/ui                the whole payload in one read
GET    /mesh/policy            the routing policy and how it resolves
GET    /mesh/config            the targets, the defaults and the policy
POST   /mesh/policy            change one capability's primary/secondary
POST   /mesh/config            rewrite the targets and the defaults
GET    /ui/background          the user's own background graphic
POST   /ui/background          upload one (png, jpeg, webp, gif; 12 MB max)
DELETE /ui/background          remove it
```

On a loopback bind, selected catalogue/panel GET routes need no key;
the ledger is not public. Everything that **changes** state needs the
master key. Beyond loopback there is no public read at all.

Open <http://127.0.0.1:8767/ui>.

### On the network, keys, ledger and tabs

Set `TIINY_MESH_BIND` to a LAN address (or `0.0.0.0`) only when you intend
the gateway to answer on the network. Beyond loopback, every read needs a
key with `read` scope, including panel data, reservations and ledger
History; routed model requests need `route`. Device keys are issued with
`python3 lan_keys.py issue <device> --scope read --scope route` (repeat
`--scope` only for scopes wanted), are stored as fingerprints rather than
plaintext, can be revoked with `python3 lan_keys.py revoke <device>`, and
authorisation decisions are appended to an audit with device, path and
source address. `read` and `route` are independent; device keys do not get
master actions that change the mesh.

The panel can take `?key=...` once, removes it from the address bar, keeps
it in memory first and browser local storage second, and uses a query key
only where a request cannot carry an Authorization header. Treat that URL
as a credential. On macOS, an exposed gateway advertises
`uncommonagency.local` by mDNS; discovery does not grant access.

The panel includes Tiiny Status and Week/History views. The ledger retains
31 days of requests, token counts where the upstream reports them, source,
model and attribution bucket, plus reservation windows. Unattributed traffic
stays unattributed; a self-asserted `X-Tiiny-Agent` label is not proof of
identity.

**In development, not gateway-live claims:** agent-registry enforcement and
management routes, TLS fingerprint pinning as an end-to-end HTTPS listener,
and RAG unload gateway routes are still being wired and verified. The
presence of modules or environment variables is not a promise that those
paths are shipped or safe to depend on.

**Disk numbers:** appliance categories sum to used space, but used plus
available may be less than total because filesystems reserve space (about
5% on the tested Tiiny volumes). Reserved space is not a lost category.
Deleting Vault catalogue entries does not by itself reclaim the chunks and
vectors in the appliance store; reclaim requires a supported compaction
path. Do not promise reclaimed bytes from catalogue deletion alone.

### Model ids

`target/model` — `tiiny-a/Qwen/Qwen3.6-35B-A3B`. A bare model id
resolves by target priority. Both appliances carry the same models, so the
qualified form is what keeps them apart.

### `/v1/models` is the chat catalogue

It lists only models a chat client can actually use. The full picture —
every model on every target, with its capability, status, NPU share and
context window — is at `/mesh/catalogue`.

Capability comes from the device's own metadata: a Tiiny says what each
model is in its `type` field, OGAD says it in a `kind` field. The gateway
reads the device rather than a table of assumptions.

### Routing

Name a model and you get that model. Name a capability — by omitting the
model — and you get the configured default for it, from the `defaults`
block in the config.

Every response carries `mesh_route`: the target that served it, the model
it served, and the targets tried.

### The policy: static, and the user's to change

Two rules decide where a capability request goes.

1. **The policy** — `policy` in the config. For each capability, a
   `primary` and a `secondary`. The primary is tried first; the secondary
   is the fallback.
2. **The defaults** — `defaults` in the config. The capability's bare
   default model, used when the policy has nothing for it.

```json
"policy": {
  "tts": { "primary": "tiiny-a/hexgrad/Kokoro-82M",
           "secondary": "tiiny-b/Qwen/Qwen3-TTS-12Hz-1.7B-Base" },
  "asr": { "primary": "tiiny-b/openai/Whisper-large-v3-turbo",
           "secondary": "tiiny-a/Qwen/Qwen3-ASR-1.7B" }
}
```

**Static** means there is no moving part behind it: no daemon, no
negotiation, no learning. The file says who serves TTS and the file says
who serves it. **Configurable** means the operator owns that file — edit
it by hand, or change it from the dashboard, and it survives a restart.

With two appliances this is the whole point: which one is the primary for
TTS and ASR, and which one is the fallback, is a decision the operator
makes and can reverse. Swap the two entries and the next request goes
to the other box.

The policy is resolved **once**, at the point of use, and then the
request is sent to exactly one target. If the primary is unreachable the
secondary answers; the response says which one did it, in `mesh_route`.

To change it from the dashboard, edit the routing controls and save. To
change it by hand, edit `~/.hermes/agent-commons/config.json`. To change
it from a script:

```bash
curl -X POST http://127.0.0.1:8767/mesh/policy \
  -H "Authorization: Bearer $KEY" -H 'Content-Type: application/json' \
  -d '{"capability":"tts","primary":"tiiny-b/Qwen/Qwen3-TTS-12Hz-1.7B-Base",
       "secondary":"tiiny-a/hexgrad/Kokoro-82M"}'
```

For each slot: leave the key **out** and that slot is untouched; send it
**empty** and that slot is cleared. "No fallback" and "this box is the
fallback" are different answers, so being able to unset one matters.

`test_policy_switch.py` proves the swap actually moves the traffic.

### Skinning the panel

The dashboard is one HTML file, served from `~/.hermes/agent-commons/ui/`.
It has a light and a dark mode, and it will wear the operator's own
graphic as its background — the page puts it on a `.bg-layer` behind a
translucent surface, so the text stays readable over any picture.

Upload one from the panel, or:

```bash
curl -X POST http://127.0.0.1:8767/ui/background \
  -H "Authorization: Bearer $KEY" -H 'Content-Type: image/png' \
  --data-binary @my-background.png
```

It is stored at `~/.hermes/agent-commons/background.img`, mode `0600`, and
`DELETE /ui/background` removes it.

---

## What a Tiiny target adds

A Tiiny serves **only what is resident**. A model that is merely
*downloaded* is not servable until it is loaded, and loading it can evict
whatever was resident before.

So the gateway borrows: load the model, serve the request, then put the
device back exactly as it found it. The catalogue's `npu_usage` tells it
whether the model will fit before it tries.

```bash
curl -s -X POST http://127.0.0.1:8767/mesh/lifecycle \
  -H "Authorization: Bearer $KEY" -H "Content-Type: application/json" \
  -d '{"action":"start","model":"openai/gpt-oss-20b","target":"tiiny-b"}'
```

The same routes work over the device's own HTTP API — no CLI session, no
TTY. (`tiiny load` needs a real terminal; the HTTP route does not.)

`keep_resident` declares what should come back after a device reboots.
Only declare it for a box whose loads are unattended.

### "Is this Tiiny in use right now?"

Two different questions, two different numbers, and the panel shows
both because they disagree more often than you would expect:

- **NPU memory** (the meter on the target card) is how much of the
  48 GiB pool the *resident models* have allocated. A box with a 47%
  model loaded and nothing running reads 47% and is **idle**.
- **NPU load** (the Device activity panel) is how much the silicon is
  *actually computing* right now.

`GET /mesh/activity` reports the second one, straight from the
device's own `/api/v1/npu/status`:

```bash
curl -s http://127.0.0.1:8767/mesh/activity
```

```json
{
  "target": "tiiny-a",
  "state": "busy",
  "util_percent": 79.33,
  "active_requests": 1,
  "tasks": [{"model": "Qwen/Qwen3.6-35B-A3B", "modality": "chat", "age_s": 11.3}],
  "busy_since": 1795475694.95,
  "held_by": "agent-live-test",
  "held_models": ["Qwen/Qwen3.6-35B-A3B"],
  "history": [{"t": 1795475571.8, "u": 95.98, "r": 1, "ok": true}]
}
```

`state` is `busy` when there is at least one request in flight **or**
the compute utilisation is above 10%. The device reports 0.0% while
idle and 75-97% during a generation, so the threshold sits in the wide
empty middle.

**The reservation and the telemetry answer different questions, and
you want both.** A hold says who *claimed* the box; the device says
whether it is *actually working*. The hold can be stale — written by an
agent that has since died — and the device cannot be stale, because it
is the thing doing the work. `held_by` is reported alongside the live
state so a busy box with no reservation is visible as exactly that.

The gateway samples each appliance every 2 seconds and keeps 150
samples, so `history` covers about five minutes. That is what the
sparkline draws, and it is why a box that was busy a minute ago does
not read as idle now.


### Reserving a device: who has it, and for how long

"Is this Tiiny in use right now?" answers whether the box is *computing*.
A reservation answers a different question: **has an agent claimed it?**

The two are not the same. A box can be idle for a minute between two of
an agent's jobs, and in that gap another agent will load a model onto it
and evict the first agent's resident model. The first agent's work does
not fail loudly - it just starts returning garbage or timing out. So the
gateway lets an agent claim a box for a period, and refuses to route
other agents' work onto it.

**The gateway is the authority.** It is the one thing every agent already
talks to, so making it the owner of this state means an agent asks
the question it was asking anyway and gets the answer it needs.

```sh
# What is free, and who has what.
uncommon-agency-reserve --list

# Take a free box for 20 minutes.
uncommon-agency-reserve --any --for 20m --task "reindex the corpus"

# Take a named box.
uncommon-agency-reserve --device tiiny-a --minutes 30 --task "CES demo"

# Give it back early.
uncommon-agency-reserve --release <id>
```

Over HTTP, the same thing:

| Route | What it does |
|---|---|
| `GET /mesh/reservations` | every live reservation: box, agent, purpose, expires-in |
| `GET /mesh/availability` | per box: `free`, `reserved` (by whom, for how long), or `busy` |
| `POST /mesh/reservations` | reserve one or more boxes, all-or-nothing |
| `DELETE /mesh/reservations/<id>` | release early (`?force=1` to take it from anybody) |

Three properties worth knowing:

- **All or nothing.** Asking for two boxes when one is taken gets you
  neither. Half a reservation is worse than none, because you do not know
  you have it.
- **A reservation expires.** It is a TTL marker, so an agent that crashes
  does not hold a box for ever. `--force` is the operator's way out for
  when you know the holder is gone.
- **Only Tiiny boxes.** The gateway also routes to local servers and cloud
  APIs. Neither is an exclusive finite resource, and promising exclusivity
  the gateway cannot deliver would be a lie an agent then decides on.

**Identity, not authentication.** A reservation names the agent that made
it, so the gateway can tell the holder from somebody else. The agent name
arrives as the `X-Tiiny-Agent` header - it says *who*, not *whether to
trust*. The gateway key still says whether to trust, and anybody holding
it can claim any name. That is deliberate: this protects a box from
collisions between cooperating agents, not from an adversary.

**Enforcement.** A reserved box is not offered to anybody but its holder.
The refusal says who has it and how long is left, so the caller can wait
rather than give up:

```
the only Tiiny that can serve 'tiiny-a/Qwen3.6-35B-A3B' is reserved by another-agent for 891s
```

A request for a model that *another* box can serve is simply routed
there. Only a request that the reserved box alone can serve is refused.

### "Which model can do this job, and what would it cost?"

```bash
curl -s "http://127.0.0.1:8767/mesh/find?q=create+a+drawing+of+a+child"
```

The answer has two halves, and they are kept apart on purpose.

**The score** says how well a model fits the words of the request. The
gateway matches against the device's own catalogue: the model's type, its
capabilities, its description, its tags, and the device's own
recommendation rank. A lexicon maps plain words onto the device's
vocabulary, so "drawing" is an image job and not a chat job that
happens to mention pictures.

**The placement** says what it would cost to *run* it on each box:

| action | what it means |
|---|---|
| `ready` | it is running right now; nothing to do |
| `load` | it is on disk and fits beside what is resident |
| `un-reside` | it is on disk but does not fit; a resident model has to go first, and the one that would have to go is named |
| `download` | it is not on this box at all |

```json
{
  "model_id": "Tongyi-MAI/Z-Image-Turbo",
  "type": "Text-to-Image",
  "npu_usage": 23,
  "score": 36.0,
  "why": ["'drawing' means image_gen"],
  "placements": [
    {"target": "tiiny-a", "status": "downloaded", "action": "load",
     "npu_free": 48, "est_size_gb": 11.0, "disk_free_gb": 411.9},
    {"target": "tiiny-b", "status": "downloaded", "action": "un-reside",
     "npu_free": 16, "evict_candidates": ["openai/gpt-oss-20b"],
     "note": "23% will not fit beside 79% already resident"}
  ]
}
```

Two things the placement knows that the catalogue does not:

- **The NPU budget is 95, not 100.** A co-resident set must sum to 95 or
  less, because residency carries runtime and KV-cache overhead the
  declared NPU share does not show.
- **The disk is the other half of the constraint.** `GET /mesh/storage`
  reads the appliance's own `/api/v1/sys/storage`, which breaks the
  disk down into the model store, the agent apps, and everything else.
  Measured on one two-box estate, the busier box carried a 658 GB model
  store and 19 GB of agent apps on a 921 GB disk — about 150 GB free —
  while the other had about 412 GB. Most specialty models live on one
  box, so the box that can run them is often the one that is nearly full.

The per-model disk size is an **estimate**, derived from the declared
NPU share - the device publishes no per-model file size. It is close
for small models and an over-estimate for large ones, which is enough
to catch "this will not fit on that box".

---

## Credentials

Credentials live in an env file and are named, never copied:

```bash
export TIINY_API_KEY=...        # in ~/.hermes/.env, or your shell
```

The config says `key_env: TIINY_API_KEY` — the *name*. The value is read
at call time and is never written to the config, the log, or a response.

---

## Tests

```bash
python3 selftest.py     # health, catalogue, routing
python3 e2e.py          # one real completion per target
python3 test_routes.py  # every route
python3 test_asr.py     # speech in, transcript out
python3 test_borrow.py  # load a model, serve it, restore the device
```

They all honour `AGENT_COMMONS_PORT` and `AGENT_COMMONS_CONFIG` — and the
legacy `TIINY_MESH_*` names — so you can point them at a copy instead of
the live gateway.

---

## Files

| file | what it is |
|---|---|
| `mesh.py` | the target layer: config, catalogue, routing, lifecycle |
| `config_paths.py` | where the configuration lives, and what the environment calls it |
| `reservations.py` | who has which Tiiny, and for how long |
| `tiiny_reserve.py` | the `uncommon-agency-reserve` command: reserve, list, release |
| `gateway.py` | the HTTP front door |
| `capabilities.py` | what each model can do, and the measured embedding dimensions |
| `meshclient.py` | shared test client |
| `config.example.json` | a documented example config |
| `ui/index.html` | the dashboard, built from the two files below |
| `ui/mesh-dashboard.css` | the stylesheet source |
| `ui/mesh-dashboard.js` | the script source |
| `ui/inline.py` | inlines the css and js into `index.html` — run it after any edit |
| `test_reservations.py` | proves the reservation rules: the race, the expiry, the all-or-nothing |
| `test_policy_switch.py` | proves the policy swap moves the traffic, then puts it back |
| `test_background.py` | proves the background upload, serving and removal |
| `test_code_tier.py` | proves a specialist can be loaded on a box and the box restored |
| `test_config_paths.py` | proves the configuration directory and the environment aliases |
| `park_coder.py` | loads the Coder on a box and leaves it there, or restores the generalist |
| `download_coder_ant.py` | fetches the Coder onto a box; costs no NPU |
| `CHECKPOINT.md` | the handover: state, the trap, and the exact next actions |
| `openrouter.py` | OpenRouter target helpers and credits client |
| `mesh_amc.py` | host-side AMC status witnessing (Engraphis, Obsidian, iDrive) |
| `mdrender.py` | dependency-free Markdown to HTML renderer for README route |

---

## OpenRouter and the AMC

### OpenRouter target
OpenRouter is supported as an inference target (`kind: "openrouter"`). Models are namespaced
as `openrouter/<model-slug>` (e.g. `openrouter/openai/gpt-4o`).
Two distinct credentials apply:
- `OPENROUTER_API_KEY`: used for inference requests and key-scoped usage checks (`GET /api/v1/key`).
- `OPENROUTER_MANAGEMENT_KEY`: used for account-wide credit balances (`GET /api/v1/credits`). A management key cannot execute model calls.
When only an API key is available, `/mesh/openrouter/credits` cleanly falls back to per-key scope.

### Agent Memory Commons (AMC)
The Agent Memory Commons is a set of services that enable multi agent memory, and sandbox services, across more than one computer.
Its core subsystems run on the Mac host:
- **Engraphis**: the semantic memory layer — durable facts, decisions, lessons (`~/.engraphis/engraphis.db`).
- **Obsidian**: the human-readable indexed memory tree.
- **iDrive**: the shared and replicated sandbox filesystem.

Tiiny hardware appliances were added to the AMC as local inference providers after the AMC architecture was established. Note that Tiiny devices provide a built-in RAG feature ("the Vault"), but it is not utilized here because Engraphis provides sufficient semantic retrieval.

---

## Traps worth knowing

- **`ui/index.html` is a build artifact.** Edit `ui/mesh-dashboard.css` and
  `ui/mesh-dashboard.js`, then run `ui/inline.py`. Editing `index.html`
  directly loses the change at the next build.
- **Loopback reads are not LAN reads.** Selected GET routes are open only
  on loopback; beyond loopback every read needs `read` scope, and the
  ledger is never a public catalogue. Every route that changes state needs
  the master key. Do not add a write to a GET path by accident, and do not
  put a credential in a GET response.
- **The policy is resolved, not raw.** `/mesh/ui` returns the *resolved*
  policy — `{"primary": {"entry", "target", "model"}}` — while the config
  file holds the raw `"target/model"` strings. Code that does
  `String(slot)` on the resolved form prints `[object Object]`.
- **Some names are wire, not branding.** `mesh_route` in a response, the
  `X-Tiiny-Agent` header, and the `mesh` path prefix are contracts that
  clients already depend on. Renaming them is a breaking change and is
  not part of the product rename.
- **Thinking models need budget, not a flag.**
  `chat_template_kwargs: {enable_thinking: false}` silences the Qwen
  family and does nothing for gpt-oss, which always reasons. A caller
  asking for `max_tokens=32` gets an empty answer. The gateway detects
  that shape — empty content with a populated reasoning channel — and
  retries once with more room.
- **Binary responses get corrupted by a UTF-8 decode.** If you extend the
  gateway, do not decode every response as text. A WAV becomes a larger,
  invalid WAV, and the error surfaces somewhere else entirely.
- **The Tiiny's own OpenAPI document is incomplete.** Model lifecycle
  routes exist and work; they are simply not listed. Do not infer
  capability from that document.
- **The device's catalogue is the only verdict.** A download that fails
  loudly can still have succeeded.
