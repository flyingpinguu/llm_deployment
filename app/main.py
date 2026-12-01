"""Northstar's HTTP API. Run with: uv run uvicorn app.main:app --port 8000."""

import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException

from app import config, tracing
from app.cache import TTLCache, make_key
from app.models import GenerateRequest, GenerateResponse, Usage
from app.provider import SYSTEM_PROMPT, Provider, build_provider

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    await asyncio.to_thread(tracing.flush)


app = FastAPI(title="Northstar support assistant", lifespan=lifespan)
provider: Provider | None = build_provider()
# Keep liveness available for invalid ranges; readiness/generation reject them.
cache = TTLCache(max(1, config.CACHE_TTL_SECONDS), max(1, config.CACHE_MAX_ENTRIES))
llm_slots = asyncio.Semaphore(max(1, config.MAX_CONCURRENT_REQUESTS))


def require_ready() -> None:
    errors = config.configuration_errors()
    if errors:
        raise HTTPException(status_code=503, detail=errors)


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness never depends on credentials, provider calls, or trace delivery."""
    return {"status": "healthy"}


@app.get("/ready")
def ready() -> dict[str, str]:
    """Check local configuration without spending provider quota."""
    require_ready()
    assert provider is not None
    return {"status": "ready", "provider": config.PROVIDER, "model": provider.model}


async def record_trace(trace: tracing.Trace) -> None:
    # File I/O and cloud export must not block the event loop or change HTTP status.
    await asyncio.to_thread(tracing.record, trace)


@app.post("/generate", response_model=GenerateResponse)
async def generate(request: GenerateRequest) -> GenerateResponse:
    require_ready()
    assert provider is not None
    started = time.perf_counter()
    trace_id = uuid.uuid4().hex
    key = make_key(
        provider.model, request, provider=config.PROVIDER, policy=SYSTEM_PROMPT
    )
    result = cache.get(key)
    cache_hit = result is not None
    queue_ms = provider_ms = 0.0
    provider_called = False

    if result is None:
        queued = time.perf_counter()
        try:
            # This deadline includes queueing: overload cannot wait indefinitely.
            async with asyncio.timeout(config.REQUEST_TIMEOUT_SECONDS):
                async with llm_slots:
                    queue_ms = (time.perf_counter() - queued) * 1000
                    # An earlier request may have filled the cache while we waited.
                    result = cache.get(key)
                    cache_hit = result is not None
                    if result is None:
                        provider_called = True
                        call_started = time.perf_counter()
                        try:
                            result = await provider.generate(request)
                            if not result.text.strip():
                                raise ValueError("Empty provider response")
                        finally:
                            provider_ms = (time.perf_counter() - call_started) * 1000
                        cache.set(key, result)
        except Exception as error:
            if not provider_called:
                queue_ms = (time.perf_counter() - queued) * 1000
            timed_out = isinstance(error, TimeoutError)
            await record_trace(
                tracing.Trace(
                    trace_id=trace_id,
                    status="error",
                    latency_ms=(time.perf_counter() - started) * 1000,
                    cache_hit=False,
                    model=provider.model,
                    input_tokens=0,
                    output_tokens=0,
                    cost_usd=None,
                    prompt_chars=len(request.prompt),
                    output_chars=0,
                    quality_score=None,
                    queue_ms=queue_ms,
                    provider_ms=provider_ms,
                    provider_called=provider_called,
                    error_type="timeout" if timed_out else "upstream_failure",
                )
            )
            if timed_out:
                raise HTTPException(
                    status_code=504, detail="Generation deadline exceeded"
                ) from error
            # Avoid logging upstream exception text, which can include customer input.
            logger.warning("Provider call failed: %s", type(error).__name__)
            raise HTTPException(
                status_code=502, detail="LLM provider unavailable"
            ) from error

    assert result is not None
    # Usage always describes THIS request, including zero new tokens on cache hits.
    usage = Usage() if cache_hit else result.usage
    cost = request_cost(usage, cache_hit)
    latency_ms = (time.perf_counter() - started) * 1000
    await record_trace(
        tracing.Trace(
            trace_id=trace_id,
            status="ok",
            latency_ms=latency_ms,
            cache_hit=cache_hit,
            model=result.model,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cost_usd=cost,
            prompt_chars=len(request.prompt),
            output_chars=len(result.text),
            quality_score=quality_score(result.text),
            queue_ms=queue_ms,
            provider_ms=provider_ms,
            provider_called=provider_called,
        )
    )
    return GenerateResponse(
        text=result.text,
        model=result.model,
        usage=usage,
        cost_usd=cost,
        cache_hit=cache_hit,
        latency_ms=latency_ms,
        trace_id=trace_id,
    )


def request_cost(usage: Usage, cache_hit: bool) -> float | None:
    if cache_hit or config.PROVIDER == "dry":
        return 0.0
    if config.PRICE_INPUT_PER_TOKEN is None or config.PRICE_OUTPUT_PER_TOKEN is None:
        return None
    return (
        usage.input_tokens * config.PRICE_INPUT_PER_TOKEN
        + usage.output_tokens * config.PRICE_OUTPUT_PER_TOKEN
    )


def quality_score(answer: str) -> float:
    """Vocabulary heuristic only; this does not establish correct policy advice."""
    policy_words = [
        "receipt",
        "transaction",
        "identity",
        "reset",
        "privacy",
        "human review",
        "status page",
        "confirmed",
        "cannot confirm",
    ]
    return 1.0 if any(word in answer.lower() for word in policy_words) else 0.3
