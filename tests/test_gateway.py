import asyncio

import pytest

from llmgw.cache import ResponseCache
from llmgw.gateway import AllProvidersFailed, Gateway, GatewayConfig, GatewayResult, RateLimited
from llmgw.providers import MockProvider
from llmgw.reliability import CircuitBreaker, TokenBucket
from llmgw.router import ComplexityRouter


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def fleet(**over):
    f = {
        "s1": MockProvider("s1", 1, 0.0003, 0.0012, latency_ms=5, jitter=0.0),
        "s2": MockProvider("s2", 1, 0.0004, 0.0016, latency_ms=8, jitter=0.0),
        "m1": MockProvider("m1", 2, 0.003, 0.012, latency_ms=10, jitter=0.0),
        "l1": MockProvider("l1", 3, 0.015, 0.075, latency_ms=15, jitter=0.0),
    }
    for k, v in over.items():
        name, attr = k.split("__")
        setattr(f[name], attr, v)
    return f


def run(c):
    return asyncio.run(c)


def test_router_tiers_and_hint():
    r = ComplexityRouter()
    assert r.route("¿Cuál es la capital de Ecuador?").tier == 1
    assert r.route("Explica cómo funciona un índice en una base de datos").tier >= 2
    assert r.route("Design the architecture and analyze the trade-offs of a multi-region rate limiter").tier == 3
    assert r.route("hola", hint_tier=3).tier == 3


def test_circuit_breaker_cycle():
    clk = Clock()
    b = CircuitBreaker(threshold=2, cooldown_s=5, clock=clk)
    b.record_failure(); assert b.allow()
    b.record_failure(); assert b.state == "open" and not b.allow()
    clk.t = 5.1
    assert b.allow() and b.state == "half_open"
    b.record_failure(); assert b.state == "open"
    clk.t = 10.3
    assert b.allow(); b.record_success(); assert b.state == "closed"


def test_token_bucket_refills():
    clk = Clock()
    tb = TokenBucket(rate_per_s=1, capacity=2, clock=clk)
    assert tb.try_acquire() and tb.try_acquire() and not tb.try_acquire()
    clk.t = 1.0
    assert tb.try_acquire()


def _res(prompt, tier=2):
    return GatewayResult("x", "m", tier, tier, 0.0, 1.0, "miss", prompt=prompt)


def test_cache_exact_semantic_and_number_guard():
    clk = Clock()
    c = ResponseCache(ttl_s=10, semantic_threshold=0.9, clock=clk)
    p = "Explain the difference between TCP and UDP"
    c.put(p, 2, _res(p))
    assert c.get("  explain the difference between tcp and UDP ", 2)[1] == "exact"
    assert c.get("Explain the difference between TCP and UDP please", 2)[1].startswith("semantic")
    q = "Refund order 1234 for the customer"
    c.put(q, 2, _res(q))
    assert c.get("Refund order 9876 for the customer", 2)[1] == "miss"
    clk.t = 11
    assert c.get(p, 2)[1] == "miss"


def test_fallback_within_tier_and_escalation():
    gw = Gateway(fleet(s1__down=True), config=GatewayConfig(max_retries=0, use_cache=False))
    r = run(gw.complete("hola"))
    assert r.model == "s2" and gw.metrics.counters["fallbacks_total"] == 1
    gw = Gateway(fleet(s1__down=True, s2__down=True), config=GatewayConfig(max_retries=0, use_cache=False))
    r = run(gw.complete("hola"))
    assert r.tier == 2 and r.routed_tier == 1


def test_all_down_raises_and_breaker_opens():
    f = fleet(**{f"{n}__down": True for n in ("s1", "s2", "m1", "l1")})
    gw = Gateway(f, config=GatewayConfig(max_retries=0, use_cache=False, breaker_threshold=1, breaker_cooldown_s=60))
    with pytest.raises(AllProvidersFailed):
        run(gw.complete("hola"))
    with pytest.raises(AllProvidersFailed):
        run(gw.complete("hola otra vez"))
    assert gw.metrics.counters["breaker_skips_total"] >= 4


def test_rate_limit():
    gw = Gateway(fleet(), config=GatewayConfig(rate_per_s=0.001, burst=1, use_cache=False))
    run(gw.complete("hola", client="a"))
    with pytest.raises(RateLimited):
        run(gw.complete("hola", client="a"))
    run(gw.complete("hola", client="b"))


def test_single_flight_coalesces_identical_requests():
    f = fleet()
    gw = Gateway(f)

    async def both():
        return await asyncio.gather(gw.complete("¿Qué es una API?"), gw.complete("¿Qué es una API?"))
    a, b = run(both())
    assert f["s1"].calls + f["s2"].calls == 1
    assert {a.cache, b.cache} == {"miss", "coalesced"}


def test_hedging_beats_slow_primary():
    f = fleet(s1__latency_ms=500, s2__latency_ms=5)
    gw = Gateway(f, config=GatewayConfig(hedge_after_ms=30, use_cache=False))
    gw.ewma_ms["s1"], gw.ewma_ms["s2"] = 1.0, 2.0   # s1 looks fastest, so it goes first
    r = run(gw.complete("hola"))
    assert r.model == "s2" and r.latency_ms < 300 and gw.metrics.counters["hedges_total"] == 1


def test_http_api():
    from fastapi.testclient import TestClient
    from llmgw.app import app
    c = TestClient(app)
    r = c.post("/v1/complete", json={"prompt": "Write a SQL query that returns the latest orders"},
               headers={"x-client-id": "t"})
    assert r.status_code == 200 and r.json()["routed_tier"] >= 2
    assert "llmgw_requests_total" in c.get("/metrics").text
    assert "large-a" in c.get("/health").json()
