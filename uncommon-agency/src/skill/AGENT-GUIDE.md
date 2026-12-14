# Uncommon Agency — agent guide

For agents that read instruction files rather than skills: read
`uncommon-agency/SKILL.md` beside this file in full before touching the
gateway, and follow it as the contract. Ignore only its YAML frontmatter if
your harness has no use for it; the body is harness-neutral. This guide is a
pointer and checklist, not a second copy of the contract — if the two ever
seem to disagree, the skill wins and the mismatch should be reported. If only
the `uncommon-agency/` directory was copied, this guide and `ADAPTERS.md` were
left behind; the skill alone is complete, but do not follow a dangling pointer.

## Checklist

- [ ] I have my own scoped issued key in the environment (`TIINY_MESH_KEY`,
      or its `AGENT_COMMONS_KEY` alias), sent only as a Bearer header, never
      printed, logged, or put in a URL. I never disable TLS verification.
- [ ] I normalised the gateway URL to its root (default
      `http://127.0.0.1:8767`, trailing `/v1` removed, no credentials/query).
- [ ] I checked `/mesh/health`, then `/mesh/targets` with a generous read
      timeout — health `ok` alone does not mean any target is up.
- [ ] I chose from `/mesh/catalogue`: target `up`, `routable` true, `"chat"`
      in `capabilities`, `runnable` not `false`, resident preferred, exact
      `mesh_id` copied whole. Vision-only is not chat.
- [ ] Default-deny: any non-Tiiny target is possibly paid/off-box unless the
      operator or task named that exact target. I never guess from kind/name,
      and I never choose a fallback myself.
- [ ] Before every chat request I read `/mesh/policy` **and** `/mesh/health`. On an upstream `429`
      the gateway can re-send the prompt to a configured `policy.chat.secondary`, so I proceed only
      if it is empty or that exact secondary is consented to as a pinned catalogue `mesh_id` (a bare
      target/model secondary is refused, and `route.target` must match it). **The one exception is
      an exact pin** — the checked catalogue `mesh_id` — on gateway **0.10.24 or later**: that
      gateway refuses a pinned `429` without calling the secondary, so the pin may proceed, and I
      verify afterwards that `mesh_route` names the intended target and model and carries no
      `failover_from`. A version I cannot read or parse fails closed, as does any unqualified
      request. Local-only/sensitive work also has operator
      confirmation that no secondary is or will be configured during the job.
- [ ] I checked `/mesh/availability` even for plain inference (offline can
      read `free`; `busy` is not a refusal), ignoring and never reporting any
      device address. For managed work I reserved one device with a TTL that
      covers the worst case and will release in a `finally` path.
- [ ] My completion names the explicit `mesh_id`, does not set
      `stream: true`, invents no metadata or job fields, sets `max_tokens` of
      at least 512, and uses at least 600 seconds if a load is possible.
- [ ] I will not blind-retry a completion (the gateway may already have
      retried, re-run, or failed over); only a `503` loading response gets one
      bounded retry. I verified `mesh_route`, including any `failover_from`,
      inside the reservation.
- [ ] I kept the reservation response, `mesh_route`, release result, and any
      ledger aggregate delta as evidence, redacting addresses and raw bodies.
- [ ] I made no direct-to-device call, downloaded or lifecycle-changed no
      model, and force-released nothing.

If any box cannot be checked, stop and report why instead of improvising
around the gateway.
