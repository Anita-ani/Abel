"""FastAPI service: POST /chat, GET /healthz, GET /metrics."""
from __future__ import annotations

import json
import logging
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Header
from fastapi.responses import StreamingResponse
from prometheus_client import make_asgi_app
from pydantic import BaseModel, Field

from .config import load_settings
from .faq import Faq
from .llm import NO_MATCH_ANSWER, Agent, Done, Token

logging.basicConfig(level=logging.INFO, format="%(message)s")
log = logging.getLogger("agent")


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    stream: bool = False


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = load_settings()
    faq = Faq.load(settings.faq_path)
    limits = httpx.Limits(max_connections=200, max_keepalive_connections=50)
    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0), limits=limits) as client:
        app.state.settings = settings
        app.state.agent = Agent(settings, faq, client)
        app.state.health_cache = (0.0, None)
        log.info(json.dumps({
            "event": "startup",
            "providers": [p.name for p in settings.providers],
            "prompt_version": settings.prompt_version,
            "canary_percent": settings.canary_percent,
            "faq_entries": len(faq.entries),
        }))
        yield


app = FastAPI(title="ai-support-agent", lifespan=lifespan)
app.mount("/metrics", make_asgi_app())


def _done_dict(done: Done) -> dict:
    return {
        "request_id": done.request_id,
        "outcome": done.outcome,
        "model": done.model,
        "prompt_version": done.prompt_version,
        "latency_ms": round(done.latency_s * 1000, 1),
        "ttft_ms": round(done.ttft_s * 1000, 1) if done.ttft_s is not None else None,
        "attempts": done.attempts,
        "tokens_in": done.tokens_in,
        "tokens_out": done.tokens_out,
        "cost_usd": round(done.cost_usd, 8),
    }


@app.post("/chat")
async def chat(req: ChatRequest, x_prompt_version: str | None = Header(default=None)):
    agent: Agent = app.state.agent
    if req.stream:
        return StreamingResponse(_sse(agent, req.message, x_prompt_version), media_type="text/event-stream")

    parts: list[str] = []
    done: Done | None = None
    try:
        async for event in agent.answer(req.message, stream=False, prompt_override=x_prompt_version):
            if isinstance(event, Token):
                parts.append(event.text)
            else:
                done = event
    except Exception:  # last line of defence: users never see a 500
        log.exception("chat failed unexpectedly")
        return {"answer": NO_MATCH_ANSWER, "outcome": "fallback_faq", "model": "faq"}
    return {"answer": "".join(parts), **_done_dict(done)}


async def _sse(agent: Agent, message: str, override: str | None):
    try:
        async for event in agent.answer(message, stream=True, prompt_override=override):
            if isinstance(event, Token):
                yield f"data: {json.dumps({'token': event.text})}\n\n"
            else:
                yield f"event: done\ndata: {json.dumps(_done_dict(event))}\n\n"
    except Exception:
        log.exception("stream failed unexpectedly")
        yield f"data: {json.dumps({'token': NO_MATCH_ANSWER})}\n\n"
        yield f"event: done\ndata: {json.dumps({'outcome': 'fallback_faq', 'model': 'faq'})}\n\n"


@app.get("/healthz")
async def healthz():
    """Always 200 while the process can serve: a model outage is 'degraded', not down,
    because the fallback chain still answers. A load balancer must not kill healthy
    tasks just because a provider is having a bad day."""
    cached_at, cached = app.state.health_cache
    if cached and time.monotonic() - cached_at < 15:
        return cached
    settings = app.state.settings
    client: httpx.AsyncClient = app.state.agent.client
    providers = {}
    for p in settings.providers:
        headers = {"Authorization": f"Bearer {p.api_key}"} if p.api_key else {}
        try:
            r = await client.get(f"{p.base_url}/models", headers=headers, timeout=2.0)
            providers[p.name] = "up" if r.status_code < 400 else f"http_{r.status_code}"
        except httpx.HTTPError as exc:
            providers[p.name] = type(exc).__name__
    status = "ok" if providers and all(v == "up" for v in providers.values()) else "degraded"
    result = {"status": status, "providers": providers}
    app.state.health_cache = (time.monotonic(), result)
    return result
