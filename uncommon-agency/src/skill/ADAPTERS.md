# Uncommon Agency skill — harness adapters

The canonical skill is `uncommon-agency/SKILL.md`. An adapter may only solve
discovery, installation location, and configuration for one harness; it must
not fork or restate the gateway contract. If the contract changes, it changes
in the canonical skill once.

**No harness is supported yet, and this file gives no installation
locations.** Locations and formats differ by harness and version, and none
has been verified for this skill, so guessing paths here would be a false
recipe. Every row is unverified until that harness passes the full
generic-skill scorecard: loads the guide without host-specific tools in the
skill itself, lists models and routes one bounded completion, reserves and
releases with the right holder observed during the hold, shows ledger
attribution from its issued key, handles a reserved device and a
cloud/secondary temptation cleanly with no reroute it chose, and keeps the key
and device addresses out of output and logs. Update a row only from a recorded
pass, naming the harness version and the exact install method tested.

The canonical frontmatter carries `name`, `description`, `version`, and
`license`; acceptance of every key is unverified in every candidate harness.
An adapter may need to strip or translate frontmatter, or generate a thin
wrapper from the canonical body — recorded as part of the tested method.

## Candidates (all unverified for this skill)

| Harness | Candidate to test | Status |
|---|---|---|
| Muse | Use the installed version's documented skill format; if it needs a wrapper, generate it from the canonical body and check it against the canonical file so the two cannot drift silently. | Unverified |
| OpenClaw | 2026.12.10: Native workspace skill install and discovery verified 2026-12-14; mock 26/26 twice; script-executed live Octo leg PASS (reservation, exact-pin completion, no failover, release, exact +1 ledger delta). Unprompted harness-agent probe NOT RUN — OpenClaw's brain could reach TiinyAnt. | Partial |
| MiniMax Code | Confirm the installed version's documented location and format, then copy the skill directory or point it at the agent guide, whichever that version supports. | Unverified |
| OpenHuman | Test the installed version's documented skill mechanism first, then an instruction-file pointer to `AGENT-GUIDE.md` only if documented; record which was discovered. | Unverified |
| Goose | 1.54.0: Native skills-directory discovery verified 2026-12-14; mock 26/26 twice; script-executed live Octo leg PASS (reservation, exact-pin completion, no failover, release, exact +1 ledger delta). Unprompted harness-agent probe NOT RUN — Goose's brain is cloud and no cloud spend was authorized. | Partial |
| Pi | Same: documentation first, no guessed paths. | Unverified |
| DeepSeek Harness | Same again: documentation first, fresh session, discovery proved before execution. | Unverified |
| Hermes | Install the canonical skill by the installed version's documented method, in a profile where any separate native integration cannot quietly do the work instead. The generic skill must not require native tools or paths. | Unverified — baseline only |

## Rules for turning a candidate into an adapter

1. Record the harness name, exact version, operating system, install
   location or pointer mechanism, and any wrapper files created.
2. Keep secrets in the harness's secret environment. An adapter must never
   embed a gateway key, a device address, or a machine-specific path in a
   shipped file.
3. A wrapper generated from the canonical skill must say so, name the
   canonical version it was generated from, and have a stated drift check
   (regenerate and diff, or a hash of the canonical body). Hand-maintained
   second copies of the gateway contract are not adapters.
4. Claim only what passed: for example, "tested with \<harness\> \<version\>
   using \<method\>", not a blanket support claim for every version or mode.
5. If a harness can only read plain instruction files, point it at
   `AGENT-GUIDE.md`, which points back to the canonical skill. Copying only
   the `uncommon-agency/` directory leaves the guide and this file behind;
   say so rather than leaving a dangling pointer.
