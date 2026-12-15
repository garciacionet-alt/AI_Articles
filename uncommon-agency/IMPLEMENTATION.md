# Uncommon Agency — Implementation Guide

This guide details the implementation of Uncommon Agency: module structure, configuration schema, testing commands, and deployment steps.

Standard library only. Python 3.9+.

---

## 1. Directory Structure

```
uncommon-agency/
├── src/
│   ├── gateway.py               # Main HTTP gateway server and route dispatcher
│   ├── mesh.py                  # Catalogue, target lifecycle, and borrow transactions
│   ├── capabilities.py          # Model capability classification & embedding dimensions
│   ├── config_paths.py          # One resolver for where configuration lives
│   ├── devices.py               # Per-device registry for multi-device management
│   ├── activity.py              # Live device activity sampler (compute load, reservations)
│   ├── find.py                  # Specialty-model discovery & placement engine (read-only)
│   ├── mesh_amc.py              # AMC host-side health witness (Engraphis, Obsidian, iDrive)
│   ├── mesh_watchdog.py         # Per-device holds, locks, status, and restore
│   ├── reservations.py          # Who has which appliance, and for how long
│   ├── vault.py                 # Knowledge-base client
│   ├── vault_ingest.py          # On-box corpus refresh worker
│   ├── vault_sources.py         # Source registry: what is held, who may remove it
│   ├── vault_catalog.py         # Catalogue what an appliance already holds
│   ├── vault_load.py            # Asynchronous corpus load job
│   ├── vault_upload.py          # Managed document-inject path
│   ├── mcp_server.py            # MCP stdio server over the vault
│   ├── openrouter.py            # OpenRouter credits client & key usage fallback
│   ├── minimax_quota.py         # MiniMax token plan quota client (5h rolling & weekly)
│   ├── mdrender.py              # Dependency-free Markdown to HTML parser
│   ├── meshclient.py            # Test and client request helper
│   ├── selftest.py              # Live estate validation script
│   ├── config.example.json      # Documented example configuration
│   ├── ui/
│   │   ├── index.html           # Compiled single-file Control Panel dashboard
│   │   ├── mesh-dashboard.css   # Dashboard stylesheet source
│   │   ├── mesh-dashboard.js    # Dashboard UI script source
│   │   └── inline.py            # Build script that inlines CSS/JS into index.html
│   ├── test_find.py             # Model finder & placement offline test (scoring, budgets, eviction)
│   ├── test_activity.py         # Activity monitor offline test (states, history, busy streaks)
│   ├── test_amc.py              # AMC health probe offline test
│   ├── test_mdrender.py         # Markdown renderer & XSS escaping test
│   ├── test_failover.py         # Explicit opt-in 429 failover test suite
│   ├── test_openrouter.py       # OpenRouter target & catalogue resolution test
│   ├── test_openrouter_credits.py # Credits client & caching offline test
│   ├── test_devices.py          # Per-device registry test
│   ├── test_cli_setup.py        # Setup wizard test
│   ├── test_pools.py            # Per-target NPU pool reporting test
│   ├── test_mesh_watchdog.py    # Holds, locks, status, and restore test
│   ├── test_reservations.py     # Reservation conflict test
│   ├── test_controller_locks.py # Mesh must see the router's hold on an appliance
│   ├── test_vault.py            # Vault client offline test
│   ├── test_gateway_vault.py    # The vault routes, over real HTTP
│   ├── test_vault_sources.py    # Source registry test
│   ├── test_vault_upload.py     # Managed upload path test
│   ├── test_vault_ingest.py     # Bulk finalize path test
│   ├── test_vault_catalog.py    # Appliance inventory catalogue test
│   ├── test_vault_load.py       # Asynchronous corpus load test
│   ├── test_vault_typed_load.py # One declared corpus type keeps one chunk shape
│   ├── test_vault_evict.py      # Eviction semantics: nothing left to evict
│   ├── test_ui_vault.py         # The Vaults tab reads the dashboard source
│   ├── test_ui_help.py          # Control Panel help text test
│   ├── test_plugin_sync.py      # The plugin the agent loads is the plugin a person edits
│   └── conftest.py              # Keeps pytest from importing the script files
└── uncommon_agency/              # The same code as an installable package
    ├── __init__.py
    ├── __main__.py              # python3 -m uncommon_agency
    ├── cli.py                   # The console entry point
    └── …                        # The modules above, laid out as a package
```

