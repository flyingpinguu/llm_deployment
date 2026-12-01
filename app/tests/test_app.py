"""Tests run fully offline: the root conftest.py forces MODEL_PROVIDER=dry.
Run with:  uv run pytest app/tests -v"""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app import config, main
from app.cache import TTLCache
from app.models import ProviderResult, Usage


class CountingProvider:
    """Fake provider that counts calls and can be told to fail or hang."""

    model = "fake-model"

    def __init__(self, behaviour: str = "ok") -> None:
        self.calls = 0
        self.behaviour = behaviour

    async def generate(self, request):
        self.calls += 1
        if self.behaviour == "fail":
            raise RuntimeError("upstream is down")
        if self.behaviour == "hang":
            await asyncio.sleep(10)
        return ProviderResult(
            text="Collect the receipt and transaction ID.",
            model=self.model,
            usage=Usage(input_tokens=10, output_tokens=8),
        )


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Fresh cache, traces written to a temp file, and a counting fake provider."""
    monkeypatch.setattr(main, "cache", TTLCache(300))
    monkeypatch.setattr(config, "TRACE_PATH", str(tmp_path / "traces.jsonl"))
    monkeypatch.setattr(main, "provider", CountingProvider())
    return TestClient(main.app)


def read_traces():
    with open(config.TRACE_PATH) as f:
        return [json.loads(line) for line in f]


def test_health_and_ready(client):
    assert client.get("/health").json() == {"status": "healthy"}
    assert client.get("/ready").status_code == 200


def test_second_identical_request_hits_cache(client):
    body = {"prompt": "What evidence is required for a duplicate-payment refund?"}
    first = client.post("/generate", json=body).json()
    second = client.post("/generate", json=body).json()

    assert first["cache_hit"] is False
    assert second["cache_hit"] is True
    assert isinstance(main.provider, CountingProvider)
    assert main.provider.calls == 1  # proof of reuse: the LLM was called only once
    assert second["cost_usd"] == 0.0


def test_different_temperature_is_a_different_cache_key(client):
    client.post("/generate", json={"prompt": "hi", "temperature": 0.0})
    client.post("/generate", json={"prompt": "hi", "temperature": 0.5})
    assert isinstance(main.provider, CountingProvider)
    assert main.provider.calls == 2


def test_blank_prompt_rejected_before_provider(client):
    response = client.post("/generate", json={"prompt": "   "})
    assert response.status_code == 422
    assert isinstance(main.provider, CountingProvider)
    assert main.provider.calls == 0  # never reached the LLM


def test_upstream_failure_returns_502(client, monkeypatch):
    monkeypatch.setattr(main, "provider", CountingProvider("fail"))
    response = client.post("/generate", json={"prompt": "hello"})
    assert response.status_code == 502
    assert isinstance(main.provider, CountingProvider)
    assert main.provider.calls == 1  # this failure DID reach the provider
    assert read_traces()[-1]["status"] == "error"


def test_timeout_returns_504(client, monkeypatch):
    monkeypatch.setattr(main, "provider", CountingProvider("hang"))
    monkeypatch.setattr(config, "REQUEST_TIMEOUT_SECONDS", 0.1)
    response = client.post("/generate", json={"prompt": "hello"})
    assert response.status_code == 504


def test_trace_contains_metrics_but_no_raw_text(client):
    prompt = "What evidence is required for a duplicate-payment refund?"
    client.post("/generate", json={"prompt": prompt})
    trace = read_traces()[-1]

    assert trace["input_tokens"] == 10 and trace["cost_usd"] == 0  # dry mode is free
    assert trace["quality_score"] == 1.0
    assert trace["environment"] and trace["release"]
    assert prompt not in json.dumps(trace)  # masked: only lengths are stored
