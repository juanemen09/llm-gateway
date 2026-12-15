"""Retries with backoff, a circuit breaker per provider and a token-bucket rate limiter."""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field


@dataclass
class CircuitBreaker:
    """closed -> open after `threshold` consecutive failures; open -> half_open after `cooldown_s`;
    half_open -> closed on one success, back to open on a failure."""
    threshold: int = 3
    cooldown_s: float = 5.0
    state: str = "closed"
    failures: int = 0
    opened_at: float = 0.0
    clock: callable = field(default=time.monotonic, repr=False)

    def allow(self) -> bool:
        if self.state == "open" and self.clock() - self.opened_at >= self.cooldown_s:
            self.state = "half_open"
        return self.state != "open"

    def record_success(self) -> None:
        self.state, self.failures = "closed", 0

    def record_failure(self) -> None:
        self.failures += 1
        if self.state == "half_open" or self.failures >= self.threshold:
            self.state, self.opened_at = "open", self.clock()


@dataclass
class TokenBucket:
    rate_per_s: float
    capacity: float
    tokens: float = -1.0
    last: float = field(default_factory=time.monotonic)
    clock: callable = field(default=time.monotonic, repr=False)

    def __post_init__(self):
        if self.tokens < 0:
            self.tokens = self.capacity
        self.last = self.clock()

    def try_acquire(self, n: float = 1.0) -> bool:
        now = self.clock()
        self.tokens = min(self.capacity, self.tokens + (now - self.last) * self.rate_per_s)
        self.last = now
        if self.tokens >= n:
            self.tokens -= n
            return True
        return False


async def backoff_sleep(attempt: int, base_s: float = 0.05, cap_s: float = 1.0, rng=random) -> None:
    """Exponential backoff with full jitter."""
    await asyncio.sleep(rng.uniform(0, min(cap_s, base_s * 2 ** attempt)))
