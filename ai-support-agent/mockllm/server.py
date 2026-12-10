"""A fake OpenAI-compatible model server for load tests and failure drills.

It is NOT a model: it streams a canned answer with a configurable delay. Use it
to measure the agent's own overhead and fallback behaviour without spending
free-tier quota. Numbers measured against it must be labelled "mock upstream".

Behaviour (env vars at startup, or POST /admin/mode at runtime):
  MOCK_MODE        ok | slow | hang | 500 | 429 | 401
  MOCK_TTFT_MS     delay before the first token (default 300)
  MOCK_TOKEN_MS    delay between tokens (default 15)
  MOCK_TOKENS      tokens per answer (default 40)
  MOCK_FAIL_RATE   share of requests (0-1) that return HTTP 500 in "ok" mode
  MOCK_API_KEY     if set, requests without "Bearer <key>" get HTTP 401

Run:  uvicorn mockllm.server:app --port 9100
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import random
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI(title="mockllm")
STATE = {
    "mode": os.getenv("MOCK_MODE", "ok"),
    "ttft_ms": float(os.getenv("MOCK_TTFT_MS", "300")),
    "token_ms": float(os.getenv("MOCK_TOKEN_MS", "15")),
    "tokens": int(os.getenv("MOCK_TOKENS", "40")),
    "fail_rate": float(os.getenv("MOCK_FAIL_RATE", "0")),
}
WORDS = ("We are open Monday to Friday 8:00 to 18:30 and Saturday 9:00 to 13:00 . "
         "You can book through the patient portal or call reception . ").split()


@app.post("/admin/mode")
async def set_mode(request: Request):
    STATE.update(await request.json())
    return STATE


@app.get("/v1/models")
async def models():
    if STATE["mode"] == "401":
        return JSONResponse({"error": "invalid api key"}, status_code=401)
    return {"data": [{"id": "mock-model"}]}


@app.post("/v1/chat/completions")
async def completions(request: Request):
    body = await request.json()
    mode = STATE["mode"]
    required = os.getenv("MOCK_API_KEY")
    if required and not hmac.compare_digest(request.headers.get("authorization", ""), f"Bearer {required}"):
        return JSONResponse({"error": {"message": "Invalid API key"}}, status_code=401)
    if mode == "401":
        return JSONResponse({"error": {"message": "Invalid API key"}}, status_code=401)
    if mode == "429":
        return JSONResponse({"error": {"message": "Rate limit reached"}}, status_code=429)
    if mode == "500" or random.random() < STATE["fail_rate"]:
        return JSONResponse({"error": {"message": "upstream exploded"}}, status_code=500)
    if mode == "hang":
        await asyncio.sleep(120)
    ttft = 8000 if mode == "slow" else STATE["ttft_ms"]
    prompt_chars = sum(len(m.get("content", "")) for m in body.get("messages", []))
    model = body.get("model", "mock-model")

    async def gen():
        await asyncio.sleep(ttft / 1000)
        n = STATE["tokens"]
        for i in range(n):
            word = WORDS[i % len(WORDS)] + " "
            chunk = {"id": "mock", "object": "chat.completion.chunk", "created": int(time.time()),
                     "model": model, "choices": [{"index": 0, "delta": {"content": word}}]}
            yield f"data: {json.dumps(chunk)}\n\n"
            await asyncio.sleep(STATE["token_ms"] / 1000)
        usage = {"prompt_tokens": prompt_chars // 4, "completion_tokens": n, "total_tokens": prompt_chars // 4 + n}
        yield f"data: {json.dumps({'id': 'mock', 'choices': [], 'usage': usage})}\n\n"
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")
