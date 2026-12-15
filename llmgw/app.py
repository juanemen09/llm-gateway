"""HTTP API. Run: uvicorn llmgw.app:app  (uses the mock fleet unless LLMGW_REAL=1)."""
from __future__ import annotations

import os

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from .gateway import AllProvidersFailed, Gateway, RateLimited
from .providers import AnthropicProvider, default_mock_fleet


def build_gateway() -> Gateway:
    if os.environ.get("LLMGW_REAL") == "1":
        fleet = {
            "small": AnthropicProvider("small", 1, os.environ["LLMGW_SMALL_MODEL"], 0.001, 0.005),
            "medium": AnthropicProvider("medium", 2, os.environ["LLMGW_MEDIUM_MODEL"], 0.003, 0.015),
            "large": AnthropicProvider("large", 3, os.environ["LLMGW_LARGE_MODEL"], 0.015, 0.075),
        }
        return Gateway(fleet)
    return Gateway(default_mock_fleet())


app = FastAPI(title="llmgw", version="0.1.0")
gw = build_gateway()


class ChatIn(BaseModel):
    prompt: str
    tier: int | None = None
    max_tokens: int = 256


@app.post("/v1/complete")
async def complete(body: ChatIn, x_client_id: str = Header(default="anonymous")):
    try:
        r = await gw.complete(body.prompt, client=x_client_id, tier=body.tier, max_tokens=body.max_tokens)
    except RateLimited as e:
        raise HTTPException(429, str(e))
    except AllProvidersFailed as e:
        raise HTTPException(503, str(e))
    return r.__dict__


@app.get("/health")
def health():
    return gw.health()


@app.get("/metrics", response_class=PlainTextResponse)
def metrics():
    return gw.metrics.prometheus()


@app.get("/stats")
def stats():
    return gw.metrics.summary()
