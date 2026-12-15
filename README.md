# llm-gateway

A small LLM gateway that sits between an application and several model providers and decides, per request, **which model to call, what to do when it fails, and when not to call a model at all**.

Built as a portfolio project to show LLM infrastructure work: model routing, reliability and performance, with a benchmark that measures each piece instead of assuming it helps.

## What it does

| Concern | How |
|---|---|
| **Cost-aware routing** | A transparent complexity score (length, reasoning/design cues, code, constraints, number of questions; Spanish and English) sends each prompt to the cheapest tier that should handle it. Every decision carries its reasons. Clients can pin a tier. |
| **Reliability** | Per-attempt timeout, retries with exponential backoff and jitter, a circuit breaker per provider (closed / open / half-open), fallback to another provider of the same tier, then escalation to a stronger tier. |
| **Tail latency** | Optional request hedging: if the first provider is slower than a threshold, a backup request starts and the first answer wins. Providers are ordered by an EWMA of observed latency. |
| **Not calling the model** | Exact cache (normalized text, LRU + TTL), semantic cache for near-duplicates with a guard so prompts that differ in numbers (ids, amounts, dates) never share an answer, and single-flight coalescing so identical concurrent requests share one upstream call. |
| **Fairness** | Token-bucket rate limit per client. |
| **Observability** | `/metrics` in Prometheus format, `/stats` summary (p50/p95/p99, cost, cache hits, fallbacks, retries, hedges), `/health` with breaker state per provider. |

## Results

Benchmark on a simulated fleet (3 tiers × 2 providers, lognormal latency, injected transient errors; prices illustrative). 600 requests, 40 concurrent. Full table in [`bench/output/report.md`](bench/output/report.md).

**Router** (thresholds tuned on the dev half of 60 labeled prompts, reported on the other half): 86.7% exact tier on test, **0% under-routed** (never sent a prompt to a weaker model than it needs), 13.3% over-routed.

| Scenario | Success | Cost (USD) | p95 ms |
|---|---|---|---|
| Always the large model | 100% | 5.59 | 2643 |
| Always the small model | 100%, but only 33% served by an adequate tier | 0.03 | 464 |
| **Router** | 100%, all adequate | **2.44 (−56%)** | 2205 |
| **Router + cache + coalescing** | 100%, all adequate | **1.97 (−65%)** | 2108 |

| Failure / latency scenario | Without | With |
|---|---|---|
| One provider down, another failing 50% of calls | 61.7% success (no retry, no fallback) | **100% success** (retries + fallback + breaker), at a higher p95 |
| High latency variance | p95 3561 ms, p99 4881 ms | **p95 2337 ms (−34%), p99 3310 ms** with hedging at 900 ms |

### What the benchmark taught me
- A semantic cache that only looks at text similarity merged "refund order 1234" with "refund order 9876". Added a numbers guard; prompts must match on every number to share an answer.
- Under concurrency, a cache alone missed repeats whose first request was still in flight (16% hits for 25% repeats). Single-flight coalescing raised it to 21%.
- Hedging cut tail latency at almost no cost **in the mock**, which does not bill cancelled calls. Real providers may bill the cancelled request, so hedge only above a high percentile.
- The router's labels are mine and the set is small (60 prompts). It is a baseline to beat with a learned classifier, not a finished product.

## Run it

```bash
pip install -r requirements.txt
pytest -q                          # 10 tests
python -m bench.run_bench          # writes bench/output/results.json and report.md
uvicorn llmgw.app:app --port 8080  # mock fleet
curl -s localhost:8080/v1/complete -H 'content-type: application/json' -H 'x-client-id: demo' \
     -d '{"prompt": "Design a rate limiter for a multi-region API and explain the trade-offs"}'
curl -s localhost:8080/stats
```

With real models: set `LLMGW_REAL=1`, `ANTHROPIC_API_KEY` and `LLMGW_SMALL_MODEL`, `LLMGW_MEDIUM_MODEL`, `LLMGW_LARGE_MODEL` to the model ids you want per tier.

## Layout

```
llmgw/router.py       complexity score -> tier, with reasons
llmgw/gateway.py      rate limit -> cache -> single-flight -> route -> providers (breaker, retry, hedge, fallback, escalate)
llmgw/reliability.py  circuit breaker, token bucket, backoff
llmgw/cache.py        exact + semantic cache with number guard
llmgw/metrics.py      counters, percentiles, Prometheus text
llmgw/providers.py    mock provider (latency, errors, outages, cost) and Anthropic provider
llmgw/app.py          FastAPI: /v1/complete, /stats, /metrics, /health
bench/run_bench.py    router eval (dev/test) and load scenarios
data/prompts.jsonl    60 labeled prompts (tier 1-3, Spanish and English)
```

## Limits
- Benchmarks run on a simulated fleet; they compare strategies, not vendors.
- Token counts in the mock are estimated (~4 characters per token).
- One hedging threshold for all tiers; a per-tier threshold from live percentiles is the next step.

MIT License.
