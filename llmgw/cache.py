"""Exact cache (normalized text, LRU + TTL) plus an optional semantic cache that reuses an
answer when a new prompt is near-identical (cosine over hashed character trigrams)."""
from __future__ import annotations

import hashlib
import math
import re
import time
from collections import OrderedDict


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


def _vec(text: str, dim: int = 2048) -> dict[int, float]:
    t = f"  {normalize(text)}  "
    v: dict[int, float] = {}
    for i in range(len(t) - 2):
        h = int.from_bytes(hashlib.blake2b(t[i:i + 3].encode(), digest_size=4).digest(), "little") % dim
        v[h] = v.get(h, 0.0) + 1.0
    n = math.sqrt(sum(x * x for x in v.values())) or 1.0
    return {k: x / n for k, x in v.items()}


NUM = re.compile(r"\d+(?:[.,]\d+)?")


def numbers(text: str) -> tuple[str, ...]:
    """Numbers often carry the meaning (ids, amounts, dates): prompts that differ in them must not share an answer."""
    return tuple(sorted(NUM.findall(text)))


def cosine(a: dict[int, float], b: dict[int, float]) -> float:
    if len(a) > len(b):
        a, b = b, a
    return sum(x * b.get(k, 0.0) for k, x in a.items())


class ResponseCache:
    def __init__(self, max_items: int = 1000, ttl_s: float = 3600, semantic_threshold: float | None = 0.93,
                 clock=time.monotonic):
        self.max_items, self.ttl_s, self.thr, self.clock = max_items, ttl_s, semantic_threshold, clock
        self._items: OrderedDict[str, tuple[float, object, dict[int, float]]] = OrderedDict()

    @staticmethod
    def key(prompt: str, tier: int) -> str:
        return hashlib.sha256(f"{tier}|{normalize(prompt)}".encode()).hexdigest()

    def _expired(self, ts: float) -> bool:
        return self.clock() - ts > self.ttl_s

    def get(self, prompt: str, tier: int) -> tuple[object | None, str]:
        k = self.key(prompt, tier)
        if k in self._items:
            ts, val, _ = self._items[k]
            if not self._expired(ts):
                self._items.move_to_end(k)
                return val, "exact"
            del self._items[k]
        if self.thr is not None:
            q, qn = _vec(prompt), numbers(prompt)
            best, best_k = 0.0, None
            for k2, (ts, val, v) in self._items.items():
                if self._expired(ts) or numbers(getattr(val, "prompt", "")) != qn:
                    continue
                c = cosine(q, v)
                if c > best:
                    best, best_k = c, k2
            if best_k and best >= self.thr and getattr(self._items[best_k][1], "tier", 0) >= tier:
                return self._items[best_k][1], f"semantic({best:.2f})"
        return None, "miss"

    def put(self, prompt: str, tier: int, value) -> None:
        k = self.key(prompt, tier)
        self._items[k] = (self.clock(), value, _vec(prompt))
        self._items.move_to_end(k)
        while len(self._items) > self.max_items:
            self._items.popitem(last=False)
