# TiinyMesh: Multi-Target Inference Gateway & Control Panel

**One OpenAI-compatible endpoint across your appliances, your local servers, and cloud providers.**

TiinyMesh aggregates your Tiiny hardware appliances (one, or several), local inference servers (OffGrid AI Desktop, Ollama, LM Studio), and cloud platforms (OpenRouter, MiniMax) behind a single local URL (`http://127.0.0.1:8767/v1`). It provides dynamic model discovery, capability-based routing, automated model borrowing, host-side Agent Memory Commons (AMC) health monitoring, and an in-flight cloud fallback toggle.

Standard library only. Python 3.9+.

---

## Companion to Tiiny Model Routing

TiinyMesh is the architecture and gateway companion to **[Tiiny Model Routing](../tiiny-model-routing/README.md)**:

- **The Model Router** (`tiiny-model-routing`) is a client-side delegation plugin for Hermes Agent. It analyzes a subagent's task shape and routes it to the optimal model tier (code, research, index, browser, general) while controlling thinking trace depth.
- **TiinyMesh** is the server-side gateway that sits between the agent and the hardware. It allows the model router—which is single-URL by design—to address an entire fleet of appliances, local servers, and cloud fallbacks without hardcoding device IP addresses or juggling device tokens.
- **Two Boxes** (`tiiny-two-boxes`) addresses hardware provisioning and NPU co-residency budgets; TiinyMesh provides the runtime traffic manager and visual control plane that drives them together.

---

## What It Does

| Capability | Mechanism |
|---|---|
| **Unified `/v1` Endpoint** | Standard OpenAI `/v1/chat/completions`, `/v1/embeddings`, `/v1/audio/speech`, `/v1/audio/transcriptions`, `/v1/images/generations` routes. Any OpenAI-compatible client can connect. |
| **Model Namespacing & Priority** | Models are addressed as `target/model` (e.g. `tiiny-ant/Qwen/Qwen3.6-35B-A3B`) or as bare model IDs resolved by priority ranking. |
| **Capability Routing** | Omit the model name and requests route to configured defaults (e.g. embeddings to Ollama 1024-dim `bge-m3`, TTS to local speech, image gen to local DiT). |
| **Automated Model Borrowing** | A Tiiny appliance serves only what is resident. When a request asks for a downloaded model, TiinyMesh snapshots current residency, loads the specialist, serves the request, and restores the prior state. |
| **OpenRouter Target & Credits** | Exposes OpenRouter models (`openrouter/<slug>`). Polls account credit balances (`/api/v1/credits` via management key) with automatic fallback to per-key cap/usage monitoring (`/api/v1/key`). |
| **AMC Health Witnessing** | Probes host-side Agent Memory Commons subsystems (Engraphis SQLite memory, Obsidian vault indexing, and iDrive sandbox storage) without consuming appliance NPU cycles. |
| **MiniMax Quota & Auto-Switch** | Polls MiniMax Token Plan quota (`/v1/token_plan/remains` 5h & weekly windows). Proactively auto-switches to OpenRouter when quota is exhausted (<10%), and auto-recovers when the reset timer elapses. |
| **Transparent 429 Failover** | Intercepts HTTP 429 rate-limit errors in `mesh.py` and transparently retries completions through the cloud secondary (OpenRouter Gemini) without failing client requests. |
| **In-Flight Cloud Fallback Toggle** | Switch the gateway's secondary chat fallback and Hermes agent's delegation fallback between MiniMax (M3.1 Flash) and OpenRouter (Gemini 3.8 Flash) with a single click. |
| **Live Activity Telemetry** | Samples each appliance's own NPU status and reports idle / busy / offline, live compute load, active request count, and the reservation holding the box — kept separate from the NPU *memory* meter, which says what is resident rather than what is computing. |
| **Disk Capacity Awareness** | Reads the appliance's own storage breakdown to report total, used, and remaining bytes per target, plus the model-store and agent-app share. Disk is the second half of the capacity constraint, after NPU headroom, and it is often the binding one. |
| **Model Discovery & Placement** | `GET /mesh/find?q=` searches the complete store catalogue, scores models against the words of a request, then prices each placement — ready, load, un-reside (naming the model that must go), or download — with NPU headroom and disk free per target. |
| **Single-File Control Panel** | Responsive dark/light dashboard at `/ui` with zero external JS/CSS dependencies. Built from source via `python3 ui/inline.py`. |
| **Rendered Documentation** | `/mesh/readme` serves the project documentation parsed into styled HTML using an internal standard-library Markdown renderer. |

---

## Source

The gateway ships with this family, so a reader can clone the repository and
run it rather than re-implement it from the prose. The source tree is
[`src/`](./src/):

