# Uncommon Agency: A Control Plane for Heterogeneous Inference

**One OpenAI-compatible endpoint across your own hardware and the cloud — with reservations, a ledger, and policy around it.**

Uncommon Agency is a control plane over heterogeneous inference capacity. It routes requests across local appliances and cloud providers, grants exclusive reservations on scarce capacity, keeps an observability ledger of what ran where and at what cost, and holds the policy that decides which of those may happen.

The control plane is device-agnostic. Tiiny is the first supported appliance — the hardware the fleet runs on — but nothing here requires one: a local server that speaks the OpenAI API is a target of the same kind, and a cloud provider is a target too. One distribution, one endpoint, one catalogue across all of it.

Standard library only. Python 3.9+.

---

## What It Does

| Capability | Mechanism |
|---|---|
| **Unified `/v1` Endpoint** | Standard OpenAI `/v1/chat/completions`, `/v1/embeddings`, `/v1/audio/speech`, `/v1/audio/transcriptions`, `/v1/images/generations` routes. Any OpenAI-compatible client can connect. |
| **Model Namespacing & Priority** | Models are addressed as `target/model` (e.g. `tiiny-a/Qwen/Qwen3.6-35B-A3B`) or as bare model IDs resolved by priority ranking. |
| **Capability Routing** | Omit the model name and requests route to configured defaults (e.g. embeddings to a 1024-dim `bge-m3`, TTS to local speech, image gen to local DiT). |
| **Automated Model Borrowing** | A Tiiny appliance serves only what is resident. When a request asks for a downloaded model, Uncommon Agency snapshots current residency, loads the specialist, serves the request, and restores the prior state. |
| **OpenRouter Target & Credits** | Exposes OpenRouter models (`openrouter/<slug>`). Polls account credit balances (`/api/v1/credits` via management key) with automatic fallback to per-key cap/usage monitoring (`/api/v1/key`). |
| **RAG — the Vault** | A knowledge base that runs on the appliance: corpora (OWASP cheat sheets, DevDocs, OSV), typed loads, retrieval, and subject→source attribution. The source registry records who put each document there and who may remove it. |
| **AMC Health Witnessing** | Probes host-side Agent Memory Commons subsystems (Engraphis SQLite memory, Obsidian vault indexing, and iDrive sandbox storage) without consuming appliance NPU cycles. |
| **MiniMax Quota & Auto-Switch** | Polls MiniMax Token Plan quota (`/v1/token_plan/remains` 5h & weekly windows). Proactively auto-switches to OpenRouter when quota is exhausted (<10%), and auto-recovers when the reset timer elapses. |
| **Transparent 429 Failover** | Intercepts HTTP 429 rate-limit errors and transparently retries completions through the cloud secondary (OpenRouter Gemini) without failing client requests. |
| **In-Flight Cloud Fallback Toggle** | Switch the gateway's secondary chat fallback and Hermes agent's delegation fallback between MiniMax (M3.1 Flash) and OpenRouter (Gemini 3.8 Flash) with a single click. |
| **Live Activity Telemetry** | Samples each appliance's own NPU status and reports idle / busy / offline, live compute load, active request count, and the reservation holding the box — kept separate from the NPU *memory* meter, which says what is resident rather than what is computing. |
| **Disk Capacity Awareness** | Reads the appliance's own storage breakdown to report total, used, and remaining bytes per target, plus the model-store and agent-app share. Disk is the second half of the capacity constraint, after NPU headroom, and it is often the binding one. |
| **Model Discovery & Placement** | `GET /mesh/find?q=` searches the complete store catalogue, scores models against the words of a request, then prices each placement — ready, load, un-reside (naming the model that must go), or download — with NPU headroom and disk free per target. |
| **Per-Target Pools** | `GET /mesh/pools` reports NPU capacity for every appliance target and never sums them into one figure, because a single total hides where the memory actually lives. |
| **Single-File Control Panel** | Responsive dark/light dashboard at `/ui` with zero external JS/CSS dependencies. Built from source via `python3 ui/inline.py`. |
| **Rendered Documentation** | `/mesh/readme` serves the project documentation parsed into styled HTML using an internal standard-library Markdown renderer. |

---

## Home and Away

The local-versus-cloud axis is a first-class distinction, and it has one name: **home** is your own hardware, **away** is someone else's. A Tiiny box, a workstation, a laptop — home. A cloud model host, a paid API — away.