**The flat tree is the source of truth.** `src/` is hand-maintained; the
package directory is generated from it by the publish pipeline and is never
edited by hand, so the two published forms cannot drift apart.

---

## 2. Configuration (`config.json`)

Uncommon Agency reads its configuration from `~/.hermes/agent-commons/config.json`, or the path set in `TIINY_MESH_CONFIG`.

**One resolver, not four copies.** The configuration directory moved from
`~/.hermes/mesh/` to `~/.hermes/agent-commons/`, and thirteen modules used to
hardcode the old path independently — which meant they could and did disagree
about where the config lived. They now call one resolver, `config_paths.config_home()`:

- the new directory wins when it exists;
- the old directory is used when the new one does not;
- the new directory is returned when neither exists, so a fresh install creates the new one and never the old.

**Nothing is moved.** The old directory holds the gateway key, the device
registry, the source registry and the live reservation state. Moving a
directory that holds live credentials and live state is a cutover, and a
cutover on a running machine is how you get an incident. The old directory is
read, never written, and never deleted.

**The environment rule has the same shape.** Every `TIINY_MESH_*` variable has
an `AGENT_COMMONS_*` alias. The reader accepts either, with `AGENT_COMMONS_*`
taking precedence when both are set; the writer writes the new name. A missing
key variable reads as "no key", which looks exactly like an unreachable box —
so renaming those in place would have broken every deployment at once,
silently.

```json
{
  "defaults": {
    "chat": "tiiny-a/Qwen/Qwen3.6-35B-A3B",
    "embedding": "tiiny-a/Qwen/Qwen3-Embedding-0.6B",
    "asr": "tiiny-a/Qwen/Qwen3-ASR-1.7B",
    "image_gen": "tiiny-a/Qwen/Qwen3-Image-2.1"
  },
  "targets": {
    "tiiny-a": {
      "kind": "tiiny",
      "admin_url": "http://192.0.2.10",
      "base_url": "http://192.0.2.10/v1",
      "key_env": "TIINY_API_KEY",
      "priority": 10,
      "keep_resident": ["Qwen/Qwen3.6-35B-A3B"],
      "capabilities": ["chat", "vision", "embedding", "rerank", "asr", "tts", "image_gen"],
      "extra_body": {
        "chat_template_kwargs": { "enable_thinking": false }
      },
      "note": "the first appliance. One Tiiny is a working mesh."
    },
    "ollama": {
      "kind": "openai",
      "base_url": "http://127.0.0.1:11434/v1",
      "priority": 30,
      "capabilities": ["chat", "embedding"],
      "enabled": false
    },
    "minimax": {
      "kind": "openai",
      "base_url": "https://api.minimax.io/v1",
      "key_env": "MINIMAX_API_KEY",
      "models": ["MiniMax-M3", "MiniMax-M3.1-Flash"],
      "priority": 60,
      "capabilities": ["chat", "reasoning"],
      "note": "cloud - last in priority, and the only paid tier"
    },
    "openrouter": {
      "kind": "openrouter",
      "base_url": "https://openrouter.ai/api/v1",
      "key_env": "OPENROUTER_API_KEY",
      "models": [],
      "priority": 70,
      "capabilities": ["chat"],
      "note": "OpenRouter aggregated models"
    }
  },
  "policy": {
    "chat": {
      "primary": "tiiny-a/Qwen/Qwen3.6-35B-A3B",
      "secondary": "openrouter/google/gemini-3.8-flash"
    }
  },
  "vault": {
    "enabled": true,
    "default_box": "tiiny-a",
    "score_floor": 0.5,
    "embedding_model": "Qwen/Qwen3-Embedding-0.6B",
    "fast_mode": true,
    "subjects": {
      "subject-a": {
        "box": "tiiny-a",
        "corpora": ["owasp", "devdocs", "osv"],
        "expiry_days": 90
      }
    },
    "timeout": 300
  }
}
```

