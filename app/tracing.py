"""Point 4: observability. After each request we record one trace:

    request (root span)          <- latency, status, environment, release, cache_hit
     |- cache-lookup (span)      <- hit or miss
     |- prepare-prompt (span)    <- system prompt + user prompt assembled
     |- llm-generation           <- model, tokens, cost   (only on a cache MISS)
     '- policy_keyword_heuristic <- 0..1                  (only on success)

Masking: we never store raw prompt/answer text, only their lengths (customer text may contain personal data).
Sampling: TRACE_SAMPLE_RATE decides which share of requests gets recorded (1.0 = all).
"""

import json
import logging
import random
from dataclasses import asdict, dataclass
from pathlib import Path

from app import config

logger = logging.getLogger(__name__)


@dataclass
class Trace:
    trace_id: str
    status: str  # "ok" or "error"
    latency_ms: float
    cache_hit: bool
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float | None
    prompt_chars: int  # masked: length only, not the text
    output_chars: int
    quality_score: float | None  # None for errors: a failure is not a quality sample
    queue_ms: float = 0.0
    provider_ms: float = 0.0
    provider_called: bool = False
    error_type: str | None = None
    environment: str = config.ENVIRONMENT
    release: str = config.RELEASE


def record(trace: Trace) -> None:
    if random.random() >= config.TRACE_SAMPLE_RATE:
        return  # not sampled
    try:
        if config.TRACE_SINK == "langfuse":
            _record_langfuse(trace)
        else:
            _record_jsonl(trace)
    except Exception as error:  # noqa: BLE001 - any exporter failure must leave the API usable
        logger.warning("Trace export failed: %s", type(error).__name__)


def _record_jsonl(trace: Trace) -> None:
    """Local option: append the trace as one line of JSON to a file."""
    path = Path(config.TRACE_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(asdict(trace)) + "\n")


def _record_langfuse(trace: Trace) -> None:
    """Cloud option: send the same trace to Langfuse as a nested observation tree.
    Needs LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY / LANGFUSE_BASE_URL in the environment."""
    from langfuse import get_client, propagate_attributes

    langfuse = get_client()
    level = "ERROR" if trace.status == "error" else "DEFAULT"
    with (
        propagate_attributes(
            trace_name="generate", version=trace.release, environment=trace.environment
        ),
        langfuse.start_as_current_observation(
            as_type="span",
            name="generate-request",
            trace_context={"trace_id": trace.trace_id},
            input={"prompt_chars": trace.prompt_chars},
            level=level,
            metadata={
                "trace_id": trace.trace_id,
                "cache_hit": str(trace.cache_hit),
                "latency_ms": trace.latency_ms,
                "release": trace.release,
                "environment": trace.environment,
                "queue_ms": trace.queue_ms,
                "provider_ms": trace.provider_ms,
                "error_type": trace.error_type,
                "timing_note": "Spans exported after completion; use measured timing metadata",
            },
        ) as root,
    ):
        with langfuse.start_as_current_observation(
            as_type="span", name="cache-lookup"
        ) as span:
            span.update(output={"cache_hit": trace.cache_hit})

        if trace.provider_called:
            with langfuse.start_as_current_observation(
                as_type="span", name="prepare-prompt"
            ) as span:
                span.update(output={"messages": 2})  # system + user
            with langfuse.start_as_current_observation(
                as_type="generation",
                name="llm-generation",
                model=trace.model,
                level=level,
                metadata={"measured_latency_ms": trace.provider_ms},
            ) as gen:
                gen.update(
                    output={"output_chars": trace.output_chars},
                    usage_details={
                        "input": trace.input_tokens,
                        "output": trace.output_tokens,
                    },
                    cost_details={"total": trace.cost_usd}
                    if trace.cost_usd is not None
                    else None,
                )

        if trace.quality_score is not None:
            root.score(name="policy_keyword_heuristic", value=trace.quality_score)
        root.update(output={"status": trace.status, "output_chars": trace.output_chars})


def flush() -> None:
    """Drain the SDK on graceful shutdown rather than flushing each HTTP request."""
    if config.TRACE_SINK == "langfuse":
        try:
            from langfuse import get_client

            get_client().flush()
        except Exception as error:  # noqa: BLE001 - shutdown tolerates exporter failures
            logger.warning("Trace flush failed: %s", type(error).__name__)