The industry says public/private for roughly this axis, and "private" is overloaded: private cloud, private endpoint, private VPC, all different things. One axis, one word. The product says home and away, and this README is where that maps to the other vocabulary — everywhere else, public/private means the same split.

Home and away fail differently, which is why the distinction earns a name. Home has finite, *exclusive* capacity: an NPU pool that two agents can evict each other out of, and it costs nothing per token. Away is effectively unbounded and metered. An agent that silently burns cloud credits because nobody said which side to prefer is the exact failure this vocabulary exists to prevent.

---

## Modules

| Module | Does |
|---|---|
| **Router** | Target discovery, home/away preference, failover, model selection. |
| **Manager** | Holds and reservations, rate limits, entitlements, seat state. |
| **RAG** | The vault: corpora, typed loads, retrieval, subject→source attribution. |
| **Observability** | The agency ledger: requests, latency, spend, per-target health, and tokens per source. A month of history, kept as one append-only file per day. Traffic that sent no agent header is bucketed as **unattributed** rather than charged to whoever happens to be asking. |
| **Memory** | Pluggable memory backend, with Engraphis as the reference adapter. Reserved as its own distribution (`uncommon-agency-memory`), because memory already ships as a Hermes Agent Skill — a different distribution shape with its own lifecycle. |
| **Configuration** | Targets, keys, and the one resolver that decides where configuration lives. |

One distribution for v1. `uncommon-agency` ships all of them together: one version to bump, one artifact to publish, one install. The module names above are the product's vocabulary for its parts; the file names inside the package are the implementation's, and several of those still carry their older names in this release.

**Names in the wild.** Two unrelated products share vocabulary with this one, and a reader who knows either will assume an overlap that is not there. `agent-commons` (v0.5.0, Apache-2.0) is a *coordination* control plane for coding agents — leases, a relay, agent identity. This is an *inference* control plane: where agency is exercised, and who may exercise it. Separately, `agency` is an agent-integrated framework at v1.6.3. Neither is this product, and the distribution name keeps the word "agency" only because that is what the thing is for.

---

## Companion to Tiiny Model Routing

Uncommon Agency is the architecture and gateway companion to **[Tiiny Model Routing](../tiiny-model-routing/README.md)**:

- **The Model Router** (`tiiny-model-routing`) is a client-side delegation plugin for Hermes Agent. It analyzes a subagent's task shape and routes it to the optimal model tier (code, research, index, browser, general) while controlling thinking trace depth.
- **Uncommon Agency** is the server-side control plane that sits between the agent and the hardware. It allows the model router — which is single-URL by design — to address an entire fleet of appliances, local servers, and cloud fallbacks without hardcoding device IP addresses or juggling device tokens.
- **Two Boxes** (`tiiny-two-boxes`) addresses hardware provisioning and NPU co-residency budgets; Uncommon Agency provides the runtime traffic manager and visual control plane that drives them together.

---

## Source

The gateway ships with this family, so a reader can clone the repository and run it rather than re-implement it from the prose. The source tree is
[`src/`](./src/):

```
uncommon-agency/src/
├── gateway.py               # HTTP gateway server and route dispatcher
├── mesh.py                  # data models, target lifecycle, borrow transactions
├── activity.py              # live device activity sampler (load, reservations)
├── find.py                  # specialty-model discovery and placement engine
├── capabilities.py          # capability classification & embedding dimensions
├── devices.py               # per-device registry
├── config_paths.py          # one resolver for where configuration lives
├── reservations.py          # who has which appliance, and for how long
├── mesh_amc.py              # AMC host-side health witness
├── mesh_watchdog.py         # reservation watchdog
├── vault.py                 # knowledge-base client
├── vault_ingest.py          # on-box corpus refresh worker
├── vault_sources.py         # source registry: what is held, who may remove it
├── vault_catalog.py         # catalogue what an appliance already holds
├── vault_load.py            # asynchronous corpus load job
├── vault_upload.py          # managed document-inject path
├── mcp_server.py            # MCP stdio server over the vault
├── mdrender.py              # dependency-free Markdown to HTML parser
├── meshclient.py            # client request helper
├── minimax_quota.py         # MiniMax token plan quota client
├── openrouter.py            # OpenRouter credits client
├── selftest.py              # live estate validation (needs a live estate)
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
cd uncommon-agency/src
python3 test_find.py
python3 test_activity.py
```

