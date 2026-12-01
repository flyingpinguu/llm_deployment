"""All settings, read once from environment variables (.env locally, Render dashboard in the cloud)."""

import math
import os

from dotenv import load_dotenv

load_dotenv()  # reads .env if it exists; does nothing in the container on Render

PROVIDER = os.getenv("MODEL_PROVIDER", "dry")  # "dry" (offline fake) or "openrouter"
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "")
MODEL = os.getenv("OPENROUTER_MODEL", "") if PROVIDER == "openrouter" else "dry-model"

# Point 2: cache and capacity controls
CACHE_TTL_SECONDS = float(os.getenv("CACHE_TTL_SECONDS", "300"))
CACHE_MAX_ENTRIES = int(os.getenv("CACHE_MAX_ENTRIES", "1024"))
MAX_CONCURRENT_REQUESTS = int(os.getenv("MAX_CONCURRENT_REQUESTS", "4"))
REQUEST_TIMEOUT_SECONDS = float(os.getenv("REQUEST_TIMEOUT_SECONDS", "30"))

# Point 4: observability
TRACE_SINK = os.getenv("TRACE_SINK", "jsonl")  # "jsonl" (local file) or "langfuse"
TRACE_PATH = os.getenv("TRACE_PATH", "app/generated/traces.jsonl")
ENVIRONMENT = os.getenv("LANGFUSE_TRACING_ENVIRONMENT", "development")
RELEASE = os.getenv("LANGFUSE_RELEASE", "local")
TRACE_SAMPLE_RATE = float(
    os.getenv("TRACE_SAMPLE_RATE", "1.0")
)  # 1.0 = record every request

# Set both rates for the selected model; missing rates mean unknown cost, not free.
PRICE_INPUT_PER_TOKEN = (
    float(os.environ["PRICE_INPUT_PER_TOKEN"])
    if os.getenv("PRICE_INPUT_PER_TOKEN")
    else None
)
PRICE_OUTPUT_PER_TOKEN = (
    float(os.environ["PRICE_OUTPUT_PER_TOKEN"])
    if os.getenv("PRICE_OUTPUT_PER_TOKEN")
    else None
)


def configuration_errors() -> list[str]:
    errors = []
    if PROVIDER not in {"dry", "openrouter"}:
        errors.append("MODEL_PROVIDER must be dry or openrouter")
    if PROVIDER == "openrouter" and not OPENROUTER_API_KEY.strip():
        errors.append("OPENROUTER_API_KEY missing")
    if PROVIDER == "openrouter" and not MODEL.strip():
        errors.append("OPENROUTER_MODEL missing")
    for name in (
        "CACHE_TTL_SECONDS",
        "CACHE_MAX_ENTRIES",
        "MAX_CONCURRENT_REQUESTS",
        "REQUEST_TIMEOUT_SECONDS",
    ):
        value = globals()[name]
        if not math.isfinite(value) or value <= 0:
            errors.append(f"{name} must be positive and finite")
    if not 0 <= TRACE_SAMPLE_RATE <= 1:
        errors.append("TRACE_SAMPLE_RATE must be between 0 and 1")
    if TRACE_SINK not in {"jsonl", "langfuse"}:
        errors.append("TRACE_SINK must be jsonl or langfuse")
    for name in ("PRICE_INPUT_PER_TOKEN", "PRICE_OUTPUT_PER_TOKEN"):
        value = globals()[name]
        if value is not None and (not math.isfinite(value) or value < 0):
            errors.append(f"{name} must be nonnegative and finite")
    return errors
