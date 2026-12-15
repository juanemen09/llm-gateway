"""Model providers. MockProvider simulates latency, failures and cost so routing and
reliability can be tested and benchmarked offline; AnthropicProvider calls a real API."""
from __future__ import annotations

import asyncio
import os
import random
from dataclasses import dataclass, field


class ProviderError(Exception):
    """Raised when a provider call fails (retryable unless stated otherwise)."""

    def __init__(self, msg: str, retryable: bool = True):
        super().__init__(msg)
        self.retryable = retryable


@dataclass
class Completion:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float


def count_tokens(text: str) -> int:
    # Rough estimate (~4 chars per token); good enough for budgeting and cost tracking.
    return max(1, len(text) // 4)


@dataclass
class MockProvider:
    name: str
    tier: int                      # 1 = small/cheap, 2 = medium, 3 = large/strong
    price_in: float                # USD per 1k input tokens
    price_out: float               # USD per 1k output tokens
    latency_ms: float = 300.0      # median latency
    jitter: float = 0.3            # lognormal sigma
    fail_rate: float = 0.0         # probability of a transient error
    down: bool = False             # simulate an outage
    seed: int = 0
    calls: int = 0
    _rng: random.Random = field(init=False, repr=False)

    def __post_init__(self):
        self._rng = random.Random(self.seed)

    async def complete(self, prompt: str, max_tokens: int = 256, timeout_s: float = 10.0) -> Completion:
        self.calls += 1
        lat = self.latency_ms * self._rng.lognormvariate(0, self.jitter) / 1000.0
        if lat > timeout_s:
            await asyncio.sleep(timeout_s)
            raise ProviderError(f"{self.name}: timeout after {timeout_s}s")
        await asyncio.sleep(lat)
        if self.down:
            raise ProviderError(f"{self.name}: 503 service unavailable")
        if self._rng.random() < self.fail_rate:
            raise ProviderError(f"{self.name}: 429/500 transient error")
        out = f"[{self.name}] answer to: {prompt[:60]}"
        ti, to = count_tokens(prompt), min(max_tokens, 40 * self.tier)
        cost = ti / 1000 * self.price_in + to / 1000 * self.price_out
        return Completion(out, self.name, ti, to, cost)


@dataclass
class AnthropicProvider:
    """Real provider. Model id comes from the constructor or LLMGW_<NAME>_MODEL env var."""
    name: str
    tier: int
    model: str
    price_in: float
    price_out: float
    calls: int = 0

    async def complete(self, prompt: str, max_tokens: int = 256, timeout_s: float = 30.0) -> Completion:
        import anthropic  # optional dependency

        self.calls += 1
        client = anthropic.AsyncAnthropic(api_key=os.environ.get("ANTHROPIC_API_KEY"), timeout=timeout_s)
        try:
            r = await client.messages.create(model=self.model, max_tokens=max_tokens,
                                             messages=[{"role": "user", "content": prompt}])
        except anthropic.RateLimitError as e:
            raise ProviderError(str(e)) from e
        except anthropic.APIStatusError as e:
            raise ProviderError(str(e), retryable=e.status_code >= 500) from e
        except anthropic.APIConnectionError as e:
            raise ProviderError(str(e)) from e
        text = "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
        ti, to = r.usage.input_tokens, r.usage.output_tokens
        return Completion(text, self.model, ti, to, ti / 1000 * self.price_in + to / 1000 * self.price_out)


def default_mock_fleet(seed: int = 7) -> dict[str, MockProvider]:
    """Three tiers, each with a primary and a backup provider (prices are illustrative)."""
    return {
        "small-a": MockProvider("small-a", 1, 0.0003, 0.0012, latency_ms=250, fail_rate=0.02, seed=seed),
        "small-b": MockProvider("small-b", 1, 0.0004, 0.0016, latency_ms=300, fail_rate=0.02, seed=seed + 1),
        "medium-a": MockProvider("medium-a", 2, 0.003, 0.012, latency_ms=600, fail_rate=0.03, seed=seed + 2),
        "medium-b": MockProvider("medium-b", 2, 0.0035, 0.014, latency_ms=700, fail_rate=0.03, seed=seed + 3),
        "large-a": MockProvider("large-a", 3, 0.015, 0.075, latency_ms=1400, fail_rate=0.04, seed=seed + 4),
        "large-b": MockProvider("large-b", 3, 0.015, 0.075, latency_ms=1600, fail_rate=0.04, seed=seed + 5),
    }