`selftest.py` validates a live estate and needs the control plane running, so it is
shipped for reference rather than as a standalone check.

---

## Install

```bash
pip install "git+https://github.com/garciacionet-alt/AI_Articles#subdirectory=uncommon-agency"
```

That installs three commands:

| command | what it does |
|---|---|
| `uncommon-agency` | run the gateway, or `uncommon-agency --check` to validate the config |
| `uncommon-agency-doctor` | report what this machine can actually reach |
| `uncommon-agency-reserve` | see and take reservations on the appliances |

The gateway looks for its config in `~/.hermes/agent-commons/config.json`. An
existing deployment that still has `~/.hermes/mesh/` keeps working: the resolver
prefers the new directory when it exists, reads the old one when it does not,
and never moves or deletes either. To start from the example:

```bash
mkdir -p ~/.hermes/agent-commons
python3 -c "import uncommon_agency, pathlib; \
  pathlib.Path('~/.hermes/agent-commons/config.json').expanduser().write_text(
      pathlib.Path(uncommon_agency.__file__).parent.joinpath('config.example.json').read_text())"
$EDITOR ~/.hermes/agent-commons/config.json
uncommon-agency --check
uncommon-agency
```

## Quick Start

Or, from a clone, without installing anything:

```bash
cd uncommon-agency/src
cp config.example.json config.json
# Edit config.json with your local target endpoints and key environment variable names
export TIINY_MESH_CONFIG="$PWD/config.json"
python3 gateway.py
```

The gateway starts on `http://127.0.0.1:8767` and generates a bearer token in `~/.hermes/agent-commons/gateway_key`.

Run test completions:

```bash
# Chat completion through the control plane
curl -s http://127.0.0.1:8767/v1/chat/completions \
  -H "Authorization: Bearer $(cat ~/.hermes/agent-commons/gateway_key)" \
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
> uncommon-agency-doctor --add ollama --write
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

# Control Plane: Targets, Health & Capacity
GET  /mesh/targets             every target, health, latency, model counts
GET  /mesh/catalogue           complete catalog across all capabilities
GET  /mesh/models              every model, across targets
GET  /mesh/health              health summary
GET  /mesh/pools               NPU capacity per appliance target, never summed
GET  /mesh/npu/<target>        NPU memory headroom and utilization
GET  /mesh/activity            per-target idle/busy/offline, live load, reservations
GET  /mesh/ledger              a month of requests, tokens, and who asked (days=1..31)
GET  /mesh/storage             per-target disk capacity (total, used, remaining, breakdown)
GET  /mesh/storage/<target>    one target's disk capacity and breakdown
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

# RAG — the Vault
GET  /mesh/vault/status        what the vault holds, per box, and how current it is
GET  /mesh/vault/sources       the source registry: what is held, who may remove it
GET  /mesh/vault/discover      dry run: what an appliance already holds, classified
GET  /mesh/vault/capacity      how much room is left on an appliance
GET  /mesh/vault/attribute     which sources an answer came from, and whether tracked
GET  /mesh/vault/evict/preview what an eviction would remove
GET  /mesh/vault/job/<id>      one ingest or load job
POST /mesh/vault/catalog       write registry records for what the appliance holds
POST /mesh/vault/adopt         adopt a corpus as a subject
POST /mesh/vault/release       release a corpus
POST /mesh/vault/subject       set the subject for a corpus
POST /mesh/vault/load          start a corpus load
POST /mesh/vault/evict         evict sources from an appliance
POST /mesh/vault/retrieve      retrieve from a corpus
POST /mesh/vault/query         ask the vault a question
POST /mesh/vault/refresh       refresh a corpus from its upstream

# Configuration
GET  /mesh/config               the targets, defaults and policy as configured
POST /mesh/config               update the config
GET  /mesh/config/targets      the targets only
GET  /mesh/policy               routing policy map
POST /mesh/policy               update primary/secondary routing rules
GET  /mesh/config/policy        routing policy map
POST /mesh/config/policy        update primary/secondary routing rules
POST /mesh/config/policy/targets  update policy for one target

# Reservations - who has which appliance, and for how long
GET    /mesh/reservations      every live reservation: box, agent, purpose, time left
GET    /mesh/availability      per appliance: free, reserved (by whom, for how long), or busy
POST   /mesh/reservations      reserve one or more appliances, all-or-nothing
DELETE /mesh/reservations/<id> release a reservation early (add ?force=1 to override)

# Control Panel UI
GET    /ui                     single-file dashboard page
GET    /mesh/ui                aggregated status payload for the UI
GET    /ui/background          custom dashboard background image
POST   /ui/background          upload custom background
DELETE /ui/background          remove custom background
```

