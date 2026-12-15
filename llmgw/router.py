"""Cost-aware routing: estimate how hard a prompt is and send it to the cheapest tier
that should handle it. Heuristic and transparent on purpose, so every decision can be explained."""
from __future__ import annotations

import re
from dataclasses import dataclass

HARD = re.compile(r"\b(prove|proof|derive|optimi[sz]e|architect|design|trade-?offs?|debug|refactor|"
                  r"step by step|paso a paso|demuestra|deriva|optimiza|arquitectura|diseña|depura|"
                  r"compara .* y .* y|analy[sz]e|analiza|plan)\b", re.I)
MEDIUM = re.compile(r"\b(explain|why|how does|summari[sz]e|write|code|function|sql|regex|translate|"
                    r"explica|por qué|cómo funciona|resume|escribe|código|función|traduce|compare|compara)\b", re.I)
CODE = re.compile(r"```|def |class |SELECT |=>|\{\s*\}|;\s*$", re.M)


@dataclass
class RouteDecision:
    tier: int
    score: float
    reasons: list[str]


@dataclass
class ComplexityRouter:
    t_medium: float = 1.0   # score >= t_medium -> tier 2
    t_hard: float = 3.0     # score >= t_hard  -> tier 3

    def score(self, prompt: str) -> tuple[float, list[str]]:
        s, why = 0.0, []
        words = len(prompt.split())
        if words > 60:
            s += 1.0; why.append(f"long prompt ({words} words)")
        if words > 200:
            s += 1.0; why.append("very long prompt")
        if (n := len(HARD.findall(prompt))):
            s += 2.0 * min(n, 2); why.append(f"{n} reasoning/design cue(s)")
        if (n := len(MEDIUM.findall(prompt))):
            s += 1.0 * min(n, 2); why.append(f"{n} explain/generate cue(s)")
        if CODE.search(prompt):
            s += 1.0; why.append("contains code")
        if (q := prompt.count("?")) > 1:
            s += 0.5 * min(q - 1, 4); why.append(f"{q} questions")
        if re.search(r"\b(must|debe|constraints?|restricciones?|requirements?|requisitos?)\b", prompt, re.I):
            s += 1.0; why.append("explicit constraints")
        return s, why

    def route(self, prompt: str, hint_tier: int | None = None) -> RouteDecision:
        s, why = self.score(prompt)
        if hint_tier:
            return RouteDecision(hint_tier, s, why + [f"client hint tier={hint_tier}"])
        tier = 3 if s >= self.t_hard else 2 if s >= self.t_medium else 1
        return RouteDecision(tier, s, why or ["short, simple prompt"])
