# Installing Uncommon Agency

Uncommon Agency is one Python package, pure standard library: there is
nothing to compile and no dependency to resolve on the target machine. It
installs three console commands:

| Command | What it is |
|---|---|
| `uncommon-agency` | the gateway, setup wizard, and agent-key administration |
| `uncommon-agency-doctor` | probe the config and every configured target |
| `uncommon-agency-reserve` | list, take, and release device reservations |

The doctor is a separate command; there is no `uncommon-agency doctor`
subcommand.

## Requirements

- Python 3.9 or newer
- **macOS or Linux/TiinyOS.**
  - **macOS**: Full control plane, LaunchAgent supervision, and native desktop app.
  - **Linux & Tiiny Appliances**: Zero-root standalone edge gateway (`uncommon-agency.pyz`) supervised natively under `systemctl --user` without requiring `sudo` or Docker.
- At least one inference target — a local AI device (a Tiiny appliance, for
  example), a local server such as Off Grid AI Desktop, Ollama, or LM
  Studio, or a cloud provider you reach over HTTPS.

## Install

### macOS (pip or venv)

```sh
python3 -m venv ~/.venvs/uncommon-agency
source ~/.venvs/uncommon-agency/bin/activate
pip install uncommon-agency
uncommon-agency --version
```

### Tiiny Appliances & Linux (Zero-Root Standalone)

For Tiiny owners without root or sudo access, Uncommon Agency runs natively in 100% user-space as a single-file executable (`uncommon-agency.pyz`) with zero external dependencies:

```sh
# One-line user install:
curl -fsSL https://raw.githubusercontent.com/garciacionet-alt/AI_Articles/main/uncommon-agency/scripts/install-tiiny.sh | bash
```

Or manually:
```sh
mkdir -p ~/.local/bin
curl -sSL -o ~/.local/bin/uncommon-agency https://raw.githubusercontent.com/garciacionet-alt/AI_Articles/main/uncommon-agency/dist/uncommon-agency.pyz
chmod +x ~/.local/bin/uncommon-agency
~/.local/bin/uncommon-agency --port 8770
```

Runs on port `8770`, communicates with the local NPU on `http://127.0.0.1:80/v1` or `http://127.0.0.1:1234/v1`, uses ~25 MB RAM, and is supervised under `systemctl --user` without touching root.

Install by package name, not by a versioned wheel filename, so this guide
does not go stale at the next release. `uncommon-agency --check-updates`
reports whether a newer release exists. `uncommon-agency upgrade` and
`uncommon-agency uninstall` also exist; read their help before running
either — this guide does not describe their scope.

## Configure the gateway

The easiest path is the interactive wizard:

```sh
uncommon-agency --setup
uncommon-agency --check
```

By hand: a fresh install keeps its configuration in
`~/.hermes/agent-commons/` (an existing legacy `~/.hermes/mesh/` is still
read when the new directory does not exist; nothing is moved for you), or at
the path in `AGENT_COMMONS_CONFIG` (legacy `TIINY_MESH_CONFIG`). A documented
example ships with the package:

```sh
mkdir -p ~/.hermes/agent-commons
cp "$(python3 -c 'import uncommon_agency, os; print(os.path.dirname(uncommon_agency.__file__))')/config.example.json" \
   ~/.hermes/agent-commons/config.json
"${EDITOR:-vi}" ~/.hermes/agent-commons/config.json
```

Start from the shipped example rather than this sketch — it carries the
full field set and commentary. Each target needs at least a name, a kind,
its URLs, and its capabilities. Keys are referenced
by environment-variable *name*, never inlined:

```json
{
  "targets": {
    "my-appliance": {
      "kind": "tiiny",
      "admin_url": "http://198.51.100.10",
      "base_url": "http://198.51.100.10/v1",
      "key_env": "TIINY_API_KEY",
      "priority": 10,
      "capabilities": ["chat", "vision"]
    }
  }
}
```

The address above is a documentation-range placeholder. Use the address of
your own appliance. The value of `TIINY_API_KEY` belongs in your environment
or env file — this guide deliberately shows no example value, not even a
fake-looking one.

## Run it

```sh
uncommon-agency                   # start the gateway on 127.0.0.1:8767
```

`--host`, `--port`, and `--config` override the defaults. The default bind is
loopback only. Binding beyond loopback is opt-in, removes every public read
(a key is then required for everything), and the gateway refuses to start
exposed without TLS unless plaintext LAN access is explicitly allowed; a
broken TLS configuration is refused, never silently downgraded.