**What did not change.** The HTTP surface still answers on `/mesh/…` and the
agent header is still `X-Tiiny-Agent`. Both are wire contracts with deployed
clients, so they are unchanged in this release; the names that changed are the
product's, not the protocol's. The `TIINY_MESH_*` environment variables keep
their names too — they gain `AGENT_COMMONS_*` aliases that take precedence when
both are set, and the old names keep working.

---

## Reserving an Appliance

Two agents that both load models onto the same box evict each other. The
device has no opinion about this - it serves whoever asks - so the
coordination has to live above it, and the control plane is the natural place,
because it is the one thing every agent already talks to.

"Is this appliance busy?" and "has an agent claimed it?" are different
questions. A box can be idle between two of an agent's jobs, and in that
gap another agent will load a model onto it and evict the first agent's
resident model. That failure is quiet: the work does not error, it just
starts returning garbage or timing out.

So an agent can claim a box for a period, and the control plane will not route
other agents' work onto it.

```sh
uncommon-agency-reserve --list                              # what is free, and who has what
uncommon-agency-reserve --any --for 20m --task "reindex"    # take a free box
uncommon-agency-reserve --device tiiny-a --minutes 30     # take a named box
uncommon-agency-reserve --release <id>                      # give it back early
```

Three properties worth knowing:

- **All or nothing.** Asking for two boxes when one is taken gets you
  neither. Half a reservation is worse than none, because you do not know
  you have it.
- **A reservation expires.** It is a TTL marker, so an agent that crashes
  does not hold a box for ever. `--force` is the operator's way out when
  the holder is known to be gone.
- **Only home capacity.** The control plane also routes to local servers and
  cloud APIs. Neither is an exclusive finite resource, and promising
  exclusivity it cannot deliver would be a lie an agent then decides on.

**Identity, not authentication.** The agent name arrives in the
`X-Tiiny-Agent` header - it says *who*, not *whether to trust*. The gateway
key still says whether to trust. This protects a box from collisions
between cooperating agents, not from an adversary.

**Enforcement.** A reserved box is not offered to anybody but its holder,
and the refusal says who has it and how long is left, so the caller can
wait rather than give up:

```
the only Tiiny that can serve 'tiiny-a/Qwen3.6-35B-A3B' is reserved by another-agent for 891s
```

A request for a model that another box can serve is simply routed there.
Only a request the reserved box alone can serve is refused.

---

## Starting from One Appliance

One appliance is a complete deployment. The shipped `config.example.json` has one
appliance target enabled and every default pointing at it — chat,
embedding, ASR and image generation all resolve to that one box. The
target id is yours to choose: `tiiny-a` is what the example calls it,
and `uncommon-agency --setup` will ask you for the name you want.

**Scaling to several.** Add a second target, set `"enabled": true` on it,
point it at your second box's address, and give it its own `key_env`.
Nothing else changes. The boxes are then ranked by `priority`, and a bare model id
resolves to whichever one holds it.

**Adding local AI.** `ogad`, `ollama` and `lmstudio` are local servers on
your own machine, and they are optional — switched off in the shipped
config, because they are not always running. Turn one on by setting
`"enabled": true`, or let the doctor find it:

```sh
uncommon-agency-doctor                     # what is up, what is off, what breaks
uncommon-agency-doctor --add ollama        # find Ollama and offer to add it
uncommon-agency-doctor --enable ollama     # switch a configured target on
uncommon-agency-doctor --disable lmstudio  # switch one off
uncommon-agency-doctor --write             # save the changes
```

The doctor is the answer to the first question a newcomer has. It probes
every configured target, finds the local servers that are running but not
yet configured, and — the useful part — reports what each capability
*would* resolve to given what is actually up. A capability whose default
points at a target that is switched off, or installed but not answering,
is a hole that would otherwise only show up as a failed request.

## Deep Dive

- **[PATTERN.md](./PATTERN.md)**: Architectural pattern, local-first economics, NPU co-residency constraints, and failure recovery.
- **[IMPLEMENTATION.md](./IMPLEMENTATION.md)**: File-by-file implementation, code structure, testing suite, and configuration reference.
