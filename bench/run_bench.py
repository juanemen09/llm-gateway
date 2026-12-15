"""Benchmarks: (1) router accuracy on a labeled prompt set (tuned on dev, reported on test);
(2) simulated load on a mock fleet comparing routing, caching, fallbacks/breakers and hedging.
Run: python -m bench.run_bench   (writes bench/output/results.json and report.md)"""
from __future__ import annotations

import asyncio
import json
import random
import time
from pathlib import Path

from llmgw.gateway import AllProvidersFailed, Gateway, GatewayConfig
from llmgw.providers import default_mock_fleet
from llmgw.router import ComplexityRouter

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "bench" / "output"
DATA = [json.loads(l) for l in open(ROOT / "data" / "prompts.jsonl", encoding="utf-8")]
DEV = [d for i, d in enumerate(DATA) if i % 2 == 0]
TEST = [d for i, d in enumerate(DATA) if i % 2 == 1]


def router_eval(router: ComplexityRouter, rows) -> dict:
    conf = [[0] * 3 for _ in range(3)]
    for d in rows:
        conf[d["tier"] - 1][router.route(d["prompt"]).tier - 1] += 1
    n = len(rows)
    exact = sum(conf[i][i] for i in range(3)) / n
    under = sum(conf[i][j] for i in range(3) for j in range(3) if j < i) / n
    over = sum(conf[i][j] for i in range(3) for j in range(3) if j > i) / n
    return {"n": n, "exact": round(exact, 3), "under_routed": round(under, 3), "over_routed": round(over, 3),
            "confusion_true_x_pred": conf}


def tune(rows) -> ComplexityRouter:
    best, best_r = None, None
    for tm in [0.5, 1.0, 1.5, 2.0]:
        for th in [2.0, 2.5, 3.0, 3.5, 4.0, 5.0]:
            if th <= tm:
                continue
            r = ComplexityRouter(tm, th)
            e = router_eval(r, rows)
            util = e["exact"] - 1.0 * e["under_routed"]   # under-routing hurts quality more than over-routing costs
            if best is None or util > best:
                best, best_r = util, r
    return best_r


def workload(n: int, seed: int = 1, repeat_rate: float = 0.25) -> list[dict]:
    rng = random.Random(seed)
    out, seen = [], []
    for _ in range(n):
        if seen and rng.random() < repeat_rate:
            d = rng.choice(seen)
            if rng.random() < 0.5:   # near-duplicate: same question, different spacing/case
                d = {**d, "prompt": "  " + d["prompt"].upper() + " "}
        else:   # fresh request: same task, unique context, so it cannot be served from cache
            base = rng.choice(DATA)
            d = {**base, "prompt": f"{base['prompt']} (ref {rng.randint(10**5, 10**6)})"}
            seen.append(d)
        out.append(d)
    return out


async def run(name: str, gw: Gateway, wl, concurrency: int = 40, force_tier: int | None = None) -> dict:
    sem = asyncio.Semaphore(concurrency)
    adequate = served = 0

    async def one(d):
        nonlocal adequate, served
        async with sem:
            try:
                r = await gw.complete(d["prompt"], client=f"c{hash(d['id']) % 8}", tier=force_tier)
                served += 1
                adequate += r.tier >= d["tier"]
            except AllProvidersFailed:
                pass

    t0 = time.perf_counter()
    await asyncio.gather(*(one(d) for d in wl))
    s = gw.metrics.summary()
    s.update({"scenario": name, "adequate_rate": round(adequate / len(wl), 4), "wall_s": round(time.perf_counter() - t0, 1)})
    return s


async def load_bench(router: ComplexityRouter, n: int = 600) -> list[dict]:
    wl = workload(n)
    cfg_plain = dict(use_cache=False, semantic_threshold=None, rate_per_s=1e6, burst=1e6)
    res = []
    res.append(await run("always-large (no routing)", Gateway(default_mock_fleet(), router, GatewayConfig(**cfg_plain)), wl, force_tier=3))
    res.append(await run("always-small (no routing)", Gateway(default_mock_fleet(), router, GatewayConfig(**cfg_plain, escalate=False)), wl, force_tier=1))
    res.append(await run("router", Gateway(default_mock_fleet(), router, GatewayConfig(**cfg_plain)), wl))
    res.append(await run("router + cache", Gateway(default_mock_fleet(), router,
                                                   GatewayConfig(rate_per_s=1e6, burst=1e6)), wl))

    def outage_fleet():
        f = default_mock_fleet()
        f["medium-a"].down = True
        f["large-a"].fail_rate = 0.5
        return f
    res.append(await run("outage, no fallback/retry", Gateway(outage_fleet(), router, GatewayConfig(
        **cfg_plain, max_retries=0, fallback=False, escalate=False, breaker_threshold=10**9)), wl[:300]))
    res.append(await run("outage, retries + fallback + breaker", Gateway(outage_fleet(), router, GatewayConfig(
        **cfg_plain, max_retries=1, escalate=True, breaker_threshold=3, breaker_cooldown_s=2.0)), wl[:300]))

    def jittery():
        f = default_mock_fleet()
        for p in f.values():
            p.jitter = 0.8
        return f
    res.append(await run("high latency variance, no hedging", Gateway(jittery(), router, GatewayConfig(**cfg_plain)), wl[:300]))
    # one hedge threshold for all tiers (a per-tier threshold would be the next step)
    res.append(await run("high latency variance, hedging at 900ms", Gateway(jittery(), router, GatewayConfig(
        **cfg_plain, hedge_after_ms=900)), wl[:300]))
    return res


def report(rt_dev, rt_test, router, load) -> str:
    L = ["# llm-gateway benchmark", "",
         "Mock fleet, simulated latency and errors; prices are illustrative. Numbers compare strategies against each other, not real providers.", "",
         f"## Router (heuristic complexity score), thresholds tuned on dev: medium>={router.t_medium}, hard>={router.t_hard}", "",
         "| split | n | exact tier | under-routed | over-routed |", "|---|---|---|---|---|"]
    for name, e in (("dev", rt_dev), ("test", rt_test)):
        L.append(f"| {name} | {e['n']} | {e['exact']} | {e['under_routed']} | {e['over_routed']} |")
    L += ["", f"Test confusion (rows = true tier 1..3, cols = routed tier): {rt_test['confusion_true_x_pred']}", "",
          "## Load scenarios", "",
          "| scenario | requests | success | adequate tier | cost USD | p50 ms | p95 ms | p99 ms | cache hits | fallbacks | retries | hedges |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for s in load:
        L.append(f"| {s['scenario']} | {s['requests']} | {s['success_rate']} | {s['adequate_rate']} | {s['cost_usd']} | "
                 f"{s['p50_ms']} | {s['p95_ms']} | {s['p99_ms']} | {s['cache_hit_rate']} | {s['fallbacks']} | {s['retries']} | {s['hedges']} |")
    return "\n".join(L) + "\n"


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    router = tune(DEV)
    rt_dev, rt_test = router_eval(router, DEV), router_eval(router, TEST)
    load = await load_bench(router)
    res = {"router": {"t_medium": router.t_medium, "t_hard": router.t_hard, "dev": rt_dev, "test": rt_test}, "load": load}
    (OUT / "results.json").write_text(json.dumps(res, indent=2))
    (OUT / "report.md").write_text(report(rt_dev, rt_test, router, load))
    print(report(rt_dev, rt_test, router, load))


if __name__ == "__main__":
    asyncio.run(main())
