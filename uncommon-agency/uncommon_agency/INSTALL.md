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

For Tiiny owners without root or sudo access, Uncommon Agency runs natively in 100% user space as a hash-verified single-file executable (`uncommon-agency-0.10.31.pyz`) with zero external dependencies:

```sh
# One-line user install (downloads pinned release, verifies SHA-256 & version, configures systemd --user):
curl -fsSL https://raw.githubusercontent.com/garciacionet-alt/AI_Articles/main/uncommon-agency/src/scripts/install-tiiny.sh | bash
```

Or manually (pinning the release asset and verifying its SHA-256):
```sh
mkdir -p ~/.local/bin
curl -fsSL -o ~/.local/bin/uncommon-agency \
  https://github.com/garciacionet-alt/AI_Articles/releases/download/uncommon-agency-v0.10.31/uncommon-agency-0.10.31.pyz
chmod +x ~/.local/bin/uncommon-agency
~/.local/bin/uncommon-agency --version
~/.local/bin/uncommon-agency --port 8770
```

Runs on loopback port `8770`, targets the local Tiiny governed endpoint (`http://127.0.0.1:80/v1`, key referenced via `TIINY_API_KEY` in `~/.config/uncommon-agency/env`, mode `0600`), uses ~25–30 MB RAM, configures no cloud fallback by default, installs `uncommon-agency`, `uncommon-agency-doctor`, and `uncommon-agency-reserve` in `~/.local/bin/`, and is supervised under `systemctl --user` without root or Docker.

To obtain `TIINY_API_KEY`, copy your TiinyOS API / bearer token from TiinyOS Settings (or run `tiiny auth key --device-address <ip>` from the Tiiny CLI), paste it into `~/.config/uncommon-agency/env` (removing any leading `# `), and run `systemctl --user restart uncommon-agency.service`. To add more Tiinys or cloud targets interactively, run `~/.local/bin/uncommon-agency --setup --config ~/.config/uncommon-agency/config.json`. Because this install lives in user space, if a future TiinyOS upgrade wipes user space, simply re-run the one-line installer.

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

**Cloud fallback is explicit opt-in (`none` is the safe default):** prompts stay
strictly on local hardware unless you explicitly configure a chat secondary
(`policy.chat.secondary`, readable at `GET /mesh/policy` or in the Settings tab's
**Cloud Fallback** card). Even when a cloud secondary is opted in, it is only
used for unpinned bare chat requests after an upstream HTTP `429`: exact pins
(`<target>/<model>`), intent-placed requests, and local-only/private requests
(`local_only: true`, `privacy: "local"`, `X-Local-Only`) **never** fall back to
cloud. Every failover that does occur is disclosed with `failover_from`,
`failover_to`, and `failover_reason` in `mesh_route` and the request ledger. The
gateway also retries a transport failure once itself, so a completion is not
at-most-once.

## Check the installation

```sh
uncommon-agency-doctor            # probe every configured target
uncommon-agency-doctor --json     # the same report, machine-readable
```

`--add ollama`, `--add ogad`, and `--add lmstudio` add a local server to the
config, `--enable`/`--disable` toggle a target, and `--write` saves the
change — without `--write` nothing is written.

## Issue an agent its own key

Scopes are independent (`route`, `read`, `reserve`, `admin`, `panel`, `schedule`),
`--scope` is repeatable, and at least one is required (`schedule` is delegation-only
and is never granted by default; `panel` governs browser control-panel edits):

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

The package (and the standalone Tiiny `.pyz` ZipApp) ships a generic,
harness-neutral skill under `uncommon_agency/skill/`:

- `skill/uncommon-agency/SKILL.md` — the canonical skill;
- `skill/AGENT-GUIDE.md` — a pointer and checklist for agents that read
  instruction files;
- `skill/ADAPTERS.md` — candidate harnesses and honest verification status;
- `skill/CONFIGURING-OTHER-AGENTS.md` — manual setup notes for Cursor, Aider,
  OpenCode, OpenClaw, Goose, and Cline.

Export the skill directly from either a `pip` install or the zero-root Tiiny
`.pyz` executable (refuses to overwrite existing files unless `--force` is
passed):

```sh
# Writes <skills-dir>/uncommon-agency/SKILL.md (works on macOS, Linux, and Tiiny .pyz):
uncommon-agency skill export <skills-dir>

# Also export AGENT-GUIDE.md, ADAPTERS.md, and CONFIGURING-OTHER-AGENTS.md:
uncommon-agency skill export <skills-dir> --all
```

Place `uncommon-agency/` where your harness looks for skills and issue the
agent its own scoped key (`uncommon-agency agent issue my-agent --scope route --scope read`).
Exporting only `uncommon-agency/SKILL.md` leaves the companion guides behind;
the skill alone is complete. A remote gateway should be reached over HTTPS with
verified trust (a verifiable certificate, or fingerprint pinning against the
fingerprint printed at startup) — never by disabling TLS verification.

For **Hermes Agent**, automated provider setup is available via
`uncommon-agency hermes setup` (with `refresh`, `doctor`, and `remove`),
writing scoped `route`/`read` tokens to the profile `.env` and curated
catalogue models with `discover_models: false`. For other harnesses
(Cursor, Aider, OpenCode, OpenClaw, Goose, Cline), see
`CONFIGURING-OTHER-AGENTS.md` and `ADAPTERS.md` for honest per-harness
verification status (no harness beyond Hermes provider setup is claimed as
automatically installed).

## From source

```sh
git clone https://github.com/garciacionet-alt/AI_Articles
cd AI_Articles/uncommon-agency && pip install .
```

The flat source tree is under `uncommon-agency/src/` if you would rather read
or run the modules directly; the skill is at `uncommon-agency/src/skill/`.