The gateway prints its URL and a key *fingerprint*. The gateway key itself is
created on first use and written to `~/.hermes/agent-commons/gateway_key`
(mode `0600`) — read it from there, not from the log. That key is the master
key: keep it for the operator, and issue each agent its own scoped key
(below) instead of sharing it.

The control panel is at <http://127.0.0.1:8767/ui>. The OpenAI-compatible
base is `http://127.0.0.1:8767/v1`; the gateway's own routes (`/mesh/…`) hang
off the root, without the `/v1`.

```sh
curl -s http://127.0.0.1:8767/mesh/health
```

Health `ok` means the gateway loaded its config, not that any target is up —
check `/mesh/targets` for that. Chat completions need an explicit model id
from the catalogue (`/mesh/catalogue`); there is no default chat model, and
streaming (`stream: true`) is not supported.

**One routing behaviour to know before you point an agent at this:** if a
chat secondary is configured (`policy.chat.secondary`, readable at
`GET /mesh/policy`) and the chosen target returns upstream HTTP `429`, the
gateway re-sends the same prompt to that secondary — often a cloud target —
with no per-request consent check, even for an explicit model id. A
successful failover is marked `failover_from` in `mesh_route`, after the
prompt has left; a failed one still sent it. The gateway also retries a
transport failure once itself, so a completion is not at-most-once. If work
must stay local, leave the chat secondary unconfigured. The shipped agent
skill has agents check the policy before every chat request.

## Check the installation

```sh
uncommon-agency-doctor            # probe every configured target
uncommon-agency-doctor --json     # the same report, machine-readable
```

`--add ollama`, `--add ogad`, and `--add lmstudio` add a local server to the
config, `--enable`/`--disable` toggle a target, and `--write` saves the
change — without `--write` nothing is written.

## Issue an agent its own key

Scopes are independent (`route`, `read`, `reserve`, `admin`), `--scope` is
repeatable, and at least one is required:

```sh
uncommon-agency agent issue my-agent --scope route --scope read --scope reserve
uncommon-agency agent revoke my-agent
```

The key is printed once; the registry stores only a fingerprint. Identity in
the ledger comes from the verified key, not from a header the agent asserts.
A missing, unknown, revoked, or wrong-scope key is a `401` — there is no
`403` to debug.

## Share a device between agents

The reserve command talks to the gateway over HTTP and reads its key from
`TIINY_MESH_KEY` (or the `AGENT_COMMONS_KEY` alias) and its URL from
`TIINY_MESH_URL`; without a key in the environment these calls are `401`.
Put an issued key with `read` and `reserve` scopes in your secret
environment first — never paste the value into a shell command or a log:

```sh
: "${TIINY_MESH_KEY:?set TIINY_MESH_KEY to an issued key in your secret environment}"
uncommon-agency-reserve --list          # what is free, and who holds what
uncommon-agency-reserve --any --task "indexing the repo" --minutes 15
uncommon-agency-reserve --device my-appliance --for 1200 --task "indexing"
uncommon-agency-reserve --release <id>
```

`--for` is integer **seconds** (default 900); `--minutes` is the friendlier
spelling. A reservation has an owner, a deadline, and a reason, and it
expires on its own, so a crashed agent does not lock a device forever.

## The agent skill

The package ships a generic, harness-neutral skill under
`uncommon_agency/skill/` in the installed package:

- `skill/uncommon-agency/SKILL.md` — the canonical skill;
- `skill/AGENT-GUIDE.md` — a pointer and checklist for agents that read
  instruction files;
- `skill/ADAPTERS.md` — candidate harnesses; no installation location is verified yet.

```sh
# with the venv from the install step still active:
python3 -c 'import uncommon_agency, os; print(os.path.join(os.path.dirname(uncommon_agency.__file__), "skill"))'
```

Copy the `uncommon-agency/` skill directory where your harness looks for
skills and issue the agent its own key. Copying only that directory leaves
the guide and adapters behind; the skill alone is complete. A remote
gateway should be reached over HTTPS with verified trust (a verifiable
certificate, or fingerprint pinning against the fingerprint printed at
startup) — never by disabling TLS verification. This is beta and it is a document,
not an integration: there is no automated installer, no native plugin, and
no marketplace package, and no agent harness is claimed as supported yet —
every adapter row stays unverified until that harness has passed a recorded
end-to-end test.

## From source

```sh
git clone https://github.com/garciacionet-alt/AI_Articles
cd AI_Articles/uncommon-agency && pip install .
```

The flat source tree is under `uncommon-agency/src/` if you would rather read
or run the modules directly; the skill is at `uncommon-agency/src/skill/`.