```
tiiny-mesh/src/
├── gateway.py               # HTTP gateway server and route dispatcher
├── mesh.py                  # data models, target lifecycle, borrow transactions
├── activity.py              # live device activity sampler (load, reservations)
├── find.py                  # specialty-model discovery and placement engine
├── capabilities.py          # capability classification & embedding dimensions
├── devices.py               # per-device registry
├── mesh_amc.py              # AMC host-side health witness
├── mesh_watchdog.py         # reservation watchdog
├── mdrender.py              # dependency-free Markdown to HTML parser
├── meshclient.py            # client request helper
├── minimax_quota.py         # MiniMax token plan quota client
├── openrouter.py            # OpenRouter credits client
├── selftest.py              # live estate validation (needs a live mesh)
├── config.example.json      # documented example configuration
├── ui/                      # the control panel: compiled page plus sources
└── test_*.py                # the suites that run standalone
```

**The published copy is redacted.** The source tree keeps the real appliance
addresses and device serials — the running gateway needs them — and the
publish build rewrites the published bytes: private LAN addresses become the
documentation ranges (`192.0.2.x`, `198.51.100.x`, `203.0.113.x`), device
serials become `TNYM…redacted`, and the personal name becomes *the author*.
**No key value is in the source at all**: the code asks for the **name** of an
environment variable and reads the credential from there, so publishing the
source publishes no secret.

**The suites run without any hardware.** Every `test_*.py` here passes with no
appliance, no live gateway, and no key file:

```bash
cd tiiny-mesh/src
python3 test_find.py
python3 test_activity.py
```

`selftest.py` validates a live estate and needs the mesh running, so it is
shipped for reference rather than as a standalone check.

---

## Install

```bash
pip install "git+https://github.com/garciacionet-alt/AI_Articles#subdirectory=tiiny-mesh"
```

That installs three commands:

| command | what it does |
|---|---|
| `tiiny-mesh` | run the gateway, or `tiiny-mesh --check` to validate the config |
| `tiiny-mesh-doctor` | report what this machine can actually reach |
| `tiiny-reserve` | see and take reservations on the appliances |

The gateway looks for its config in `~/.hermes/mesh/config.json`. To start
from the example:

```bash
mkdir -p ~/.hermes/mesh
python3 -c "import tiiny_mesh, pathlib; \
  pathlib.Path('~/.hermes/mesh/config.json').expanduser().write_text(
      pathlib.Path(tiiny_mesh.__file__).parent.joinpath('config.example.json').read_text())"
$EDITOR ~/.hermes/mesh/config.json
tiiny-mesh --check
tiiny-mesh
```

## Quick Start

Or, from a clone, without installing anything:

```bash
cd tiiny-mesh/src
cp config.example.json config.json
# Edit config.json with your local target endpoints and key environment variable names
export TIINY_MESH_CONFIG="$PWD/config.json"
python3 gateway.py
```

The gateway starts on `http://127.0.0.1:8767` and generates a bearer token in `~/.hermes/mesh/gateway_key`.

Run test completions:

```bash
# Chat completion via mesh
curl -s http://127.0.0.1:8767/v1/chat/completions \
  -H "Authorization: Bearer $(cat ~/.hermes/mesh/gateway_key)" \
  -H "Content-Type: application/json" \
  -d '{"model":"Qwen/Qwen3.6-35B-A3B","messages":[{"role":"user","content":"hello"}]}'

# Open Control Panel in browser
open http://127.0.0.1:8767/ui
```

---

> ### A modest machine is enough
>
> The Tiiny boxes are the compute, but they do not have to be the only
> compute. **Off Grid AI Desktop** (`:7878`), **Ollama** (`:11434`) and
> **LM Studio** (`:1234`) all speak the OpenAI API, so each one is a
> single line in the config — and each one is optional. The shipped
> `config.example.json` has them switched off, because they are not
> always running.
>
> Turn one on with:
>
> ```sh
> tiiny-mesh doctor --add ollama --write
> ```
>
> A chat model wants a GPU. **An embedding model does not.** `bge-m3` runs
> on a laptop CPU in a couple of gigabytes, and it is all that is needed
> to turn text into vectors — which is what **Engraphis**, the service
> that augments agent memory, does. So a machine with no Tiiny, no GPU
> and nothing but Ollama can still run a local embedding model and give
> an agent real semantic recall over its own history.
>
> One endpoint, one catalogue, and a capability the router can pick:
> embed locally, chat on the Tiiny, fall back to the cloud only when it
> must.

## Routes Summary