**A target is four things:** an id, a base URL, an optional credential, and a
*kind*. The kind decides what else it has.

| kind | catalogue | lifecycle | examples |
|---|---|---|---|
| `tiiny` | the appliance's **store** (`GET /api/v1/models/online_models`), not `/v1/models` — the latter lists only what is resident | download, start, stop, boot | a Tiiny appliance |
| `openai` | `/v1/models` | none | Ollama, LM Studio, Off Grid AI Desktop, a cloud API |
| `anthropic` | provider-specific | none | an Anthropic-style API |

| field | meaning |
|---|---|
| `base_url` | the OpenAI-compatible root every target speaks to |
| `admin_url` | the device admin root, for an appliance only |
| `key_env` | the **name** of an env var holding the credential; the value is never written into the config |
| `priority` | lower wins when a bare model ID is served by more than one target |
| `capabilities` | what this target can do at all — used to route a request that named no model |
| `keep_resident` | models to re-load after the appliance reboots. An appliance unloads everything on reboot; only declare this for a box whose loads are unattended |
| `extra_body` | merged into every request to this target. Appliances and Off Grid AI Desktop need thinking off, or they spend the whole token budget on reasoning |
| `boot` | the command that starts a stopped local server |
| `models` | an explicit model list, for a cloud target |
| `enabled` | `false` keeps a target configured but out of service |

**Defaults are capability → the target that serves it** when the caller does
not name a model. The embedding dimension is part of the contract: a RAG index
built against 1024-dim vectors breaks silently if the route shifts to a
384-dim model, so every embedding response carries its dimension.

**The `vault` block configures the RAG module.** A *subject* is what a vault RAG
system is for, and its name is yours to choose — there is no list of known
subjects, and a config with no `subjects` key at all still works: each box's
corpus list is read as one subject per corpus, named after the corpus.
`fast_mode` asks the appliance for its fast retrieval path, which skips the
chat model and answers from the vector store alone, so a retrieval does not
need a chat model resident and does not queue behind the appliance's own work.

---

## 3. Core Modules

### 3.1 Gateway Server (`gateway.py`)
Implements Python's `ThreadingHTTPServer`. Dispatches requests to the appropriate target, proxies streaming chat completions, handles model borrow lifecycle, and exposes management endpoints.

Key features:
- **Loopback Public Reads:** Informational endpoints (`/ui`, `/mesh/ui`, `/mesh/amc`, `/mesh/readme`, `/mesh/fallback`, `/mesh/openrouter/credits`, `/mesh/pools`, `/mesh/activity`, `/mesh/find`, `/mesh/storage`, `/mesh/health`, `/mesh/targets`, `/mesh/catalogue`, `/mesh/models`, `/mesh/policy`, `/mesh/config`) do not require bearer tokens, allowing browsers to render the dashboard seamlessly.
- **State Writes:** All state-modifying requests (`POST /mesh/policy`, `POST /mesh/lifecycle`, `POST /mesh/fallback`, `POST /mesh/reservations`, `POST /mesh/vault/*`) enforce bearer token validation.
- **Background Daemon Workers:**
  - `_restore_worker()`: Ensures required models are loaded on reboot if configured.
  - `_credits_worker()`: Periodically refreshes cached OpenRouter credit balances every 24 hours.

**The vault routes are not public reads.** `GET /mesh/vault/status` carries the
box addresses, and the vault is not a catalogue — so it takes a token like any
other state-bearing route.

### 3.2 Catalogue, Target Lifecycle and Borrow (`mesh.py`)
Implements `Target` and `Mesh` dataclasses. Manages model resolution and on-demand borrowing:

