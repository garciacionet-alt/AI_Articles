---
title: Tiiny Image Agency — Portability
type: reference
status: active
updated: 2026-11-07
---

# Portability — Running on a Second Machine

**What this is.** The Agency is an HTTP client of the appliance — the
app itself (the API, the CLI, the browser surface) is pure Python and
runs anywhere that can reach the device. What does not travel is the
vendor toolchain, because the vendor CLI is the only way to load a model
into NPU memory.

This document covers the findings that determine what can and cannot be
moved, the checks that established them, and the recipe for a second
machine.

---

## What travels, and what does not

The Agency is an HTTP client. The appliance is a network device. The app
itself — the API server, the CLI (`tis`), and the browser work surface —
is pure Python and runs on any machine with Python 3.11 and network
reach to the appliance.

**What does not travel is the vendor CLI.** The vendor CLI is the only
way to load a model into NPU memory: the appliance's management API has
no load, unload, or resident-set route. The CLI also requires a TTY,
and its `script` wrapper is platform-dependent:

| Platform | `script` invocation |
|---|---|
| Linux (util-linux) | `script -q -c "cmd" /dev/null` |
| macOS (BSD) | `script -q /dev/null` |
| BSD | `script -q /dev/null` |

A second machine needs the vendor CLI built for its platform, the right
`script` spell, and a lock that is not POSIX-only.

---

## The findings, and the checks that established them

### 1. The appliance has no load/unload/resident-set API

**Claim.** The appliance's management API exposes no route for loading,
unloading, or reading the resident model set.

**Check.** Every endpoint under `/api/v1/` was probed for model
management operations. No endpoint accepted a model name, a weight
path, or a load request. The `GET /api/v1/models/online_models` route
returns the store catalogue (models available in the store) but not the
appliance's resident set. The CLI is the only way to see or modify the
resident set.

**Consequence.** Any machine that wants to control model residency
needs the vendor CLI, or a future API addition.

### 2. The vendor CLI needs a TTY

**Claim.** The vendor CLI refuses to run without a terminal.

**Check.** Calling `tiiny load` from a non-interactive context returns
an error about the missing TTY. Wrapping the call in `script -q /dev/null`
(macOS/BSD) or `script -q -c "cmd" /dev/null` (Linux util-linux)
provides the required pseudo-terminal.

**Consequence.** The `script` wrapper is a hard dependency for the
Agency on any machine that controls residency.

### 3. The device hostname does not resolve to the appliance

**Claim.** The device hostname resolves to a loopback address on the
client machine because a local proxy answers on it — that is a property
of the client machine, not the appliance.

**Check.** Resolving the device hostname from a second machine (with the
proxy not installed) returned a different address. The appliance's own
APIs (both the OpenAI-compatible surface and the management API) answer
directly on its own IP address.

**Consequence.** Point the base URL at the device's own address on a
second machine, not at the forwarded proxy.

### 4. The hold, lock, and plan are per-machine files

**Claim.** The coordination files (`~/.hermes/tiiny-hold`,
`~/.hermes/tiiny-lock.json`, `~/.hermes/tiiny-plan.json`) coordinate
agents sharing one machine and nothing else.

**Check.** These files are local filesystem paths. A second machine
driving the same appliance cannot read or write them. The per-machine
files are a form of shared state for co-located agents, not for
cross-machine coordination.

**Consequence.** A second machine driving the same appliance needs
coordination the per-machine files cannot provide. The lock in the
primary skill handles the co-located case; cross-machine coordination
is outside the scope of the per-machine files.

### 5. The agent environment must be clean

**Claim.** When launched from an agent shell where other Python
environments are active, C-extension packages can fail with ABI
mismatches (e.g., `cannot import name 'ArgsKwargs'`).

**Check.** Running the CLI or server with a full environment
containing multiple Python paths produced the ABI mismatch. Running
with a sanitized environment (`env -i HOME="$HOME" USER="$USER"
PATH=...`) avoids the issue.

**Consequence.** Always run `tis` and `tis serve` with a clean
environment:

```bash
env -i HOME="$HOME" USER="$USER" PATH="/path/to/tis/bin:/path/to/cli/bin:/usr/bin:/bin:/usr/sbin:/sbin" tis <command>
```

When targeting a specific appliance directly by IP (bypassing the
TiinyOS desktop forwarder), provide `TIINY_HOST`, `TIINY_BASE_URL`,
and the device's bearer variable into the clean environment.

---

## The recipe

To run the Agency from a second machine:

1. **Install Python 3.11** and the Agency's Python dependencies. The
   app itself is pure Python — no native extensions beyond the standard
   HTTP client.

2. **Install the vendor CLI** built for your platform, with the correct
   `script` wrapper. This is the only non-Python dependency.

3. **Point the base URL** at the device's own network address. The
   vendor hostname resolves to loopback on a proxied client — that is
   a local property, not an appliance property. Use the appliance's
   own address.

4. **Sanitise the environment** before every `tis` or `tis serve` call
   (see Finding 5 above).

5. **Expect no cross-machine locking.** The per-machine files (hold,
   lock, plan) coordinate only co-located agents. If multiple machines
   drive the same appliance, they share only the NPU pool — and a model
   load on one machine evicts whatever is resident, regardless of which
   machine did it.

---

*The appliance's catalogue moves, model prices change, and new models
appear. Run `tis models` for the live table, and `tiiny status` for the
live NPU state.*
