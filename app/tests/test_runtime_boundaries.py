"""Regression coverage for capacity, deadlines, cache accounting, and observability."""

import asyncio
import json
from contextlib import contextmanager, nullcontext
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import config, main, tracing
from app.cache import TTLCache, make_key
from app.models import GenerateRequest, ProviderResult, Usage
from app.provider import OpenRouterProvider


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "cache", TTLCache(300))
    monkeypatch.setattr(main, "llm_slots", asyncio.Semaphore(1))
    monkeypatch.setattr(config, "TRACE_PATH", str(tmp_path / "traces.jsonl"))
    monkeypatch.setattr(config, "TRACE_SINK", "jsonl")
    monkeypatch.setattr(config, "TRACE_SAMPLE_RATE", 1.0)


class SlowProvider:
    model = "test-model"

    def __init__(self):
        self.calls = 0
        self.active = 0
        self.peak = 0

    async def generate(self, request):
        self.calls += 1
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(0.02)
            return ProviderResult(
                text="Receipt and transaction ID.",
                model=self.model,
                usage=Usage(input_tokens=10, output_tokens=5),
            )
        finally:
            self.active -= 1


def test_queued_requests_recheck_cache_and_respect_capacity(isolated, monkeypatch):
    provider = SlowProvider()
    monkeypatch.setattr(main, "provider", provider)

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://test"
        ) as client:
            return await asyncio.gather(
                *(client.post("/generate", json={"prompt": "refund"}) for _ in range(5))
            )

    responses = asyncio.run(run())
    assert all(response.status_code == 200 for response in responses)
    assert provider.calls == 1
    assert provider.peak == 1
    assert sum(response.json()["cache_hit"] for response in responses) == 4
    for response in responses:
        if response.json()["cache_hit"]:
            assert response.json()["usage"] == {"input_tokens": 0, "output_tokens": 0}


def test_distinct_requests_are_bounded(isolated, monkeypatch):
    provider = SlowProvider()
    monkeypatch.setattr(main, "provider", provider)

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://test"
        ) as client:
            return await asyncio.gather(
                *(
                    client.post("/generate", json={"prompt": f"refund {i}"})
                    for i in range(4)
                )
            )

    assert all(response.status_code == 200 for response in asyncio.run(run()))
    assert provider.calls == 4
    assert provider.peak == 1


def test_queue_wait_has_deadline_without_calling_provider(isolated, monkeypatch):
    provider = SlowProvider()
    monkeypatch.setattr(main, "provider", provider)
    monkeypatch.setattr(config, "REQUEST_TIMEOUT_SECONDS", 0.02)

    async def run():
        await main.llm_slots.acquire()
        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=main.app), base_url="http://test"
            ) as client:
                return await asyncio.wait_for(
                    client.post("/generate", json={"prompt": "refund"}), timeout=1
                )
        finally:
            main.llm_slots.release()

    assert asyncio.run(run()).status_code == 504
    assert provider.calls == 0
    trace = json.loads(Path(config.TRACE_PATH).read_text().splitlines()[0])
    assert trace["provider_called"] is False
    assert trace["quality_score"] is None
    assert trace["queue_ms"] > 0
    assert trace["error_type"] == "timeout"


def test_provider_timeout_releases_capacity_and_does_not_cache(isolated, monkeypatch):
    provider = SlowProvider()
    monkeypatch.setattr(main, "provider", provider)
    monkeypatch.setattr(config, "REQUEST_TIMEOUT_SECONDS", 0.001)
    with TestClient(main.app) as client:
        assert client.post("/generate", json={"prompt": "refund"}).status_code == 504
        monkeypatch.setattr(config, "REQUEST_TIMEOUT_SECONDS", 1)
        result = client.post("/generate", json={"prompt": "refund"})
    assert result.status_code == 200
    assert result.json()["cache_hit"] is False
    assert provider.calls == 2
    assert provider.active == 0


