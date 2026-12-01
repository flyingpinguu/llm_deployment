# Northstar LLM deployment

A small FastAPI support assistant with an offline provider, an optional
OpenRouter model, a bounded TTL cache, concurrency controls, and masked traces.
The implementation lives in `app/`; `solution/` contains the original course
reference and `project-description.md` retains the assignment.

## Run locally

Use Python 3.13.17 or newer and uv 0.13.5 or newer.

```bash
uv sync --locked
cp .env.example .env
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

The default `MODEL_PROVIDER=dry` requires no API key or network access for
inference. It returns deterministic example answers for the four approved
support policies and declines other questions; it is a test double, not an LLM.
Open [the API docs](http://127.0.0.1:8000/docs) to try requests.

```bash
curl --fail http://127.0.0.1:8000/health
curl --fail http://127.0.0.1:8000/ready
curl --fail http://127.0.0.1:8000/generate \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"What evidence is required for a duplicate-payment refund?"}'
```

Repeat the generation request to see `cache_hit: true`, zero new tokens, and
zero cost. For live inference, set `MODEL_PROVIDER=openrouter`,
`OPENROUTER_API_KEY`, and `OPENROUTER_MODEL` in `.env`, then restart. Never
commit credentials. Tests explicitly disable dotenv and use offline providers.

## API contract

| Route | Behavior |
| --- | --- |
| `GET /health` | Process liveness; no provider call. |
| `GET /ready` | Configuration check; 503 for missing credentials or invalid controls. No provider call. |
| `POST /generate` | Typed generation response with text, model, usage, cost, cache flag, latency, and trace ID. |

Generation accepts `prompt` (1–2,000 characters, not blank), `temperature`
(0–1, default 0), and `max_tokens` (1–1,000, default 200). Unknown fields and
invalid inputs return 422 before provider usage. Configuration failures return
503, upstream errors return 502, and a queue/provider deadline returns 504.
The deadline covers waiting for a provider slot and calling the provider;
trace export and HTTP transport time are outside it.

`usage` reports tokens newly used by this request. Dry-mode counts are word
counts for testing, not tokenizer measurements. Live `cost_usd` is an estimate
only when both `PRICE_INPUT_PER_TOKEN` and `PRICE_OUTPUT_PER_TOKEN` are set for
the selected model; otherwise it is `null`. Dry responses and cache hits cost
zero. On provider failure, billed usage/cost may be unknown.

## Cache and capacity

The process-local cache holds at most `CACHE_MAX_ENTRIES` entries (default
1,024), expires them after `CACHE_TTL_SECONDS` (300), and evicts the least
recently used entry when full. Keys include provider, model, the approved policy,
prompt, temperature, and output limit. Expired entries are removed on lookup
or insertion; the entry limit bounds retained memory between requests.

`MAX_CONCURRENT_REQUESTS` (4) limits simultaneous provider calls. Requests
recheck the cache after acquiring a slot to reuse answers filled while waiting.
Simultaneous misses can still duplicate calls when multiple slots are free.
Use one worker and one instance for this exercise: each additional process
would have its own cache and concurrency limit. Restarting clears the cache.

## Docker and Render

Build from the repository root. The image uses the lock file and runs as an
unprivileged user. `.dockerignore` excludes environment files, tests, and traces.

```bash
docker build -f app/Dockerfile -t northstar .
docker run --rm --name northstar -p 8000:8000 -e MODEL_PROVIDER=dry northstar
```

Docker checks `/health`. `PORT` defaults to 8000 and can be set by the host.
For Render, create a Docker web service from this repository, leave the root
directory blank, select `app/Dockerfile`, and use `/health` as its health path.
`render.yaml` records the intended single-instance dry configuration. Set live
credentials only in the platform's environment settings. The hosted service
has not been verified by the local checks below.

## Tracing

By default, one JSON object per sampled request is written to
`app/generated/traces.jsonl`. Traces contain lengths instead of raw prompts or
answers, plus cache state, model, status, release, environment, measured queue
and provider times, token counts, and cost. `TRACE_SAMPLE_RATE` controls sampling
(default 1.0). Invalid requests are rejected before request tracing.

For Langfuse, set `TRACE_SINK=langfuse` and the credentials in `.env.example`.
The API's `trace_id` is used as the Langfuse trace ID. Root, cache, preparation,
and generation observations are exported after execution; their SDK span
durations describe export, while `queue_ms`, `provider_ms`, and `latency_ms`
contain measured application timings. Cache hits and queue-only failures have
no generation observation. File/export operations run outside the event loop;
export failures are logged without changing the generation HTTP status.
Pending SDK exports are flushed on graceful shutdown.

The `policy_keyword_heuristic` score is a vocabulary smoke check. It cannot
establish policy correctness or satisfy a substantive quality objective.
Trace delivery to Langfuse must be verified separately from HTTP success.

## Verify

```bash
uv run --locked pytest -q
uv run --locked ruff check app scripts
uv run --locked python scripts/evaluate.py --url http://127.0.0.1:8000
uv run --locked python scripts/load_test.py --url http://127.0.0.1:8000 \
  --requests 40 --concurrency 5
```

The evaluator runs the five shared cases (six requests including the repeat),
checks their expected terms, and reports cache evidence. Start a fresh dry
process/container before evaluating if you need cold-cache evidence. The load
probe cycles three prompts, measures HTTP status rather than answer quality,
and is a separate cache-heavy workload. See
[the deployment report](reports/deployment_report.md) for measured evidence and
remaining limits.
