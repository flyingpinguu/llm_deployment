# Local deployment report

## Decision and scope

The app is ready for an offline demonstration. Live-model behavior, hosted
performance, and cloud trace delivery still require verification before a
production decision. The measurements below were collected on 2026-12-01
against a local Docker container using `MODEL_PROVIDER=dry`; no inference
provider quota was used.

## Architecture and configuration

One unprivileged Uvicorn process exposes FastAPI on port 8000. A process-local
LRU/TTL cache holds up to 1,024 entries for 300 seconds. A semaphore permits four
provider calls; a 30-second deadline includes queueing and provider execution.
The cache includes every request parameter plus provider, model, and policy
context in its key. One worker/instance keeps these limits predictable for the
exercise. Multiple instances would each have independent limits and caches,
which can increase total provider concurrency and duplicate calls.

The image uses Python 3.13.17, uv 0.13.5, and `uv.lock`, with `app/Dockerfile`
as its build definition. The checked image ID was
`sha256:5ef46c8c1e8d6b80dfaa6d612d5a7b30d3f48d15632d8aa851062861c236e7d1`.
The container ran as UID 1000, and Docker reported its health as `healthy`.
Release metadata was `local-validation`, environment `development`, and model
`dry-model`. The implementation is included in the repository commit that
introduces this report; no hosted revision or Render URL was verified.

```bash
docker build -f app/Dockerfile -t northstar:llm-deployment .
docker run --rm -d --name northstar-llm-check \
  -p 127.0.0.1::8000 -e MODEL_PROVIDER=dry \
  -e LANGFUSE_RELEASE=local-validation northstar:llm-deployment
docker port northstar-llm-check 8000/tcp
```

The mapped host port was 53662 for functional checks and 53709 after restarting
for the load run. Use the port printed by Docker when reproducing these checks.
`GET /health` and `GET /ready` both returned 200. No secrets were supplied to
the container. `render.yaml` documents an intended single-instance Docker
service, but that deployment remains untested.

## Functional evidence

A new container started with an empty cache. Run:

```bash
uv run --locked python scripts/evaluate.py --url http://127.0.0.1:53662
```

| Shared case | HTTP results | Cache flags | Expected-term check |
| --- | --- | --- | --- |
| `refund_supported` | 200, 200 | miss, hit | receipt + transaction |
| `account_access` | 200 | miss | identity + reset |
| `privacy_handoff` | 200 | miss | privacy + human review |
| `incident_status` | 200 | miss | confirmed + status page |
| `unsupported_policy` | 200 | miss | cannot confirm + approved policy |

All six HTTP requests passed the expected-term check. The repeated refund
response reported zero new input/output tokens and zero cost. Its trace ID
was `5b8051ff03b04177874f3f76d996d28e`; the initial miss was
`3f26adf0e1384e669cd7a3fba3f0b407`. The six JSONL traces confirmed five dry
provider calls and one cache hit, totaling 39 input and 41 output word counts.
These dry-provider counts are not measured LLM tokens. Total provider cost was
USD 0 because inference was offline.

Mean expected-term coverage was 1.0 across six successful responses. This
checks deterministic example vocabulary; substantive answer quality is **not
measured**. It cannot establish the assignment's mean-quality target of 0.8.

## Load evidence and objectives

The container was restarted before this separate workload, leaving the cache
cold. The supplied probe cycles three synthetic prompts with 40 attempts and
up to five requests in flight. It checks HTTP status rather than policy advice.

```bash
docker restart northstar-llm-check
docker port northstar-llm-check 8000/tcp
uv run --locked python scripts/load_test.py --url http://127.0.0.1:53709 \
  --requests 40 --concurrency 5
```

| Metric | Observed value | Objective | Interpretation |
| --- | --- | --- | --- |
| Successful HTTP attempts | 40/40 | — | All returned 2xx. |
| Attempt/success throughput | 540.25 requests/s | — | Local, dry, cache-heavy only. |
| Mean HTTP latency | 4.35 ms | — | Includes response serialization/export work. |
| p95 HTTP latency | 11.50 ms | ≤ 2,000 ms | Pass for this local workload. |
| HTTP/transport error rate | 0.00% | ≤ 2% | Pass for this local workload. |
| Mean substantive quality | Not measured | ≥ 0.8 | Unverified. |
| Hosted latency/error rate | Not tested | Same objectives | Unverified. |

The probe computes p95 using nearest rank: sorted latency at
`ceil(40 * 0.95) - 1`. It includes all attempts, including failures if any.
Error rate divides failed HTTP or transport attempts by all attempts. The load
traces showed three provider calls and 37 cache hits (92.5%). This workload
provides no evidence of live-provider throughput or cold-start latency.

## Failure analysis and observability

A separate TestClient probe replaced the provider with an asynchronous fake
that raises `RuntimeError`. It returned HTTP 502 and recorded trace
`09f26ba81e994ccfb7ad8b0f9c6ebf25` with `status=error`,
`provider_called=true`, `error_type=upstream_failure`, and
`quality_score=null`. `queue_ms` was about 0.017 ms and `provider_ms` about
0.002 ms, locating the simulated failure after capacity acquisition. Unknown
failure cost was recorded as `null`; failures were not quality samples.
The corresponding reproducible regression check is:

```bash
uv run --locked pytest app/tests/test_app.py::test_upstream_failure_returns_502 -q
```

Additional regressions cover queue-only timeout without a provider call,
provider cancellation and subsequent capacity reuse, cache expiry/eviction,
readiness failures, and exporter failure isolation. Request traces store text
lengths, not customer text. Sampling is 100% for these checks. Configuration,
model, trace IDs, lengths, and metrics still need appropriate retention and
access controls for a real deployment; cached answers remain in process memory.

The Langfuse SDK contract is tested with a fake client for trace-ID correlation,
generation spans, and omission of a generation on cache hits. Actual cloud
delivery has not been tested. Observations are reconstructed after execution;
use the measured queue/provider/request fields, rather than exporter span
durations, when investigating latency. A high queue time suggests local
capacity pressure; a high provider time points toward the upstream boundary.

## Verification and next experiments

`uv run --locked pytest -q` passed 105 tests covering the application and
original reference solution. Ruff and the application's type checks passed.
The container build, liveness, readiness, functional requests, masked JSONL
traces, and load probe were verified locally.

Three changes/experiments take priority before production approval:

1. Evaluate a chosen live model against a policy-specific correctness rubric,
   including unsupported and adversarial prompts. Configure that model's price
   rates and verify usage, cost, failure behavior, and Langfuse delivery.
2. Add access and quota controls before exposing paid inference, then measure
   hosted cold starts and load against the same objectives.
3. If scaling beyond one process, introduce a shared bounded cache and
   duplicate-request coordination, and repeat saturation/expiry tests.

Missing credentials or invalid local settings should fail readiness. An
upstream outage should fail the affected generation request while leaving
liveness available. The next experiment that could change the current
recommendation is a hosted dry-provider run plus verified cloud traces,
followed by a small, scored live-model evaluation.