```
# OpenAI-Compatible API
POST /v1/chat/completions      routed by model id or capability
POST /v1/embeddings            routed by capability, dimension tagged
POST /v1/audio/speech          routed by capability, audio/wav passthrough
POST /v1/audio/transcriptions  multipart, routed by capability
POST /v1/images/generations    routed by capability
GET  /v1/models                chat-routable models across all targets

# Mesh Admin & Monitoring
GET  /mesh/targets             every target, health, latency, model counts
GET  /mesh/catalogue           complete catalog across all capabilities
GET  /mesh/health              health summary
GET  /mesh/npu/<target>        NPU memory headroom and utilization
GET  /mesh/activity           per-target idle/busy/offline, live load, reservations
GET  /mesh/storage            per-target disk capacity (total, used, remaining, breakdown)
GET  /mesh/storage/<target>   one target's disk capacity and breakdown
GET  /mesh/find?q=<terms>     specialty-model discovery and placement pricing
GET  /mesh/status/<target>     system status (CPU/RAM/storage)
GET  /mesh/store/<target>      online model store catalog
GET  /mesh/running/<target>    currently resident models
POST /mesh/lifecycle           appliance model download / start / stop / boot
GET  /mesh/openrouter/credits  OpenRouter credit balance and key limits
GET  /mesh/minimax/quota       MiniMax token plan quota & reset countdown
GET  /mesh/amc                 Agent Memory Commons health matrix
GET  /mesh/fallback            current cloud fallback status
POST /mesh/fallback            toggle fallback between openrouter and minimax
GET  /mesh/readme              styled HTML view of documentation

# Configuration
GET  /mesh/config               the targets, defaults and policy as configured
POST /mesh/config               update the config

# Reservations - who has which Tiiny, and for how long
GET    /mesh/reservations      every live reservation: box, agent, purpose, time left
GET    /mesh/availability      per Tiiny: free, reserved (by whom, for how long), or busy
POST   /mesh/reservations      reserve one or more Tiiny boxes, all-or-nothing
DELETE /mesh/reservations/<id> release a reservation early (add ?force=1 to override)

# Control Panel UI
GET    /ui                     single-file dashboard page
GET    /mesh/ui                aggregated status payload for the UI
GET    /mesh/policy            static routing policy map
POST   /mesh/policy            update primary/secondary routing rules
GET    /ui/background          custom dashboard background image
POST   /ui/background          upload custom background
DELETE /ui/background          remove custom background
```

---

## Reserving a Tiiny

Two agents that both load models onto the same box evict each other. The
device has no opinion about this - it serves whoever asks - so the
coordination has to live above it, and the mesh is the natural place,
because it is the one thing every agent already talks to.

"Is this Tiiny busy?" and "has an agent claimed it?" are different
questions. A box can be idle between two of an agent's jobs, and in that
gap another agent will load a model onto it and evict the first agent's
resident model. That failure is quiet: the work does not error, it just
starts returning garbage or timing out.

So an agent can claim a box for a period, and the mesh will not route
other agents' work onto it.

```sh
tiiny-reserve --list                              # what is free, and who has what
tiiny-reserve --any --for 20m --task "reindex"    # take a free box
tiiny-reserve --device tiiny-ant --minutes 30     # take a named box
tiiny-reserve --release <id>                      # give it back early
```

Three properties worth knowing:

- **All or nothing.** Asking for two boxes when one is taken gets you
  neither. Half a reservation is worse than none, because you do not know
  you have it.
- **A reservation expires.** It is a TTL marker, so an agent that crashes
  does not hold a box for ever. `--force` is the operator's way out when
  the holder is known to be gone.
- **Only Tiiny boxes.** The mesh also routes to local servers and cloud
  APIs. Neither is an exclusive finite resource, and promising exclusivity
  the mesh cannot deliver would be a lie an agent then decides on.

**Identity, not authentication.** The agent name arrives in the
`X-Tiiny-Agent` header - it says *who*, not *whether to trust*. The mesh
key still says whether to trust. This protects a box from collisions
between cooperating agents, not from an adversary.

**Enforcement.** A reserved box is not offered to anybody but its holder,
and the refusal says who has it and how long is left, so the caller can
wait rather than give up:

```
the only Tiiny that can serve 'tiiny-ant/Qwen3.6-35B-A3B' is reserved by another-agent for 891s
```

A request for a model that another box can serve is simply routed there.
Only a request the reserved box alone can serve is refused.

---

## Starting from one Tiiny

One Tiiny is a complete mesh. The shipped `config.example.json` has one
appliance target enabled and every default pointing at it — chat,
embedding, ASR and image generation all resolve to that one box. The
target id is yours to choose: `tiiny-ant` is what the example calls it,
and `tiiny-mesh --setup` will ask you for the name you want.

**Scaling to several.** Add a second target, set `"enabled": true` on it,
point it at your second box's address, and give it its own `key_env`.
Nothing else changes. The boxes are then ranked by `priority`, and a bare model id
resolves to whichever one holds it.

**Adding local AI.** `ogad`, `ollama` and `lmstudio` are local servers on
your own machine, and they are optional — switched off in the shipped
config, because they are not always running. Turn one on by setting
`"enabled": true`, or let the doctor find it:

```sh
tiiny-mesh doctor                     # what is up, what is off, what breaks
tiiny-mesh doctor --add ollama        # find Ollama and offer to add it
tiiny-mesh doctor --enable ollama     # switch a configured target on
tiiny-mesh doctor --disable lmstudio  # switch one off
tiiny-mesh doctor --write             # save the changes
```

The doctor is the answer to the first question a newcomer has. It probes
every configured target, finds the local servers that are running but not
yet in the mesh, and — the useful part — reports what each capability
*would* resolve to given what is actually up. A capability whose default
points at a target that is switched off, or installed but not answering,
is a hole that would otherwise only show up as a failed request.

## Deep Dive

- **[PATTERN.md](./PATTERN.md)**: Architectural pattern, local-first economics, NPU co-residency constraints, and failure recovery.
- **[IMPLEMENTATION.md](./IMPLEMENTATION.md)**: File-by-file implementation, code structure, testing suite, and configuration reference.
