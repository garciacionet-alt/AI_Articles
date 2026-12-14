# Uncommon Agency on a Tiiny

A private, single-box pilot: one Uncommon Agency container on one Tiiny,
governing that Tiiny's own NPU.

This is the smallest useful instance of the product — a control plane
whose estate is a single appliance.

## What this is NOT

It is not the Mac gateway. The Mac gateway stays authoritative for the
full estate. This pilot proves the product can run *on* a Tiiny without
displacing anything the Mac already does.

## The boundaries that make this safe

- **Only UA objects are created**: one image, one container, one volume,
  one port. Nothing that belongs to TiinyOS is stopped, modified,
  removed, or pruned.
- **The pilot's port is 8770** — not 8767 (the product default and the
  Mac's) and not 8768 (the LAN gateway's). A collision would be the pilot
  knocking out the thing it is meant to prove.
- **The container gets resource limits**, so a runaway gateway cannot
  starve the inference server that is the actual point of the appliance.
- **Rollback removes UA objects and nothing else.** It is one command,
  written down below so it can be run without thinking.
- **No secrets in the image, the logs, or the handoffs.** Keys come from
  the operator's environment at run time.

## Step 0 — checkpoint 0 (read-only)

Before anything is built, run the feasibility check. It reads; it does
not change anything on the appliance.

```sh
# On the appliance, as its normal user over SSH:
./docker/checkpoint0.py            # human-readable
./docker/checkpoint0.py --json     # machine-readable
```

It answers seven questions:

| # | Question | Why it matters |
|---|---|---|
| 1 | What architecture? | The image is arm64. An armv7 box needs an arm32 base. |
| 2 | Is Docker present, and may this user use it? | If it needs root or a group change, that is a support consequence — the author's call, not a step. |
| 3 | How much space is free? | The image is 125 MB. The real constraint is NPU memory, and this does not touch it. |
| 4 | Is port 8770 free? | A collision is the pilot breaking something else. |
| 5 | Where does the volume live? | Decides whether the ledger survives a reboot. |
| 6 | Can the container reach the appliance's inference API? | If not, the pilot has nothing to govern. |
| 7 | What is the inference baseline? | So the pilot's impact is measured, not guessed. |

**If it prints "STOP", that is today's answer.** Each STOP line is a
decision for the author before anything is built.

## Step 1 — the config

The container never writes its config; the operator mounts it read-only.
Copy `config.example.json` and edit it for one box:

```json
{
  "targets": {
    "local": {
      "kind": "tiiny",
      "base_url": "http://127.0.0.1:8000/v1",
      "key_env": "TIINY_API_KEY",
      "priority": 10,
      "capabilities": ["chat"],
      "keep_resident": ["Qwen/Qwen4-35B-A3B"]
    }
  },
  "policy": {"chat": {"primary": "local"}}
}
```

**No `policy.chat.secondary` in the pilot.** With a secondary configured,
an upstream 429 sends the prompt to that provider. In a pilot whose whole
point is governing one local appliance, that is a prompt leaving the
building. The skill discloses this to agents, and the pilot should not
have one.

## Step 2 — build and run

```sh
cd docker
cp ../config.example.json ./config.json   # then edit it for one box
docker compose -f docker-compose.yml up -d --build
```

Four UA objects, and nothing else:

```sh
docker ps --filter name=ua-pilot          # the container
docker volume ls | grep ua-pilot          # the volume
docker images | grep uncommon-agency      # the image
```

## Step 3 — the proof

| Proof | How |
|---|---|
| The panel and API answer from the appliance | `curl http://127.0.0.1:8770/mesh/health` |
| An exact-pinned chat works | `curl -X POST http://127.0.0.1:8770/v1/chat/completions -H 'Content-Type: application/json' -d '{"model":"local/Qwen/Qwen4-35B-A3B","messages":[{"role":"user","content":"hi"}]}'` |
| Claims and reservations are visible | `curl http://127.0.0.1:8770/mesh/reservations` |
| The ledger records it | `docker exec ua-pilot-gateway cat /mesh/state/ledger/*.jsonl \| tail` |
| State survives a container restart | `docker restart ua-pilot-gateway` then check the ledger again |
| The pilot's cost is measured | Compare the inference baseline from checkpoint 0 with the same measurement while the pilot runs |

## Rollback

Removes UA objects and nothing else:

```sh
cd docker
docker compose -f docker-compose.yml down --volumes --remove-orphans
docker rmi uncommon-agency:0.10.26
```

**Never** `docker system prune`, `docker volume prune`, or
`docker image prune` on the appliance — those remove objects that are
not the pilot's.

## What this does NOT prove

- **A device reboot.** Docker alone does not prove that the container
  comes back after a reboot of the appliance. That is a separate,
  the author-approved test.
- **A TiinyOS upgrade.** Survival across an OS upgrade is a separate
  test, and it is the one that carries support consequences.
- **Production readiness.** A pilot is evidence for a decision, not a
  deployment.
