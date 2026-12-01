"""Point 1: typed input and output contracts. FastAPI rejects invalid input (422) before any code of ours runs."""

from pydantic import BaseModel, ConfigDict, Field


class GenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # A blank or huge prompt is rejected here, so it never reaches the LLM.
    prompt: str = Field(min_length=1, max_length=2000, pattern=r"\S")
    temperature: float = Field(default=0.0, ge=0.0, le=1.0)
    max_tokens: int = Field(default=200, ge=1, le=1000)


class Usage(BaseModel):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)


class ProviderResult(BaseModel):
    """What a provider hands back to the service."""

    text: str
    model: str
    usage: Usage


class GenerateResponse(BaseModel):
    """What the API hands back to the client."""

    text: str
    model: str
    usage: Usage
    cost_usd: float | None
    cache_hit: bool
    latency_ms: float
    trace_id: str
