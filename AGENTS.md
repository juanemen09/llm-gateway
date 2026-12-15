# AGENTS.md

- Code lives in `llmgw/`; tests in `tests/`; benchmark in `bench/run_bench.py`.
- Run `pytest -q` before committing; run `python -m bench.run_bench` after changing routing, cache or reliability logic and update the README tables from `bench/output/report.md`.
- Router thresholds are tuned on the dev half (p01, p03, p05, ...) of `data/prompts.jsonl` and reported on the test half; never tune on test.
- Keep every routing decision explainable: new signals must add a human-readable reason.
