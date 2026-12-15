"""In-process metrics with a Prometheus text endpoint."""
from __future__ import annotations

from collections import defaultdict


def percentile(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    i = min(len(s) - 1, max(0, round(p / 100 * (len(s) - 1))))
    return s[i]


class Metrics:
    def __init__(self):
        self.counters: dict[str, float] = defaultdict(float)
        self.latencies_ms: list[float] = []
        self.by_model: dict[str, int] = defaultdict(int)

    def inc(self, name: str, v: float = 1.0) -> None:
        self.counters[name] += v

    def observe(self, latency_ms: float, model: str | None, cost: float) -> None:
        self.latencies_ms.append(latency_ms)
        if model:
            self.by_model[model] += 1
        self.counters["cost_usd_total"] += cost

    def summary(self) -> dict:
        req = self.counters["requests_total"] or 1
        return {
            "requests": int(self.counters["requests_total"]),
            "success_rate": round(self.counters["success_total"] / req, 4),
            "cache_hit_rate": round(self.counters["cache_hits_total"] / req, 4),
            "fallbacks": int(self.counters["fallbacks_total"]),
            "retries": int(self.counters["retries_total"]),
            "hedges": int(self.counters["hedges_total"]),
            "coalesced": int(self.counters["coalesced_total"]),
            "breaker_skips": int(self.counters["breaker_skips_total"]),
            "cost_usd": round(self.counters["cost_usd_total"], 5),
            "p50_ms": round(percentile(self.latencies_ms, 50), 1),
            "p95_ms": round(percentile(self.latencies_ms, 95), 1),
            "p99_ms": round(percentile(self.latencies_ms, 99), 1),
            "by_model": dict(self.by_model),
        }

    def prometheus(self) -> str:
        lines = [f"llmgw_{k} {v}" for k, v in sorted(self.counters.items())]
        for p in (50, 95, 99):
            lines.append(f'llmgw_latency_ms{{quantile="0.{p}"}} {percentile(self.latencies_ms, p)}')
        for m, n in sorted(self.by_model.items()):
            lines.append(f'llmgw_model_requests_total{{model="{m}"}} {n}')
        return "\n".join(lines) + "\n"