def test_cache_expires_and_evicts_least_recently_used(monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("app.cache.time.monotonic", lambda: clock[0])
    cache = TTLCache(ttl_seconds=10, max_entries=2)
    value = ProviderResult(text="ok", model="test", usage=Usage())
    cache.set("a", value)
    cache.set("b", value)
    assert cache.get("a") == value
    cache.set("c", value)
    assert cache.get("b") is None
    assert len(cache.items) == 2
    clock[0] = 110
    assert cache.get("a") is None
    cache.set("d", value)
    assert list(cache.items) == ["d"]


def test_cache_key_includes_parameters_provider_and_policy():
    request = GenerateRequest(prompt="refund")
    keys = {
        make_key("a", request),
        make_key("b", request),
        make_key("a", GenerateRequest(prompt="other")),
        make_key("a", GenerateRequest(prompt="refund", temperature=0.5)),
        make_key("a", GenerateRequest(prompt="refund", max_tokens=50)),
        make_key("a", request, provider="other"),
        make_key("a", request, policy="updated policy"),
    }
    assert len(keys) == 7


@pytest.mark.parametrize("provider,key", [("unknown", ""), ("openrouter", "")])
def test_invalid_provider_config_keeps_health_alive(
    isolated, monkeypatch, provider, key
):
    monkeypatch.setattr(config, "PROVIDER", provider)
    monkeypatch.setattr(config, "OPENROUTER_API_KEY", key)
    with TestClient(main.app) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/ready").status_code == 503
        assert client.post("/generate", json={"prompt": "refund"}).status_code == 503


def test_missing_credentials_do_not_crash_provider_initialization(monkeypatch):
    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "")
    assert OpenRouterProvider().client is None


@pytest.mark.parametrize(
    "setting,value",
    [
        ("MAX_CONCURRENT_REQUESTS", 0),
        ("CACHE_MAX_ENTRIES", 0),
        ("CACHE_TTL_SECONDS", -1),
        ("REQUEST_TIMEOUT_SECONDS", float("inf")),
        ("TRACE_SAMPLE_RATE", 2),
        ("TRACE_SINK", "unknown"),
    ],
)
def test_invalid_controls_fail_readiness(isolated, monkeypatch, setting, value):
    monkeypatch.setattr(config, setting, value)
    with TestClient(main.app) as client:
        assert client.get("/ready").status_code == 503


def test_trace_failure_does_not_break_success_or_error(isolated, monkeypatch):
    def fail(trace):
        raise OSError("disk unavailable")

    monkeypatch.setattr(tracing, "_record_jsonl", fail)
    monkeypatch.setattr(main, "provider", SlowProvider())
    with TestClient(main.app) as client:
        assert client.post("/generate", json={"prompt": "refund"}).status_code == 200
        monkeypatch.setattr(config, "REQUEST_TIMEOUT_SECONDS", 0.001)
        assert (
            client.post("/generate", json={"prompt": "new prompt"}).status_code == 504
        )


def test_unconfigured_live_cost_is_unknown(monkeypatch):
    monkeypatch.setattr(config, "PROVIDER", "openrouter")
    monkeypatch.setattr(config, "PRICE_INPUT_PER_TOKEN", None)
    monkeypatch.setattr(config, "PRICE_OUTPUT_PER_TOKEN", None)
    assert main.request_cost(Usage(input_tokens=10), False) is None
    assert main.request_cost(Usage(), True) == 0
    monkeypatch.setattr(config, "PRICE_INPUT_PER_TOKEN", 0.01)
    monkeypatch.setattr(config, "PRICE_OUTPUT_PER_TOKEN", 0.02)
    assert main.request_cost(Usage(input_tokens=10, output_tokens=5), False) == 0.2


def test_langfuse_correlation_masking_and_cache_hit_contract(monkeypatch):
    calls = []

    class Observation:
        def update(self, **kwargs):
            calls.append(kwargs)

        def score(self, **kwargs):
            calls.append(kwargs)

    class Client:
        @contextmanager
        def start_as_current_observation(self, **kwargs):
            calls.append(kwargs)
            yield Observation()

        def flush(self):
            pytest.fail("must not flush during requests")

    monkeypatch.setattr("langfuse.get_client", lambda: Client())
    monkeypatch.setattr("langfuse.propagate_attributes", lambda **kwargs: nullcontext())
    trace = tracing.Trace(
        trace_id="a" * 32,
        status="ok",
        latency_ms=10,
        cache_hit=False,
        model="test",
        input_tokens=2,
        output_tokens=3,
        cost_usd=None,
        prompt_chars=20,
        output_chars=30,
        quality_score=1,
        provider_called=True,
    )
    tracing._record_langfuse(trace)
    assert calls[0]["trace_context"] == {"trace_id": "a" * 32}
    assert sum(call.get("as_type") == "generation" for call in calls) == 1
    calls.clear()
    trace.cache_hit = True
    trace.provider_called = False
    tracing._record_langfuse(trace)
    assert not any(call.get("as_type") == "generation" for call in calls)
    assert "prompt_chars" in repr(calls)


def test_unknown_request_fields_are_rejected(isolated):
    with TestClient(main.app) as client:
        response = client.post("/generate", json={"prompt": "refund", "max_token": 2})
    assert response.status_code == 422
