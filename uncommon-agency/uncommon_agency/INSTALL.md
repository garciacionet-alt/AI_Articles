# Installing Uncommon Agency and the Tiiny Agent Router

Both projects ship as Python wheels and source distributions. They are pure
standard library: there is nothing to compile, and no dependency to resolve
on the target machine.

| Project | Wheel | Console commands |
|---|---|---|
| Uncommon Agency | `uncommon_agency-0.5.0-py3-none-any.whl` | `uncommon-agency`, `uncommon-agency-doctor`, `uncommon-agency-reserve` |
| Tiiny Agent Router | `tiiny_mesh_router-2.2.0-py3-none-any.whl` | `tiiny-route`, `tiiny-ctl` |

## Requirements

- Python 3.9 or newer
- **macOS.** This is a macOS product today: the gateway, the panel, and the
  launcher are built for a Mac, and other platforms are not supported yet.
- At least one inference target on the same network - a local AI device
  (a Tiiny appliance, for example) with its API key in `TIINY_API_KEY`, or a
  cloud provider you reach over HTTPS
- (Optional) a local inference server you want the gateway to serve as well -
  Off Grid AI Desktop, Ollama or LM Studio

The gateway itself needs nothing else.

## macOS

```sh
python3 -m venv ~/.venvs/uncommon-agency
source ~/.venvs/uncommon-agency/bin/activate
pip install uncommon_agency-0.5.0-py3-none-any.whl tiiny_mesh_router-2.2.0-py3-none-any.whl
```

## Configure the gateway

The gateway reads its configuration from `~/.hermes/mesh/config.json`, or
from the path in `TIINY_MESH_CONFIG`. A commented example ships with the
package.

> The configuration directory keeps its current name in this release. A
> later release moves it to `~/.hermes/agent-commons/` and reads the old
> path when the new one is absent, so nothing has to move by hand.

```sh
mkdir -p ~/.hermes/mesh
cp "$(python3 -c 'import uncommon_agency, os; print(os.path.dirname(uncommon_agency.__file__))')/config.example.json" \
   ~/.hermes/mesh/config.json
$EDITOR ~/.hermes/mesh/config.json
```

Each target needs at least a name, an `admin_url` and a `base_url`. Keys
are referenced by environment-variable name, never inlined:

```json
{
  "targets": {
    "my-appliance": {
      "kind": "tiiny",
      "admin_url": "http://198.51.100.198",
      "base_url": "http://198.51.100.198/v1",
      "key_env": "TIINY_API_KEY",
      "priority": 10
    }
  }
}
```

The address above is a documentation-range placeholder. Use the address of
your own appliance.

Credentials are read from `~/.hermes/.env` (or the file named by
`TIINY_MESH_ENV`), so the key never has to be inlined in the config or
typed on a command line:

```
TIINY_API_KEY=<your key>
```

## Run it

```sh
uncommon-agency                   # start the gateway on 127.0.0.1:8767
```

The gateway speaks the OpenAI API, so anything that talks to OpenAI can
talk to it. It prints its URL and a key fingerprint; the key itself is
written to `~/.hermes/mesh/gateway_key` (mode `0600`) - read it from
there, not from the log.

Point a client at `http://127.0.0.1:8767/v1` and authenticate with that
key:

```sh
curl -s http://127.0.0.1:8767/v1/chat/completions \
  -H "Authorization: Bearer $(cat ~/.hermes/mesh/gateway_key)" \
  -H "Content-Type: application/json" \
  -d '{"model":"Qwen/Qwen3.6-35B-A3B","messages":[{"role":"user","content":"hello"}]}'
```

The control panel is at <http://127.0.0.1:8767/ui>.

**One routing behaviour to know before you point an agent at this:** if a
chat secondary is configured (`policy.chat.secondary`, readable at
`GET /mesh/policy`), the gateway sends the prompt to that secondary when the
primary target returns upstream HTTP `429` (rate limited). The secondary is
reached on that condition and no other: a target that is down takes its
request down with it, and `500`, `502` and `503` come back to the caller as
errors.

**If you want failover resilience and local-only privacy, point your
secondary at a local model.** A cloud secondary is a cloud model: the prompt
goes there when the primary is rate-limited, with no prompt-level consent
step. A secondary on another appliance or a local server gives you the same
resilience with the prompt staying on your own hardware. Set it with
`POST /mesh/policy` (`{"capability": "chat", "secondary": "<mesh_id>"}`) or
from the Routing tab of the panel. The shipped agent skill has agents check
the policy before every chat request and refuse an unconsented secondary.

## Check the installation

```sh
uncommon-agency-doctor            # probe every configured target
uncommon-agency-doctor --json     # the same report, machine-readable
```

The doctor checks the config, loads the credentials, probes each target and
reports what answered. `--add ollama`, `--add ogad` and `--add lmstudio`
add a local server to the config, and `--write` saves the change - without
`--write` nothing is written.

## Share a device between agents

A device serves one job at a time, so agents that share one need a way to
take turns:

```sh
uncommon-agency-reserve --list          # what is free, and who holds what
uncommon-agency-reserve --any --task "indexing the repo" --minutes 15
uncommon-agency-reserve --release <id>
```

A reservation has an owner, a deadline and a reason. It expires on its
own, so a crashed agent does not lock a device forever.

## Use the router

The router is a Hermes delegation backend: it picks which appliance or
local server should answer a given goal, and it can put a model back
afterwards.

```sh
tiiny-route --all                        # what each tier routes to
tiiny-route "index every file"           # what this goal routes to
tiiny-ctl status                         # what each appliance is running
```

The router is a Hermes delegation plugin. To register it with a Hermes
host, point the host's `config.yaml` at it:

```yaml
delegation:
  backend: tiiny-mesh-router
```

The plugin registers itself through the host's delegation provider, so it
only runs inside a Hermes agent.

## What is portable and what is not

Portable, and the same on every supported Mac:

- The gateway, its control panel, and every model it serves.
- The router's tier table and reasoning-mode control.
- The `tiiny-route` checker and the `tiiny-ctl` device controller.

Host-specific by design:

- The `tiiny` CLI binary, which `tiiny-ctl` falls back to, is a macOS
  arm64 binary. The HTTP device API is the primary path and needs no
  binary at all; the CLI fallback is only reached when the HTTP path is
  unavailable.
- The Hermes host itself supplies `agent.delegation_provider`, which the
  router plugin imports. Install the plugin into a Hermes host for
  `tiiny-mesh-router` to be used as a delegation backend.

## From source

```sh
git clone https://github.com/garciacionet-alt/AI_Articles
cd AI_Articles/uncommon-agency && pip install .
cd ../tiiny-model-routing && pip install .
```