```python
def borrow(self, target: Target, model: str) -> dict:
    if target.kind != "tiiny":
        return {"needed": False, "was_resident": [], "ok": True}
    state = catalogue(target)
    running = [r["model_id"] for r in state["models"] if r.get("status") == "running"]
    if model in running:
        return {"needed": False, "was_resident": running, "ok": True}

    # Load requested specialist over appliance HTTP API
    r = self.lifecycle(target.id, model, "start")
    return {"needed": True, "was_resident": running, "ok": r.get("ok"), "status": r.get("status")}

def unborrow(self, target: Target, model: str, was_resident: list[str]) -> list[dict]:
    if target.kind != "tiiny":
        return []
    # Stop temporary specialist and restore prior incumbents
    self.lifecycle(target.id, model, "stop")
    for lost in was_resident:
        self.lifecycle(target.id, lost, "start")
```

`pools()` reports NPU capacity for every appliance target and **never sums
them into one figure**. Each appliance in the estate is its own pool, and a
client that knows the NPU footprint of a model can pick the right appliance
without a central aggregator — collapsing the pools into one would hide where
the memory actually lives.

### 3.3 OpenRouter Credits Client (`openrouter.py`)
Performs credit balance and limit monitoring with atomic file caching:
- Attempts `GET https://openrouter.ai/api/v1/credits` with `OPENROUTER_MANAGEMENT_KEY` to compute `balance = total_credits - total_usage`.
- If a management key is missing or returns `403 Forbidden`, falls back to `GET https://openrouter.ai/api/v1/key` using `OPENROUTER_API_KEY` to report `limit_remaining` and `usage`.
- Utilizes `mesh._ssl_context()` to guarantee certificate chain resolution across macOS Python runtimes.

### 3.4 MiniMax Quota Monitoring & Explicit Opt-In Failover (`minimax_quota.py` & `mesh.py`)
- **Quota Client:** Queries `GET https://api.minimax.io/v1/token_plan/remains` every 5 minutes to track 5-hour rolling and weekly remaining quota percentages and reset countdowns.
- **Advisory Only (No Auto-Switch):** When quota is exhausted, the worker logs a recommendation and surfaces status in the panel — it never silently mutates `policy.chat.secondary` without explicit operator consent.
- **Opt-In 429 Failover:** `policy.chat.secondary` defaults to empty (`none` / strictly local). Only when an operator explicitly opts into a cloud secondary will unpinned bare chat requests fail over on upstream HTTP `429` (disclosed with `failover_from`, `failover_to`, and `failover_reason` in `mesh_route` and the request ledger). Exact pins (`<target>/<model>`), intent placements, and local-only/private requests never fall back to cloud.

### 3.5 AMC Health Witnessing (`mesh_amc.py`)
Queries host-side memory subsystems and outputs status:
- **Engraphis:** Checks `engraphis.db` and WAL mtime. Returns `up` if written within 24h, `degraded` if older, or `down` if missing.
- **Obsidian:** Verifies the `Obsidian` application process and runs a bounded scan (up to 20,000 files / 3.0s ceiling) for the latest note mtime.
- **iDrive:** Checks volume mount points and `os.statvfs` capacity. Returns `not-configured` when unmounted.

### 3.6 Markdown Renderer (`mdrender.py`)
Transforms Markdown into clean HTML with zero dependencies. Escapes `<script>`, `&`, `<`, and `>` tags to prevent XSS while parsing headings, code blocks, lists, and tables into responsive HTML for `/mesh/readme`.

### 3.7 Activity Monitor (`activity.py`)
Samples each appliance's own `/api/v1/npu/status` on an interval and keeps a rolling history, so the gateway can say whether a box is **idle**, **busy**, or **offline** rather than reporting only what is resident.
- **Two numbers, deliberately separate.** NPU *memory* is how much of the pool the resident models have allocated; NPU *load* is how much the silicon is computing right now. A box with a 47% model loaded and nothing running reads 47% and is idle.
- **Busy detection.** `busy` when a request is in flight **or** utilisation is above 10%. The device reports 0.0% while idle and 75-97% during a generation, so the threshold sits in the wide empty middle.
- **Reservations attributed.** A hold says who *claimed* the box; the device says whether it is *actually working*. Both are reported, because a hold can be stale — written by an agent that has since died — and a busy box with no reservation is exactly the case worth seeing.
- **Busy streaks.** `busy_since` walks backward through the current contiguous busy streak, so it reports when the box *started* being busy, not when the newest sample arrived.

