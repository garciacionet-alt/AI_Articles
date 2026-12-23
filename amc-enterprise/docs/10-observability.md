# 10 — Observability

**This layer is not solved in this architecture.** The AMC has elements of
observability and considers observability architecturally, but there is no
actual observability layer, and this reference architecture does not invent
one. What follows states the requirement, credits the elements that exist,
evaluates candidate seams and suppliers against public documentation, and
poses the design question precisely. It heads
[12 — Open problems](12-open-problems.md). A complete solution must specify
this layer; specifying the requirement and the gap honestly is not the same
as having built it, and the distinction is load-bearing throughout.

## 1. Three things not to conflate

- **Audit** — the governed record: who asserted, who accessed, what
  superseded what. Semantic memory's claim-level provenance is the
  commons-core half of this (§06, §09) *[commons-core design principle;
  public Engraphis schema documents bi-temporal fields, `provenance`
  columns, and an `audit` table at file level
  ([schema.py](https://github.com/Coding-Dev-Tools/engraphis/blob/main/engraphis/core/schema.py),
  main branch as of 2026-12-23) [20]*.
  Audit is a correctness property.
- **Operational observability** — is the system healthy and economical:
  inference latency and token throughput, KV-cache hit rates, data-plane
  performance, accelerator utilization, cost per agent session. The worked
  example's vendors each expose pieces of this natively
  *[vendor-documented]*: WEKA's LWH Prometheus exporter (token-authenticated
  scrape endpoints; [export cluster metrics to Prometheus](https://docs.weka.io/monitor-the-weka-cluster/the-wekaio-support-cloud/export-cluster-metrics-to-prometheus),
  retrieved 2026-12-23), AMD SMI as the GPU monitoring surface
  ([AMD SMI documentation](https://rocm.docs.amd.com/projects/amdsmi/en/latest/),
  retrieved 2026-12-23), and vLLM `/metrics` (TTFT, per-output-token
  latency, KV-cache usage; [vLLM metrics](https://docs.vllm.ai/en/latest/serving/metrics.html),
  retrieved 2026-12-23).
- **Agent observability** — what the agents actually did: traces of
  reasoning steps and tool calls, memory reads and writes, retrieval
  quality, and where a wrong answer came from. This is the missing layer,
  and in a commons it matters most: shared memory written by many agents
  needs the same "who did what, and was it any good" visibility as a shared
  codebase.

Elements are not a layer. Provenance records, routing and ledger records,
and work records as a human-readable trace of work between agents are
elements *[commons-core]*; there is still no unified trace identity spanning
a request from harness through memory retrieval to inference and back, no
evaluation of retrieval or answer quality, and no alerting when an agent
begins writing garbage into the commons.

---

## 2. Requirement and seam

REQ-OBS-01: traces span harness, semantic memory, memory tree, KV-cache
layer, and inference under one correlation identity, with agent and
memory-object identity attached, exportable in OpenTelemetry-shaped form.
The interface is this architecture's to specify; the product is a partner's
to supply. The candidates below are therefore evaluated as seams, not
selected as a layer: none of them, on its own public documentation,
supplies the memory-operation semantics a governed commons needs (see
"The memory-span gap").

---

## 3. Candidate suppliers, as documented

All statements in this section are *[vendor-documented]* from the cited
public pages, retrieved 2026-12-23. Vendor documentation is a weaker source
class where undated (see [00 — Positioning](00-positioning.md)); product
status, licensing, and edition boundaries move, and must be re-checked at
selection time.

| Candidate | Trace model | OpenTelemetry | Self-host footprint | Licensing / gating |
|---|---|---|---|---|
| **Langfuse** | Observations under traces, grouped by session; ten observation types (below) | OTLP over HTTP/JSON and HTTP/protobuf at `/api/public/otel`; gRPC not supported | PostgreSQL + ClickHouse + Redis/Valkey + S3/blob; internet access optional | MIT core; project-level RBAC, audit logs, and data-retention policies in the Enterprise tier |
| **Arize Phoenix** | Spans under traces, grouped by session; OpenInference span kinds (below) | OTLP over HTTP (`/v1/traces`) and gRPC (`:4317`); built on OpenTelemetry/OpenInference | Documented SQL store is SQLite or PostgreSQL; can run without internet access, but the web interface sends basic usage analytics by default — telemetry off by configuration (`PHOENIX_TELEMETRY_ENABLED=false`), so air-gap is a configured posture, not the default | Server ELv2; client/OpenTelemetry/OpenInference Apache-2.0. Current docs: every feature free to self-host, including single sign-on, roles, and retention policies ([Arize Phoenix docs](https://arize.com/docs/phoenix), updated 2026-12-22, retrieved 2026-12-23) |
| **LangSmith** | Runs nested in a trace tree; seven `run_type` values (below) | OTLP endpoint (`/otel`, self-hosted `/api/v1/otel`); GenAI attributes mapped to run fields | Enterprise-plan add-on, licence key required; PostgreSQL + Redis/Valkey + blob storage, with ClickHouse or (from v0.17) SmithDB for traces/feedback | Self-hosting itself is gated to the Enterprise plan |
| **Datadog Agent Observability** | Nested spans; seven span kinds (below) | Ingests OpenTelemetry GenAI semantic conventions v1.37+ and OpenInference traces, with or without a Datadog Agent | No self-hosted or air-gapped backend is documented in Datadog's public material; ingestion endpoints (`api.datadoghq.com`) and span-ingestion metering require connectivity to Datadog's hosted SaaS control plane ([Datadog LLM Observability](https://docs.datadoghq.com/llm_observability/), retrieved 2026-12-23) | Commercial, metered by LLM spans ingested |
| **Grafana Tempo** | OpenTelemetry span tree, queried with TraceQL | Ingests OTLP (also Jaeger and Zipkin formats) | Trace data in object storage (S3-compatible, GCS, or Azure Blob; local filesystem for development); microservices mode additionally requires a Kafka-compatible queue as write-ahead log | Default licence AGPL-3.0-only, with named Apache-2.0 subtrees |

Sources: Langfuse observation types, OpenTelemetry endpoint, self-hosting
architecture, and self-hosted pricing
(<https://langfuse.com/docs/observability/features/observation-types.md>,
<https://langfuse.com/integrations/native/opentelemetry.md>,
<https://langfuse.com/self-hosting.md>,
<https://langfuse.com/pricing-self-host.md>); Phoenix span kinds,
configuration, and access control
(<https://arize.com/docs/phoenix/tracing/concepts-tracing/otel-openinference/span-kinds>,
<https://arize.com/docs/phoenix/self-hosting/configuration>,
<https://arize.com/docs/phoenix/settings/access-control-rbac>); LangSmith
run query API, OpenTelemetry tracing, and self-hosting
(<https://docs.langchain.com/langsmith/smith-api/runs/query-runs>,
<https://docs.langchain.com/langsmith/trace-with-opentelemetry>,
<https://docs.langchain.com/langsmith/self-hosted>); Datadog terms and
OpenTelemetry instrumentation
(<https://docs.datadoghq.com/llm_observability/quickstart/terms/>,
<https://docs.datadoghq.com/llm_observability/instrument/otel_instrumentation/>,
<https://docs.datadoghq.com/llm_observability/>); Tempo architecture and
licensing (<https://grafana.com/docs/tempo/latest/introduction/architecture/>,
<https://github.com/grafana/tempo/blob/main/LICENSING.md>).

The operational reading, stated conditionally: where the binding constraint
is the smallest self-hosted footprint inside the enterprise boundary,
Phoenix's documented single-SQL-store posture and Tempo's object-storage
posture are the leanest seams, with Tempo supplying trace storage and query
rather than agent-specific evaluation. Where the binding constraint is a
complete LLM-engineering surface (prompts, datasets, evaluation) under a
permissive core licence, Langfuse fits, at the cost of operating four
backing stores and routing gRPC emitters through a collector. LangSmith
fits where that ecosystem is already adopted and an Enterprise licence is
already held; its self-host footprint is the heaviest of the group.
Datadog fits where agent traces must land beside existing enterprise
telemetry, subject to the self-host verification above. A reader who
weights evaluation depth over footprint, or incumbent telemetry over
boundary control, will order these differently; the architecture's
requirement (REQ-OBS-01/02) is what any of them must be made to satisfy.

---

## 4. The memory-span gap

A finding, stated with its scope. **None of the evaluated platforms, and
not the upstream OpenTelemetry GenAI semantic conventions as sampled,
provides a distinct `memory` span, observation, or run type.** This is a
negative claim, and its evidence is enumerative: each cited page lists its
complete type vocabulary, and `memory` is absent from every list.

- **Langfuse** lists ten observation types: `event`, `span`, `generation`,
  `agent`, `tool`, `chain`, `retriever`, `evaluator`, `embedding`,
  `guardrail`. Its `retriever` is explicitly a read-only lookup ("only
  looks something up rather than changing state").
- **Arize Phoenix / OpenInference** documents eleven span kinds: `LLM`,
  `CHAIN`, `AGENT`, `TOOL`, `RETRIEVER`, `EMBEDDING`, `RERANKER`,
  `GUARDRAIL`, `EVALUATOR`, `PROMPT`, `DECISION`. A twelfth value,
  `UNKNOWN`, is a Phoenix fallback for unrecognised kinds and is
  explicitly not part of the OpenInference specification.
- **LangSmith** restricts `run_type` to seven values: `TOOL`, `CHAIN`,
  `LLM`, `RETRIEVER`, `EMBEDDING`, `PROMPT`, `PARSER`.
- **Datadog** supports seven span kinds: LLM, Workflow, Agent, Tool, Task,
  Embedding, Retrieval.
- **OpenTelemetry GenAI** (`gen_ai.operation.name`) lists nine well-known
  values — `chat`, `create_agent`, `embeddings`, `execute_tool`,
  `generate_content`, `invoke_agent`, `invoke_workflow`, `retrieval`,
  `text_completion` — and permits custom values where none applies. It
  also permits `gen_ai.tool.type = "datastore"`. The sampled registry page
  marks the GenAI attributes as moved to a dedicated semantic-conventions
  repository, so this vocabulary is evolving and must be re-sampled before
  it is treated as settled
  (<https://opentelemetry.io/docs/specs/semconv/registry/attributes/gen-ai/>).

The consequence is architectural, not cosmetic. In a governed commons,
memory reads and writes are the operations audit and evaluation most need
to distinguish — a superseding write, a quarantined write, a retrieval
that returned a restricted claim — yet every candidate forces them to be
multiplexed onto types designed for something else: `retriever`/`retrieval`
for reads, `tool` (optionally `gen_ai.tool.type = "datastore"`) for writes,
or a generic span. The type system of the telemetry layer therefore cannot
express the central distinction of the system it observes. That is a gap
in the current ISV and standards surface, not a reason to abandon the
seam; it is precisely the kind of interface this architecture must specify
and a partner must supply.

*[Proposed]* convention, to be validated in §11 rather than asserted here:
emit memory reads as retriever/retrieval spans and memory writes,
supersessions, and evictions as tool spans, in both cases carrying
structured attributes for operation, memory class (working, episodic,
semantic), commons subspace, and the governed claim or object identity —
never the restricted content itself (REQ-OBS-02). Whether the convention
should instead press for a first-class memory operation in the upstream
semantic conventions is an open question for the validation programme;
custom `gen_ai.operation.name` values are permitted, but a value no
backend renders distinctly buys little.

---

## 5. The design question

How does a single correlation identity follow work across harness, semantic
memory, memory tree, KV-cache layer, and inference — and how are memory
writes attributed in traces without leaking restricted content into the
telemetry itself? Observability data is a new exfiltration surface: a trace
that quotes the restricted document an agent retrieved has quietly copied
it into a second system with its own retention and access rules. REQ-OBS-02
requires telemetry to be governed to the standard of the material it
describes. Solving this — redaction, classification inheritance for traces,
evaluation without exposure, and attribution that survives delegated
delegated-agent execution (§09) — is the substance of the open problem, and this
architecture does not claim to have solved it.
