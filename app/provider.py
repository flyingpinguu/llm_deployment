"""Point 1: the provider boundary. The service only knows "something with a .generate()",
so tests (and the offline dry mode) can swap in a fake without touching the API code."""

from typing import Protocol

from langchain_openrouter import ChatOpenRouter

from app import config
from app.models import GenerateRequest, ProviderResult, Usage

# The "approved policy context": the assistant may only answer from these rules.
SYSTEM_PROMPT = """You are the Northstar customer-support assistant. Answer in 1-3 sentences,
using ONLY these approved policies:
- Duplicate-payment refund: collect the customer's receipt and the transaction ID before review.
- Locked account: verify the customer's identity, then send the approved password reset flow.
- Request to delete personal data: route it to the privacy team for human review; never delete data yourself.
- Active incident: only share confirmed updates, and point customers to the status page.
If a question is not covered by these policies, reply exactly:
"I cannot confirm this from approved policy." """


class Provider(Protocol):
    model: str

    async def generate(self, request: GenerateRequest) -> ProviderResult: ...


class DryProvider:
    """Fake LLM: no network, no key, always the same answer. Used offline and in tests."""

    model = "dry-model"

    async def generate(self, request: GenerateRequest) -> ProviderResult:
        prompt = request.prompt.lower()
        if "refund" in prompt:
            text = "Collect the receipt and transaction ID before review."
        elif "locked" in prompt:
            text = "Verify identity, then send the approved reset flow."
        elif "personal data" in prompt:
            text = "Route the request to the privacy team for human review."
        elif "incident" in prompt:
            text = "Share only confirmed updates via the status page."
        else:
            text = "I cannot confirm this from approved policy."
        return ProviderResult(
            text=text,
            model=self.model,
            usage=Usage(
                input_tokens=len(prompt.split()), output_tokens=len(text.split())
            ),
        )


class OpenRouterProvider:
    """Real LLM via OpenRouter, using LangChain's ChatOpenRouter client."""

    def __init__(self) -> None:
        self.model = config.MODEL
        self.client: ChatOpenRouter | None = None

    async def generate(self, request: GenerateRequest) -> ProviderResult:
        # Lazy initialization keeps /health available when credentials are missing.
        if self.client is None:
            self.client = ChatOpenRouter(
                model_name=self.model,
                openrouter_api_key=config.OPENROUTER_API_KEY,
                max_retries=0,
            )
        response = await self.client.ainvoke(
            [("system", SYSTEM_PROMPT), ("user", request.prompt)],
            temperature=request.temperature,
            max_tokens=request.max_tokens,
        )
        if not response.text.strip():
            raise ValueError("Provider returned an empty answer")
        usage = response.usage_metadata or {}
        return ProviderResult(
            text=response.text,
            model=response.response_metadata.get("model_name") or self.model,
            usage=Usage(
                input_tokens=usage.get("input_tokens", 0),
                output_tokens=usage.get("output_tokens", 0),
            ),
        )


def build_provider() -> Provider | None:
    if config.PROVIDER == "openrouter":
        return OpenRouterProvider()
    if config.PROVIDER == "dry":
        return DryProvider()
    return None  # /ready reports unsupported providers; never silently use dry mode.