### 3.8 Model Finder (`find.py`)
Answers "which model can do this job, and what would it cost to run it?" by searching the **complete** store catalogue — not just the resident models an OpenAI-compatible `/v1/models` route lists.
- **Score and placement are separate outputs.** The score says how well a model fits the words of the request, matched against the device's own type, capabilities, description, tags, and recommendation rank. The placement says what it would cost to run it on each box.
- **Exact type matching.** Capability types are compared exactly, not by substring: `Image-Text-to-Text` is a vision-chat model and is not a `Text-to-Image` generator.
- **Two independent constraints.** NPU headroom and disk capacity are separate limits. A model can fit in NPU but have nowhere to live on disk, or fit on disk but require evicting a resident model.
- **The NPU budget is 95, not 100.** A co-resident set must sum to 95 or less, because residency carries runtime and KV-cache overhead that the declared NPU share does not show.
- **Eviction candidates are resident models only.** Stopping a merely *downloaded* model frees no NPU share, so only `running` models can be evicted, and the smallest non-generalist is preferred so the fallback stays resident as long as possible.
- **Read-only by construction.** The finder discovers and prices; it never downloads, stops, or makes a model resident.

### 3.9 The RAG module — the Vault (`vault.py`, `vault_*.py`, `mcp_server.py`)
The vault is a knowledge base that runs **on** the appliance, reached over SSH. The gateway is the client; the worker runs on the box.

- **Source registry (`vault_sources.py`):** what the mesh holds, and who may remove it. The registry is what makes a source trackable — who put it there, and whether it may be removed. Every record it writes is observed and unmanaged.
- **Catalogue (`vault_catalog.py`):** what an appliance already holds, sorted into corpora, memory and bulk data. The published solution ships an **empty** registry, because the product does not assume everybody wants the same corpus — but an appliance's vault is rarely empty when it arrives.
- **Discover (`GET /mesh/vault/discover`):** a **dry run** by default. It reads the appliance's inventory, classifies every source, and says what it would catalogue and what it would offer — without writing anything.
- **Load (`vault_load.py`):** the guarded asynchronous path that puts a corpus on an appliance. The typed-load rule is that one declared corpus type keeps one chunk shape, and a repeat load is refused rather than duplicated.
- **Attribution (`GET /mesh/vault/attribute`):** which sources an answer came from, and whether each is tracked. A hit with no registry record is reported unattributed, never guessed.
- **Eviction (`GET /mesh/vault/evict/preview`, `POST /mesh/vault/evict`):** preview is what would be removed; the POST is the removal. Records marked `removed` are excluded from corpus listings but retained, so a second apply is a no-op rather than a run of errors against sources that are already gone.
- **MCP (`mcp_server.py`):** the same vault exposed to a coding agent as three stdio tools — `vault_retrieve`, `vault_query`, `vault_status`. It is launched as `python3 -m uncommon_agency --mcp` and talks to the gateway over HTTP.

### 3.10 Configuration Resolver (`config_paths.py`)
One module answers "where does the configuration live" for the whole product. It holds the current directory name, the legacy one, the environment alias map in both directions, and the resolution rules described in §2. Every module that needs a path calls it, so the gateway and the CLI cannot disagree about the directory.

---

## 4. Testing Suite

The suites run standalone and need no appliance, no key file and no live gateway. The ones with a `__main__` block can be run directly; the whole tree also runs under pytest, where `conftest.py` keeps pytest from importing the files that are scripts.

