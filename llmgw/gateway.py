"""The gateway: rate limit -> cache -> route -> try providers (breaker, retries, timeout,
optional hedging) -> fall back within the tier, then escalate to a stronger tier."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from .cache import ResponseCache
from .metrics import Metrics
from .providers import Completion, ProviderError
from .reliability import CircuitBreaker, TokenBucket, backoff_sleep
from .router import ComplexityRouter


class RateLimited(Exception):
    pass


class AllProvidersFailed(Exception):
    pass


@dataclass
class GatewayResult:
    text: str
    model: str
    tier: int
    routed_tier: int
    cost_usd: float
    latency_ms: float
    cache: str
    attempts: list[dict] = field(default_factory=list)
    route_reasons: list[str] = field(default_factory=list)
    prompt: str = ""


@dataclass
class GatewayConfig:
    max_retries: int = 1            # retries per provider before falling back
    timeout_s: float = 5.0          # per attempt
    hedge_after_ms: float | None = None   # start a backup request if the first is this slow
    fallback: bool = True           # try other providers if the first one fails
    escalate: bool = True           # after a tier fails, try the next stronger tier
    breaker_threshold: int = 3
    breaker_cooldown_s: float = 5.0
    rate_per_s: float = 50.0
    burst: float = 100.0
    use_cache: bool = True
    semantic_threshold: float | None = 0.93


class Gateway:
    def __init__(self, providers: dict, router: ComplexityRouter | None = None, config: GatewayConfig | None = None):
        self.providers = providers
        self.router = router or ComplexityRouter()
        self.cfg = config or GatewayConfig()
        self.breakers = {n: CircuitBreaker(self.cfg.breaker_threshold, self.cfg.breaker_cooldown_s) for n in providers}
        self.buckets: dict[str, TokenBucket] = {}
        self.cache = ResponseCache(semantic_threshold=self.cfg.semantic_threshold)
        self.metrics = Metrics()
        self.ewma_ms = {n: 0.0 for n in providers}
        self.inflight: dict[str, asyncio.Future] = {}   # single-flight: identical concurrent requests share one call

    # ---- helpers -------------------------------------------------------------
    def _bucket(self, client: str) -> TokenBucket:
        if client not in self.buckets:
            self.buckets[client] = TokenBucket(self.cfg.rate_per_s, self.cfg.burst)
        return self.buckets[client]

    def candidates(self, tier: int) -> list[str]:
        """Providers of `tier` ordered by observed latency, then stronger tiers if escalation is on."""
        tiers = range(tier, 4) if self.cfg.escalate else [tier]
        out = []
        for t in tiers:
            names = [n for n, p in self.providers.items() if p.tier == t]
            out += sorted(names, key=lambda n: self.ewma_ms[n])
        return out

    async def _call(self, name: str, prompt: str, max_tokens: int, attempts: list) -> Completion:
        p, br = self.providers[name], self.breakers[name]
        for i in range(self.cfg.max_retries + 1):
            t0 = time.perf_counter()
            try:
                c = await asyncio.wait_for(p.complete(prompt, max_tokens, self.cfg.timeout_s), self.cfg.timeout_s)
                ms = (time.perf_counter() - t0) * 1000
                self.ewma_ms[name] = ms if not self.ewma_ms[name] else 0.8 * self.ewma_ms[name] + 0.2 * ms
                br.record_success()
                attempts.append({"provider": name, "ok": True, "ms": round(ms, 1)})
                return c
            except (ProviderError, asyncio.TimeoutError) as e:
                br.record_failure()
                retryable = getattr(e, "retryable", True)
                attempts.append({"provider": name, "ok": False, "error": str(e)[:80] or "timeout"})
                if i < self.cfg.max_retries and retryable and br.allow():
                    self.metrics.inc("retries_total")
                    await backoff_sleep(i)
                    continue
                raise ProviderError(str(e))
        raise ProviderError(f"{name}: exhausted")

    async def _call_hedged(self, first: str, backup: str | None, prompt: str, max_tokens: int, attempts: list):
        if not backup or self.cfg.hedge_after_ms is None:
            return await self._call(first, prompt, max_tokens, attempts), first
        t1 = asyncio.create_task(self._call(first, prompt, max_tokens, attempts))
        done, _ = await asyncio.wait({t1}, timeout=self.cfg.hedge_after_ms / 1000)
        if done:
            return t1.result(), first
        self.metrics.inc("hedges_total")
        t2 = asyncio.create_task(self._call(backup, prompt, max_tokens, attempts))
        pending = {t1, t2}
        while pending:
            done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                if not t.exception():
                    for o in pending:
                        o.cancel()
                    return t.result(), (first if t is t1 else backup)
        raise ProviderError("hedged pair failed")

    # ---- main entry ----------------------------------------------------------
    async def complete(self, prompt: str, client: str = "default", tier: int | None = None,
                       max_tokens: int = 256) -> GatewayResult:
        t0 = time.perf_counter()
        self.metrics.inc("requests_total")
        if not self._bucket(client).try_acquire():
            self.metrics.inc("rate_limited_total")
            raise RateLimited(f"client {client!r} over {self.cfg.rate_per_s}/s")
        decision = self.router.route(prompt, tier)
        if self.cfg.use_cache:
            hit, how = self.cache.get(prompt, decision.tier)
            if hit is not None:
                self.metrics.inc("cache_hits_total"); self.metrics.inc("success_total")
                ms = (time.perf_counter() - t0) * 1000
                self.metrics.observe(ms, None, 0.0)
                return GatewayResult(hit.text, hit.model, hit.tier, decision.tier, 0.0, ms, how, [], decision.reasons, prompt)
        ck = self.cache.key(prompt, decision.tier)
        if self.cfg.use_cache and ck in self.inflight:
            self.metrics.inc("coalesced_total")
            try:
                shared = await asyncio.shield(self.inflight[ck])
            except Exception:
                shared = None
            if shared is not None:
                ms = (time.perf_counter() - t0) * 1000
                self.metrics.inc("cache_hits_total"); self.metrics.inc("success_total")
                self.metrics.observe(ms, None, 0.0)
                return GatewayResult(shared.text, shared.model, shared.tier, decision.tier, 0.0, ms, "coalesced", [],
                                     decision.reasons, prompt)
        fut = asyncio.get_running_loop().create_future()
        if self.cfg.use_cache:
            self.inflight[ck] = fut
        try:
            res = await self._serve(prompt, decision, max_tokens, t0)
            fut.set_result(res)
            return res
        except Exception as e:
            fut.set_exception(e)
            fut.exception()  # mark retrieved
            raise
        finally:
            self.inflight.pop(ck, None)

    async def _serve(self, prompt, decision, max_tokens, t0) -> GatewayResult:
        attempts: list[dict] = []
        cands = self.candidates(decision.tier)
        if not self.cfg.fallback:
            cands = cands[:1]
        tried = 0
        for idx, name in enumerate(cands):
            if not self.breakers[name].allow():
                self.metrics.inc("breaker_skips_total")
                attempts.append({"provider": name, "ok": False, "error": "circuit open"})
                continue
            if tried:
                self.metrics.inc("fallbacks_total")
            tried += 1
            backup = next((n for n in cands[idx + 1:] if self.providers[n].tier == self.providers[name].tier
                           and self.breakers[n].allow()), None)
            try:
                c, used = await self._call_hedged(name, backup, prompt, max_tokens, attempts)
            except ProviderError:
                continue
            ms = (time.perf_counter() - t0) * 1000
            res = GatewayResult(c.text, c.model, self.providers[used].tier, decision.tier, c.cost_usd, ms, "miss",
                                attempts, decision.reasons, prompt)
            self.metrics.inc("success_total")
            self.metrics.observe(ms, used, c.cost_usd)
            if self.cfg.use_cache:
                self.cache.put(prompt, decision.tier, res)
            return res
        self.metrics.inc("failures_total")
        self.metrics.observe((time.perf_counter() - t0) * 1000, None, 0.0)
        raise AllProvidersFailed(f"no provider could serve tier {decision.tier}: {attempts[-3:]}")

    def health(self) -> dict:
        return {n: {"tier": p.tier, "breaker": self.breakers[n].state, "ewma_ms": round(self.ewma_ms[n], 1)}
                for n, p in self.providers.items()}
