# llm-gateway benchmark

Mock fleet, simulated latency and errors; prices are illustrative. Numbers compare strategies against each other, not real providers.

## Router (heuristic complexity score), thresholds tuned on dev: medium>=0.5, hard>=2.0

| split | n | exact tier | under-routed | over-routed |
|---|---|---|---|---|
| dev | 30 | 0.967 | 0.0 | 0.033 |
| test | 30 | 0.867 | 0.0 | 0.133 |

Test confusion (rows = true tier 1..3, cols = routed tier): [[9, 1, 0], [0, 7, 3], [0, 0, 10]]

## Load scenarios

| scenario | requests | success | adequate tier | cost USD | p50 ms | p95 ms | p99 ms | cache hits | fallbacks | retries | hedges |
|---|---|---|---|---|---|---|---|---|---|---|---|
| always-large (no routing) | 600 | 1.0 | 1.0 | 5.59423 | 1473.5 | 2642.9 | 3534.6 | 0.0 | 1 | 24 | 0 |
| always-small (no routing) | 600 | 1.0 | 0.3283 | 0.0341 | 256.3 | 464.3 | 574.0 | 0.0 | 0 | 13 | 0 |
| router | 600 | 1.0 | 1.0 | 2.44062 | 700.0 | 2205.2 | 2992.3 | 0.0 | 0 | 21 | 0 |
| router + cache | 600 | 1.0 | 1.0 | 1.97428 | 571.4 | 2107.5 | 2825.2 | 0.2117 | 0 | 18 | 0 |
| outage, no fallback/retry | 300 | 0.6167 | 0.6167 | 0.94702 | 666.4 | 2039.8 | 2461.4 | 0.0 | 0 | 0 | 0 |
| outage, retries + fallback + breaker | 300 | 1.0 | 1.0 | 1.26266 | 1020.3 | 3167.1 | 4547.7 | 0.0 | 45 | 20 | 0 |
| high latency variance, no hedging | 300 | 1.0 | 1.0 | 1.25129 | 698.9 | 3560.8 | 4880.7 | 0.0 | 0 | 15 | 0 |
| high latency variance, hedging at 900ms | 300 | 1.0 | 1.0 | 1.2557 | 714.0 | 2337.2 | 3310.1 | 0.0 | 0 | 10 | 124 |