```bash
# Test model discovery and placement: scoring, NPU budget, disk, eviction
python3 test_find.py

# Test activity sampling: states, reservations, history, busy streaks
python3 test_activity.py

# Test AMC health probes across mock directories
python3 test_amc.py

# Test Markdown parser and XSS escaping
python3 test_mdrender.py

# Test transparent in-flight HTTP 429 failover to secondary cloud target
python3 test_failover.py

# Test OpenRouter target configuration and model namespacing
python3 test_openrouter.py

# Test OpenRouter credits calculation and cache TTL (offline fixtures)
python3 test_openrouter_credits.py

# Test the per-device registry
python3 test_devices.py

# Test the setup wizard
python3 test_cli_setup.py

# Test per-target NPU pool reporting
python3 test_pools.py

# Test holds, locks, status and restore
python3 test_mesh_watchdog.py

# Test the vault client
python3 test_vault.py

# Test the managed upload path
python3 test_vault_upload.py

# Test the bulk finalize path
python3 test_vault_ingest.py

# Test one declared corpus type keeps one chunk shape
python3 test_vault_typed_load.py

# Test eviction semantics: nothing left to evict, no errors, records retained
python3 test_vault_evict.py

# Test the Vaults tab against the dashboard source
python3 test_ui_vault.py

# Test the Control Panel help text
python3 test_ui_help.py

# Test that the plugin the agent loads is the plugin a person edits
python3 test_plugin_sync.py

# Run end-to-end estate selftest against live hardware & cloud targets
python3 selftest.py
```

The suites that take an injectable transport and an injectable worker —
`test_vault.py`, `test_gateway_vault.py`, `test_vault_sources.py`,
`test_vault_catalog.py`, `test_reservations.py` and
`test_controller_locks.py` — run under pytest, because they are written as
test functions rather than scripts.

**The controller-lock suite matters more than it looks.** The mesh has to see
the hold the router takes on an appliance, or two agents believe they own the
same box.

---

## 5. Operations & UI Compilation

### Building the Single-File Dashboard
When editing `ui/mesh-dashboard.css` or `ui/mesh-dashboard.js`, regenerate `ui/index.html`:

```bash
python3 ui/inline.py
```

### In-Flight Fallback Toggling via API
To switch the gateway's secondary chat fallback and Hermes's delegation fallback:

```bash
# Switch to OpenRouter Gemini 3.8 Flash
curl -s -X POST http://127.0.0.1:8767/mesh/fallback \
  -H "Authorization: Bearer $(cat ~/.hermes/agent-commons/gateway_key)" \
  -H "Content-Type: application/json" \
  -d '{"target":"openrouter"}'

# Switch to MiniMax M3.1 Flash
curl -s -X POST http://127.0.0.1:8767/mesh/fallback \
  -H "Authorization: Bearer $(cat ~/.hermes/agent-commons/gateway_key)" \
  -H "Content-Type: application/json" \
  -d '{"target":"minimax"}'
```

### The Three Console Commands

| command | what it does |
|---|---|
| `uncommon-agency` | run the gateway; `--check` validates the config, `--setup` runs the interactive wizard, `--mcp` serves the vault over stdio |
| `uncommon-agency-doctor` | probe every configured target and report what is up, what is off, and what each capability would resolve to |
| `uncommon-agency-reserve` | list, take, and release reservations on appliances |

```bash
uncommon-agency --check                              # what does the config resolve to
uncommon-agency --setup                              # interactive setup
uncommon-agency-doctor --add ollama --write          # find Ollama, add it, save
uncommon-agency-doctor --enable ollama --disable lmstudio
uncommon-agency-reserve --list                       # what is free, and who has what
uncommon-agency-reserve --any --for 20m --task "reindex"
uncommon-agency-reserve --device tiiny-a --minutes 30
uncommon-agency-reserve --release <id>
```

### What Still Carries the Old Names

The rename was of the product, not the protocol. These names are unchanged in
this release, deliberately:

| thing | name | why |
|---|---|---|
| HTTP paths | `/mesh/…` | a wire contract with deployed clients |
| agent header | `X-Tiiny-Agent` | a wire contract with deployed clients |
| environment variables | `TIINY_MESH_*` | a contract with every deployment that exists today; `AGENT_COMMONS_*` aliases were added and take precedence |
| legacy config directory | `~/.hermes/mesh/` | read, never written, never deleted |
| internal module filenames | `mesh.py`, `mesh_amc.py`, `mesh_watchdog.py`, `tiiny_doctor.py`, `tiiny_reserve.py` | the rename is package-level; the rewrite is module-level, and the internal names were allowed to lag one release to keep the diff reviewable |
| the router plugin | `tiiny-model-routing`, `TiinyMeshRouter` | a separate Hermes product with its own blast radius |
